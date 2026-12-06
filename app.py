import json
from datetime import datetime
import pandas as pd
import streamlit as st

from extractor import extract_bill_data
from gst_engine import (
    compute_gstin_check_digit,
    evaluate_gst_compliance,
    recalculate_taxes,
)
from ledger_db import (
    build_erpnext_payload,
    clear_demo_db,
    fetch_all_invoices,
    fetch_all_journals,
    init_db,
    save_voucher,
)
from exporter import (
    build_sample_gstr2b_json,
    generate_gst_excel_bytes,
    generate_gstr1_json,
    reconcile_ims_gstr2b,
)

st.set_page_config(page_title="OpenGST ERP - TallyPrime Replacement", layout="wide")
init_db()


def _valid_gstin(prefix14: str) -> str:
    return prefix14 + compute_gstin_check_digit(prefix14)


DEFAULT_BUYER_GSTIN = _valid_gstin("33AABCT3518Q1Z")

SAMPLE_BILLS = {
    "1. Intra-State B2B Hardware (CGST + SGST)": {
        "source_type": "PDF_OCR_PARSER",
        "confidence": 0.94,
        "irn": "",
        "supplier_name": "Kovai Industrial Electronics Pvt Ltd",
        "supplier_gstin": _valid_gstin("33AABCK4521M1Z"),
        "buyer_gstin": DEFAULT_BUYER_GSTIN,
        "invoice_number": "KIE/26-27/1042",
        "invoice_date": "2026-12-02",
        "hsn_code": "847130",
        "item_description": "Industrial Barcode Scanners & POS Terminals",
        "taxable_value": 40000.00,
        "cgst": 3600.00,
        "sgst": 3600.00,
        "igst": 0.00,
        "round_off": 0.00,
        "grand_total": 47200.00,
        "reverse_charge": False,
        "raw_text": "TAX INVOICE | Kovai Industrial Electronics Pvt Ltd | HSN 847130 | Taxable: 40000 | CGST 9%: 3600 | SGST 9%: 3600 | Total: 47200",
    },
    "2. Inter-State B2B e-Invoice QR (IGST)": {
        "source_type": "EINVOICE_QR",
        "confidence": 1.00,
        "irn": "9f82c1d4a77b3e1092c8f44012ab8890e71c55d2a1b448901234abcd5678ef90",
        "supplier_name": "Bengaluru Cloud Systems Ltd",
        "supplier_gstin": _valid_gstin("29AABCB7812K1Z"),
        "buyer_gstin": DEFAULT_BUYER_GSTIN,
        "invoice_number": "BCS/26-27/0884",
        "invoice_date": "2026-12-03",
        "hsn_code": "998315",
        "item_description": "Annual ERP Cloud Hosting & API Subscription",
        "taxable_value": 25000.00,
        "cgst": 0.00,
        "sgst": 0.00,
        "igst": 4500.00,
        "round_off": 0.00,
        "grand_total": 29500.00,
        "reverse_charge": False,
        "raw_text": '{"SellerGstin":"29AABCB7812K1Z...","DocNo":"BCS/26-27/0884","TotInvVal":29500,"MainHsnCode":"998315"}',
    },
    "3. Restaurant Catering Bill (Sec 17(5) Blocked ITC)": {
        "source_type": "PDF_OCR_PARSER",
        "confidence": 0.89,
        "irn": "",
        "supplier_name": "Madras Spice Outdoor Catering & Restaurant",
        "supplier_gstin": _valid_gstin("33AABCM9012R1Z"),
        "buyer_gstin": DEFAULT_BUYER_GSTIN,
        "invoice_number": "MSC/2026/559",
        "invoice_date": "2026-12-04",
        "hsn_code": "996331",
        "item_description": "Team Lunch & Outdoor Catering Services",
        "taxable_value": 10000.00,
        "cgst": 250.00,
        "sgst": 250.00,
        "igst": 0.00,
        "round_off": 0.00,
        "grand_total": 10500.00,
        "reverse_charge": False,
        "raw_text": "TAX INVOICE | Madras Spice Restaurant | HSN 996331 | Team Lunch Catering | Taxable: 10000 | CGST 2.5%: 250 | SGST 2.5%: 250 | Total: 10500",
    },
}

