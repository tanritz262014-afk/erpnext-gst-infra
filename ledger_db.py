import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "ledger.db")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Initialize SQLite tables for GST Purchase Vouchers and Double-Entry Journals."""
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS invoices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            voucher_no TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            source_type TEXT,
            supplier_name TEXT NOT NULL,
            supplier_gstin TEXT NOT NULL,
            buyer_gstin TEXT,
            invoice_number TEXT NOT NULL,
            invoice_date TEXT NOT NULL,
            place_of_supply TEXT,
            supply_type TEXT,
            hsn_code TEXT,
            item_description TEXT,
            taxable_value REAL NOT NULL,
            cgst REAL NOT NULL,
            sgst REAL NOT NULL,
            igst REAL NOT NULL,
            round_off REAL DEFAULT 0.0,
            grand_total REAL NOT NULL,
            reverse_charge INTEGER DEFAULT 0,
            is_blocked_17_5 INTEGER DEFAULT 0,
            section_17_5_reason TEXT,
            eligible_itc REAL NOT NULL,
            blocked_itc REAL NOT NULL,
            irn TEXT
        )
        """
    )

    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS journal_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            voucher_no TEXT NOT NULL,
            posting_date TEXT NOT NULL,
            account_head TEXT NOT NULL,
            debit REAL NOT NULL,
            credit REAL NOT NULL,
            narration TEXT
        )
        """
    )

    conn.commit()
    conn.close()


def save_voucher(bill: Dict[str, Any], compliance: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """Validate duplicate guard, save invoice, and post balanced double-entry ledger lines."""
    init_db()
    conn = get_connection()
    cur = conn.cursor()

    sup_gstin = (bill.get("supplier_gstin") or "").strip().upper()
    inv_no = (bill.get("invoice_number") or "").strip().upper()

    # Duplicate Invoice Prevention (blocks double-claiming Input Tax Credit)
    cur.execute(
        "SELECT voucher_no FROM invoices WHERE UPPER(supplier_gstin) = ? AND UPPER(invoice_number) = ?",
        (sup_gstin, inv_no),
    )
    existing = cur.fetchone()
    if existing:
        conn.close()
        raise ValueError(
            f"Duplicate Invoice Blocked: Bill '{inv_no}' from GSTIN '{sup_gstin}' is already booked under {existing['voucher_no']}."
        )

    cur.execute("SELECT COUNT(*) AS cnt FROM invoices")
    next_seq = (cur.fetchone()["cnt"] or 0) + 1
    voucher_no = f"PUR-2026-{next_seq:04d}"

    taxable = round(float(bill.get("taxable_value") or 0.0), 2)
    cgst = round(float(bill.get("cgst") or 0.0), 2)
    sgst = round(float(bill.get("sgst") or 0.0), 2)
    igst = round(float(bill.get("igst") or 0.0), 2)
    round_off = round(float(bill.get("round_off") or 0.0), 2)
    grand_total = round(float(bill.get("grand_total") or 0.0), 2)
    is_blocked = 1 if compliance.get("is_blocked_17_5") else 0
    eligible_itc = round(float(compliance.get("eligible_itc") or 0.0), 2)
    blocked_itc = round(float(compliance.get("blocked_itc") or 0.0), 2)
    inv_date = bill.get("invoice_date") or datetime.today().strftime("%Y-%m-%d")
    supplier_name = (bill.get("supplier_name") or "Unknown Vendor").strip()

    cur.execute(
        """
        INSERT INTO invoices (
            voucher_no, created_at, source_type, supplier_name, supplier_gstin,
            buyer_gstin, invoice_number, invoice_date, place_of_supply, supply_type,
            hsn_code, item_description, taxable_value, cgst, sgst, igst, round_off,
            grand_total, reverse_charge, is_blocked_17_5, section_17_5_reason,
            eligible_itc, blocked_itc, irn
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            voucher_no,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            bill.get("source_type", "MANUAL"),
            supplier_name,
            sup_gstin,
            (bill.get("buyer_gstin") or "").strip().upper(),
            inv_no,
            inv_date,
            compliance.get("place_of_supply", ""),
            compliance.get("supply_type", ""),
            bill.get("hsn_code", ""),
            bill.get("item_description", ""),
            taxable,
            cgst,
            sgst,
            igst,
            round_off,
            grand_total,
            1 if bill.get("reverse_charge") else 0,
            is_blocked,
            compliance.get("section_17_5_reason", ""),
            eligible_itc,
            blocked_itc,
            bill.get("irn", ""),
        ),
    )

    # Post Double-Entry Accounting Lines (Total Debits == Total Credits)
    journal_rows: List[Tuple[str, str, str, float, float, str]] = []
    base_debit = round(taxable + round_off, 2)
    journal_rows.append(
        (voucher_no, inv_date, "Purchases / Direct Expenses", base_debit, 0.0, f"Bill {inv_no} - {bill.get('item_description', '')}")
    )

    if is_blocked:
        # Section 17(5): Ineligible GST is expensed, NOT debited to Input Tax Credit ledger
        total_blocked_tax = round(cgst + sgst + igst, 2)
        if total_blocked_tax > 0:
            journal_rows.append(
                (voucher_no, inv_date, "Ineligible GST Expense (Sec 17(5) Blocked ITC)", total_blocked_tax, 0.0, compliance.get("section_17_5_reason", ""))
            )
    else:
        if cgst > 0:
            journal_rows.append((voucher_no, inv_date, "Input CGST Receivable", cgst, 0.0, f"CGST on {inv_no}"))
        if sgst > 0:
            journal_rows.append((voucher_no, inv_date, "Input SGST Receivable", sgst, 0.0, f"SGST on {inv_no}"))
        if igst > 0:
            journal_rows.append((voucher_no, inv_date, "Input IGST Receivable", igst, 0.0, f"IGST on {inv_no}"))

    journal_rows.append(
        (voucher_no, inv_date, f"Sundry Creditors - {supplier_name}", 0.0, grand_total, f"Payable against {inv_no} ({sup_gstin})")
    )

    cur.executemany(
        """
        INSERT INTO journal_entries (voucher_no, posting_date, account_head, debit, credit, narration)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        journal_rows,
    )

    conn.commit()
    conn.close()

    erpnext_payload = build_erpnext_payload(bill, compliance, voucher_no)
    return voucher_no, erpnext_payload


def build_erpnext_payload(bill: Dict[str, Any], compliance: Dict[str, Any], voucher_no: str = "DRAFT") -> Dict[str, Any]:
    """Generate REST API JSON payload ready for ERPNext + India Compliance (/api/resource/Purchase Invoice)."""
    is_intra = compliance.get("is_intra_state", True)
    tax_rows = []
    if is_intra:
        if float(bill.get("cgst") or 0) > 0:
            tax_rows.append({
                "charge_type": "On Net Total",
                "account_head": "Input Tax CGST - DEMO",
                "description": "CGST",
                "tax_amount": float(bill.get("cgst") or 0.0),
            })
        if float(bill.get("sgst") or 0) > 0:
            tax_rows.append({
                "charge_type": "On Net Total",
                "account_head": "Input Tax SGST - DEMO",
                "description": "SGST",
                "tax_amount": float(bill.get("sgst") or 0.0),
            })
    else:
        if float(bill.get("igst") or 0) > 0:
            tax_rows.append({
                "charge_type": "On Net Total",
                "account_head": "Input Tax IGST - DEMO",
                "description": "IGST",
                "tax_amount": float(bill.get("igst") or 0.0),
            })

    return {
        "doctype": "Purchase Invoice",
        "external_ref_id": voucher_no,
        "supplier": bill.get("supplier_name", "Unknown Vendor"),
        "supplier_gstin": (bill.get("supplier_gstin") or "").upper(),
        "company_gstin": (bill.get("buyer_gstin") or "").upper(),
        "gst_category": "Registered Regular",
        "place_of_supply": compliance.get("place_of_supply", ""),
        "bill_no": (bill.get("invoice_number") or "").upper(),
        "bill_date": bill.get("invoice_date", ""),
        "is_reverse_charge": 1 if bill.get("reverse_charge") else 0,
        "irn": bill.get("irn", ""),
        "items": [
            {
                "item_name": bill.get("item_description", "General Business Expense"),
                "gst_hsn_code": str(bill.get("hsn_code") or ""),
                "qty": 1,
                "rate": float(bill.get("taxable_value") or 0.0),
                "amount": float(bill.get("taxable_value") or 0.0),
                "is_ineligible_for_itc": 1 if compliance.get("is_blocked_17_5") else 0,
            }
        ],
        "taxes": tax_rows,
        "grand_total": float(bill.get("grand_total") or 0.0),
    }


def fetch_all_invoices() -> List[Dict[str, Any]]:
    init_db()
    conn = get_connection()
    rows = conn.execute("SELECT * FROM invoices ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def fetch_all_journals() -> List[Dict[str, Any]]:
    init_db()
    conn = get_connection()
    rows = conn.execute("SELECT * FROM journal_entries ORDER BY id ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def clear_demo_db() -> None:
    init_db()
    conn = get_connection()
    conn.execute("DELETE FROM journal_entries")
    conn.execute("DELETE FROM invoices")
    conn.commit()
    conn.close()
