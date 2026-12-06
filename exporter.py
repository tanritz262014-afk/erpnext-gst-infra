import io
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from ledger_db import fetch_all_invoices, fetch_all_journals


def _norm_inv(inv_no: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", (inv_no or "").upper())
    return cleaned.lstrip("0") or cleaned


def _iso_to_gstn_date(iso_date: str) -> str:
    try:
        return datetime.strptime(iso_date[:10], "%Y-%m-%d").strftime("%d-%m-%Y")
    except Exception:
        return datetime.today().strftime("%d-%m-%Y")


def build_sample_gstr2b_json(buyer_gstin: str = "33AABCT3518Q1Z2", fp: str = "122026") -> str:
    invoices = fetch_all_invoices()
    b2b_map: Dict[str, List[Dict[str, Any]]] = {}

    for idx, inv in enumerate(invoices):
        ctin = inv["supplier_gstin"]
        taxable = float(inv["taxable_value"])
        cgst = float(inv["cgst"])
        sgst = float(inv["sgst"])
        igst = float(inv["igst"])
        val = float(inv["grand_total"])

        if idx == 1:
            taxable = round(taxable + 500.0, 2)
            val = round(val + 500.0, 2)

        b2b_map.setdefault(ctin, []).append(
            {
                "inum": inv["invoice_number"],
                "dt": _iso_to_gstn_date(inv["invoice_date"]),
                "val": val,
                "pos": (inv.get("place_of_supply") or "33")[:2],
                "rchrg": "Y" if inv.get("reverse_charge") else "N",
                "txval": taxable,
                "cgst": cgst,
                "sgst": sgst,
                "igst": igst,
            }
        )

    b2b_map.setdefault("29AABCM1234F1Z5", []).append(
        {
            "inum": "MTR/26-27/8891",
            "dt": "03-12-2026",
            "val": 14160.00,
            "pos": "33",
            "rchrg": "N",
            "txval": 12000.00,
            "cgst": 0.00,
            "sgst": 0.00,
            "igst": 2160.00,
        }
    )

    payload = {
        "data": {
            "gstin": buyer_gstin,
            "rtnprd": fp,
            "docdata": {
                "b2b": [{"ctin": ctin, "inv": inv_list} for ctin, inv_list in b2b_map.items()]
            },
        }
    }
    return json.dumps(payload, indent=2)


def reconcile_ims_gstr2b(portal_json_text: str) -> pd.DataFrame:
    invoices = fetch_all_invoices()
    book_lookup: Dict[tuple, Dict[str, Any]] = {}
    for inv in invoices:
        key = (inv["supplier_gstin"].upper(), _norm_inv(inv["invoice_number"]))
        book_lookup[key] = inv

    raw_obj = json.loads(portal_json_text)
    b2b_groups = (
        raw_obj.get("data", {})
        .get("docdata", {})
        .get("b2b", raw_obj.get("b2b", []))
    )

    matched_keys = set()
    results: List[Dict[str, Any]] = []

    for supplier_block in b2b_groups:
        ctin = (supplier_block.get("ctin") or "").strip().upper()
        for p_inv in supplier_block.get("inv", []):
            p_num = p_inv.get("inum", "")
            p_taxable = float(p_inv.get("txval") or 0.0)
            p_tax = round(
                float(p_inv.get("cgst") or 0.0)
                + float(p_inv.get("sgst") or 0.0)
                + float(p_inv.get("igst") or 0.0),
                2,
            )
            p_total = float(p_inv.get("val") or round(p_taxable + p_tax, 2))
            key = (ctin, _norm_inv(p_num))

            if key in book_lookup:
                matched_keys.add(key)
                b_inv = book_lookup[key]
                b_total = float(b_inv["grand_total"])
                diff = round(p_total - b_total, 2)

                if abs(diff) <= 1.0:
                    if b_inv["is_blocked_17_5"]:
                        action = "ACCEPT (CLAIM AS INELIGIBLE 17(5))"
                        reason = "Exact match in GSTR-2B, but auto-tagged Blocked ITC under Sec 17(5)."
                    else:
                        action = "ACCEPT"
                        reason = "Exact match between scanned bill and GSTN GSTR-2B."
                else:
                    action = "KEEP PENDING"
                    reason = f"Amount mismatch of Rs {diff:+.2f} (Portal Rs {p_total:.2f} vs Books Rs {b_total:.2f}). Hold ITC."

                results.append(
                    {
                        "IMS_Recommended_Action": action,
                        "Supplier_GSTIN": ctin,
                        "Invoice_No": p_num,
                        "Portal_Date": p_inv.get("dt", ""),
                        "Books_Voucher": b_inv["voucher_no"],
                        "Books_Total": b_total,
                        "Portal_Total": p_total,
                        "Variance": diff,
                        "Compliance_Note": reason,
                    }
                )
            else:
                results.append(
                    {
                        "IMS_Recommended_Action": "KEEP PENDING",
                        "Supplier_GSTIN": ctin,
                        "Invoice_No": p_num,
                        "Portal_Date": p_inv.get("dt", ""),
                        "Books_Voucher": "NOT IN BOOKS",
                        "Books_Total": 0.0,
                        "Portal_Total": p_total,
                        "Variance": p_total,
                        "Compliance_Note": "Present in GSTR-2B portal, but bill not yet scanned into books.",
                    }
                )

    for key, b_inv in book_lookup.items():
        if key not in matched_keys:
            results.append(
                {
                    "IMS_Recommended_Action": "FOLLOW UP / HOLD ITC",
                    "Supplier_GSTIN": b_inv["supplier_gstin"],
                    "Invoice_No": b_inv["invoice_number"],
                    "Portal_Date": "MISSING IN 2B",
                    "Books_Voucher": b_inv["voucher_no"],
                    "Books_Total": float(b_inv["grand_total"]),
                    "Portal_Total": 0.0,
                    "Variance": -float(b_inv["grand_total"]),
                    "Compliance_Note": "Scanned in books, but supplier has not uploaded in GSTR-1 yet.",
                }
            )

    return pd.DataFrame(results)


def generate_gstr1_json(company_gstin: str = "33AABCT3518Q1Z2", filing_period: str = "122026") -> str:
    invoices = fetch_all_invoices()
    b2b_grouped: Dict[str, List[Dict[str, Any]]] = {}
    hsn_agg: Dict[str, Dict[str, Any]] = {}

    for inv in invoices:
        ctin = inv["supplier_gstin"]
        taxable = round(float(inv["taxable_value"]), 2)
        cgst = round(float(inv["cgst"]), 2)
        sgst = round(float(inv["sgst"]), 2)
        igst = round(float(inv["igst"]), 2)
        total_tax = round(cgst + sgst + igst, 2)
        rate = round((total_tax / taxable) * 100) if taxable > 0 else 18

        itm_det: Dict[str, Any] = {"rt": rate, "txval": taxable, "csamt": 0}
        if igst > 0:
            itm_det["iamt"] = igst
        else:
            itm_det["camt"] = cgst
            itm_det["samt"] = sgst

        b2b_grouped.setdefault(ctin, []).append(
            {
                "inum": inv["invoice_number"],
                "idt": _iso_to_gstn_date(inv["invoice_date"]),
                "val": round(float(inv["grand_total"]), 2),
                "pos": (inv.get("place_of_supply") or "33")[:2],
                "rchrg": "Y" if inv.get("reverse_charge") else "N",
                "inv_typ": "R",
                "itms": [{"num": 1, "itm_det": itm_det}],
            }
        )

        hsn_code = inv.get("hsn_code") or "9997"
        if hsn_code not in hsn_agg:
            hsn_agg[hsn_code] = {
                "num": len(hsn_agg) + 1,
                "hsn_sc": hsn_code,
                "desc": (inv.get("item_description") or "Business Goods/Services")[:30],
                "uqc": "NOS",
                "qty": 0,
                "rt": rate,
                "txval": 0.0,
                "iamt": 0.0,
                "camt": 0.0,
                "samt": 0.0,
                "csamt": 0.0,
            }
        hsn_agg[hsn_code]["qty"] += 1
        hsn_agg[hsn_code]["txval"] = round(hsn_agg[hsn_code]["txval"] + taxable, 2)
        hsn_agg[hsn_code]["iamt"] = round(hsn_agg[hsn_code]["iamt"] + igst, 2)
        hsn_agg[hsn_code]["camt"] = round(hsn_agg[hsn_code]["camt"] + cgst, 2)
        hsn_agg[hsn_code]["samt"] = round(hsn_agg[hsn_code]["samt"] + sgst, 2)

    gstr_payload = {
        "gstin": company_gstin,
        "fp": filing_period,
        "version": "GST3.1.6",
        "hash": "hash",
        "b2b": [{"ctin": ctin, "inv": invs} for ctin, invs in b2b_grouped.items()],
        "hsn": {"data": list(hsn_agg.values())},
    }
    return json.dumps(gstr_payload, indent=2)


def generate_gst_excel_bytes(ims_df: Optional[pd.DataFrame] = None) -> bytes:
    invoices = fetch_all_invoices()
    journals = fetch_all_journals()

    if invoices:
        df_reg = pd.DataFrame(invoices)[
            [
                "voucher_no", "invoice_date", "supplier_name", "supplier_gstin",
                "invoice_number", "place_of_supply", "supply_type", "hsn_code",
                "item_description", "taxable_value", "cgst", "sgst", "igst",
                "grand_total", "eligible_itc", "blocked_itc", "section_17_5_reason",
            ]
        ]
        df_hsn = (
            df_reg.groupby(["hsn_code", "item_description"], as_index=False)
            .agg(
                Voucher_Count=("voucher_no", "count"),
                Total_Taxable_Value=("taxable_value", "sum"),
                Total_CGST=("cgst", "sum"),
                Total_SGST=("sgst", "sum"),
                Total_IGST=("igst", "sum"),
                Eligible_ITC=("eligible_itc", "sum"),
                Blocked_ITC=("blocked_itc", "sum"),
                Total_Invoice_Value=("grand_total", "sum"),
            )
        )
        df_blocked = df_reg[df_reg["blocked_itc"] > 0][
            [
                "voucher_no", "invoice_date", "supplier_name", "supplier_gstin",
                "invoice_number", "hsn_code", "item_description", "blocked_itc",
                "section_17_5_reason",
            ]
        ]
        if df_blocked.empty:
            df_blocked = pd.DataFrame([{"Status": "No Section 17(5) Blocked Credit items recorded."}])
    else:
        df_reg = pd.DataFrame([{"Status": "No invoices recorded yet."}])
        df_hsn = pd.DataFrame([{"Status": "No HSN summary data yet."}])
        df_blocked = pd.DataFrame([{"Status": "No Section 17(5) Blocked Credit items recorded."}])

    df_journal = (
        pd.DataFrame(journals)[["voucher_no", "posting_date", "account_head", "debit", "credit", "narration"]]
        if journals
        else pd.DataFrame([{"Status": "No double-entry journal rows yet."}])
    )

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df_reg.to_excel(writer, sheet_name="GST_Purchase_Register", index=False)
        df_hsn.to_excel(writer, sheet_name="HSN_Summary_Table12", index=False)
        df_blocked.to_excel(writer, sheet_name="Blocked_ITC_Sec17_5", index=False)
        df_journal.to_excel(writer, sheet_name="Double_Entry_Ledger", index=False)
        if ims_df is not None and not ims_df.empty:
            ims_df.to_excel(writer, sheet_name="GSTR2B_IMS_Actions", index=False)

        header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for ws in writer.book.worksheets:
            for cell in ws[1]:
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            for col in ws.columns:
                max_len = max(len(str(cell.value or "")) for cell in col)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

    return output.getvalue()