if "current_bill" not in st.session_state:
    st.session_state.current_bill = dict(SAMPLE_BILLS["1. Intra-State B2B Hardware (CGST + SGST)"])
if "ims_df" not in st.session_state:
    st.session_state.ims_df = None
if "last_erp_payload" not in st.session_state:
    st.session_state.last_erp_payload = None

st.title("OpenGST ERP — Automated GST Accounting & Compliance Prototype")
st.caption("Decoupled Hybrid QR/OCR Extraction + Section 17(5) ITC Guardian + GSTR-2B/IMS Reconciler + ERPNext Mapper")

with st.sidebar:
    st.header("Company GST Profile")
    buyer_gstin = st.text_input("Your Company GSTIN", value=DEFAULT_BUYER_GSTIN)
    filing_period = st.text_input("Return Period (MMYYYY)", value="122026")
    st.divider()
    st.subheader("Quick Demo Loader")
    selected_sample = st.selectbox("Choose Sample Invoice", list(SAMPLE_BILLS.keys()))
    if st.button("Load Selected Sample Bill", use_container_width=True):
        st.session_state.current_bill = dict(SAMPLE_BILLS[selected_sample])
        st.session_state.current_bill["buyer_gstin"] = buyer_gstin
        st.rerun()
    st.divider()
    if st.button("Reset Demo Database", type="secondary", use_container_width=True):
        clear_demo_db()
        st.session_state.ims_df = None
        st.session_state.last_erp_payload = None
        st.success("Ledger cleared for fresh demo!")

tab1, tab2, tab3, tab4 = st.tabs([
    "1. Scan & Verify Bill",
    "2. Double-Entry Ledger & ERPNext JSON",
    "3. GSTR-2B / IMS Reconciler",
    "4. Export Tax Excel & GSTR-1 JSON",
])

with tab1:
    uploaded_file = st.file_uploader(
        "Upload GST Invoice (PDF, PNG, JPG) — or use the Sidebar Quick Demo Loader",
        type=["pdf", "png", "jpg", "jpeg"],
    )
    if uploaded_file is not None:
        file_key = f"{uploaded_file.name}_{uploaded_file.size}"
        if st.session_state.get("last_uploaded_key") != file_key:
            extracted = extract_bill_data(uploaded_file.getvalue(), uploaded_file.name)
            if not extracted.get("buyer_gstin"):
                extracted["buyer_gstin"] = buyer_gstin
            st.session_state.current_bill = extracted
            st.session_state.last_uploaded_key = file_key

    bill = st.session_state.current_bill
    left_col, right_col = st.columns([1, 1.35], gap="large")

    with left_col:
        st.subheader("Source Document & Extraction Path")
        src_badge = "Signed e-Invoice QR (Zero-OCR Fast-Path)" if bill.get("source_type") == "EINVOICE_QR" else "PDF / OCR Layout Parser"
        st.info(f"**Extraction Engine:** {src_badge} | **Confidence:** {int(float(bill.get('confidence', 0.85)) * 100)}%")
        if bill.get("irn"):
            st.code(f"Verified IRN: {bill['irn']}", language="text")
        if uploaded_file is not None and uploaded_file.name.lower().endswith((".png", ".jpg", ".jpeg")):
            st.image(uploaded_file, caption=uploaded_file.name, use_container_width=True)
        st.text_area("Extracted Raw Payload / Bill Text", value=bill.get("raw_text", ""), height=260)

    with right_col:
        st.subheader("Side-by-Side Verification & Tax Guardrails")
        c1, c2 = st.columns(2)
        sup_name = c1.text_input("Supplier Name", value=bill.get("supplier_name", ""))
        sup_gstin = c2.text_input("Supplier GSTIN (15-digit)", value=bill.get("supplier_gstin", ""))

        c3, c4, c5 = st.columns(3)
        inv_no = c3.text_input("Invoice Number", value=bill.get("invoice_number", ""))
        inv_date = c4.text_input("Invoice Date (YYYY-MM-DD)", value=bill.get("invoice_date", ""))
        hsn_code = c5.text_input("HSN / SAC Code", value=bill.get("hsn_code", ""))

        item_desc = st.text_input("Item / Service Description", value=bill.get("item_description", ""))

        c6, c7, c8, c9 = st.columns(4)
        taxable_val = c6.number_input("Taxable Value (Rs)", value=float(bill.get("taxable_value", 0.0)), step=100.0)
        cgst_val = c7.number_input("CGST (Rs)", value=float(bill.get("cgst", 0.0)), step=10.0)
        sgst_val = c8.number_input("SGST (Rs)", value=float(bill.get("sgst", 0.0)), step=10.0)
        igst_val = c9.number_input("IGST (Rs)", value=float(bill.get("igst", 0.0)), step=10.0)

        c10, c11, c12 = st.columns([1.2, 1, 1.3])
        grand_total = c10.number_input("Grand Total (Rs)", value=float(bill.get("grand_total", 0.0)), step=100.0)
        rcm_flag = c11.checkbox("Reverse Charge (RCM)", value=bool(bill.get("reverse_charge", False)))
        gst_slab = c12.selectbox("Auto-Split Tax Slab", [18.0, 12.0, 5.0, 28.0, 0.0], index=0)

        if st.button("Auto-Calculate CGST/SGST or IGST from Taxable Value"):
            same_state = sup_gstin.strip()[:2] == buyer_gstin.strip()[:2] if len(sup_gstin.strip()) >= 2 else True
            recalc = recalculate_taxes(taxable_val, gst_slab, same_state)
            st.session_state.current_bill.update({
                "supplier_name": sup_name,
                "supplier_gstin": sup_gstin,
                "invoice_number": inv_no,
                "invoice_date": inv_date,
                "hsn_code": hsn_code,
                "item_description": item_desc,
                "taxable_value": taxable_val,
                "cgst": recalc["cgst"],
                "sgst": recalc["sgst"],
                "igst": recalc["igst"],
                "grand_total": recalc["grand_total"],
                "reverse_charge": rcm_flag,
            })
            st.rerun()

        edited_bill = {
            "source_type": bill.get("source_type", "MANUAL"),
            "irn": bill.get("irn", ""),
            "supplier_name": sup_name,
            "supplier_gstin": sup_gstin,
            "buyer_gstin": buyer_gstin,
            "invoice_number": inv_no,
            "invoice_date": inv_date,
            "hsn_code": hsn_code,
            "item_description": item_desc,
            "taxable_value": taxable_val,
            "cgst": cgst_val,
            "sgst": sgst_val,
            "igst": igst_val,
            "round_off": 0.0,
            "grand_total": grand_total,
            "reverse_charge": rcm_flag,
        }

        compliance = evaluate_gst_compliance(edited_bill, default_buyer_gstin=buyer_gstin)

        st.markdown(f"**Place of Supply:** `{compliance['place_of_supply']}` | **Tax Rule:** `{compliance['supply_type']}`")

        if compliance["is_blocked_17_5"]:
            st.error(f"**NOVELTY GUARDRAIL — SECTION 17(5) BLOCKED ITC DETECTED:** {compliance['section_17_5_reason']}. GST of Rs {compliance['blocked_itc']:.2f} will be routed to Ineligible Expense instead of Input Tax Credit.")
        else:
            st.success(f"**ITC Eligibility Verified:** Rs {compliance['eligible_itc']:.2f} eligible for Input Tax Credit claim.")

        for err in compliance["errors"]:
            st.error(err)
        for warn in compliance["warnings"]:
            st.warning(warn)

        if st.button("Post Voucher to Double-Entry Ledger", type="primary", use_container_width=True):
            if not compliance["is_valid"]:
                st.error("Fix the GST validation errors above before posting to the statutory ledger.")
            else:
                try:
                    v_no, erp_json = save_voucher(edited_bill, compliance)
                    st.session_state.last_erp_payload = erp_json
                    st.success(f"Voucher {v_no} posted to Double-Entry Ledger and mapped for ERPNext India Compliance!")
                except ValueError as dup_err:
                    st.error(str(dup_err))

with tab2:
    invoices = fetch_all_invoices()
    journals = fetch_all_journals()

    m1, m2, m3, m4 = st.columns(4)
    total_spend = sum(float(x["grand_total"]) for x in invoices)
    total_elig_itc = sum(float(x["eligible_itc"]) for x in invoices)
    total_blk_itc = sum(float(x["blocked_itc"]) for x in invoices)
    m1.metric("Booked Vouchers", len(invoices))
    m2.metric("Total Purchase Value", f"Rs {total_spend:,.2f}")
    m3.metric("Eligible Input Tax Credit", f"Rs {total_elig_itc:,.2f}")
    m4.metric("Blocked ITC Saved (Sec 17(5))", f"Rs {total_blk_itc:,.2f}")

    st.subheader("GST Purchase Register")
    if invoices:
        st.dataframe(pd.DataFrame(invoices), use_container_width=True)
    else:
        st.info("No vouchers posted yet. Post a bill in Tab 1 to see live double-entry accounting.")

    st.subheader("Automated Double-Entry Journal Vouchers (Debits = Credits)")
    if journals:
        st.dataframe(pd.DataFrame(journals), use_container_width=True)

    st.subheader("Headless ERPNext + India Compliance REST API Payload (/api/resource/Purchase Invoice)")
    preview_payload = st.session_state.last_erp_payload or build_erpnext_payload(
        st.session_state.current_bill,
        evaluate_gst_compliance(st.session_state.current_bill, buyer_gstin),
    )
    st.json(preview_payload)

with tab3:
    st.subheader("AI-Assisted GSTR-2B / Invoice Management System (IMS) Reconciler")
    st.write("Cross-checks your booked scanned bills against GSTN portal GSTR-2B JSON and recommends **ACCEPT**, **KEEP PENDING**, or **FOLLOW UP**.")

    col_a, col_b = st.columns([1.2, 1])
    uploaded_2b = col_a.file_uploader("Upload Portal GSTR-2B / IMS JSON File", type=["json"])
    if col_b.button("Generate & Run Sample GSTR-2B JSON (Demo)", use_container_width=True):
        sample_2b_str = build_sample_gstr2b_json(buyer_gstin=buyer_gstin, fp=filing_period)
        st.session_state.sample_2b_text = sample_2b_str
        st.session_state.ims_df = reconcile_ims_gstr2b(sample_2b_str)

    if uploaded_2b is not None:
        raw_2b_text = uploaded_2b.getvalue().decode("utf-8")
        st.session_state.ims_df = reconcile_ims_gstr2b(raw_2b_text)

    if st.session_state.ims_df is not None and not st.session_state.ims_df.empty:
        st.dataframe(st.session_state.ims_df, use_container_width=True)
    else:
        st.info("Post 1-3 bills in Tab 1, then click 'Generate & Run Sample GSTR-2B JSON (Demo)' to see automated IMS action recommendations.")

with tab4:
    st.subheader("One-Click Statutory Tax Filing Outputs")
    st.write("Exports a formatted multi-sheet CA Excel workbook (`GST_Purchase_Register`, `HSN_Summary_Table12`, `Blocked_ITC_Sec17_5`, `Double_Entry_Ledger`, `GSTR2B_IMS_Actions`) and a GSTN portal-ready `GSTR-1` JSON file.")

    excel_bytes = generate_gst_excel_bytes(ims_df=st.session_state.ims_df)
    gstr1_json_str = generate_gstr1_json(company_gstin=buyer_gstin, filing_period=filing_period)

    dl1, dl2 = st.columns(2)
    dl1.download_button(
        label="Download CA-Ready GST Excel Workbook (.xlsx)",
        data=excel_bytes,
        file_name=f"GST_Compliance_Report_{filing_period}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        type="primary",
        use_container_width=True,
    )
    dl2.download_button(
        label="Download GSTN Portal GSTR-1 JSON (.json)",
        data=gstr1_json_str,
        file_name=f"GSTR1_{buyer_gstin}_{filing_period}.json",
        mime="application/json",
        use_container_width=True,
    )

    with st.expander("Preview Portal-Compliant GSTR-1 JSON Output"):
        st.code(gstr1_json_str, language="json")
