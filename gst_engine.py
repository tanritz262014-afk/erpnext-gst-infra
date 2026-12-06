import re
from typing import Any, Dict, List, Tuple

GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")

INDIAN_STATES: Dict[str, str] = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab",
    "04": "Chandigarh", "05": "Uttarakhand", "06": "Haryana",
    "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram",
    "16": "Tripura", "17": "Meghalaya", "18": "Assam",
    "19": "West Bengal", "20": "Jharkhand", "21": "Odisha",
    "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "25": "Daman & Diu", "26": "Dadra & Nagar Haveli and Daman & Diu",
    "27": "Maharashtra", "28": "Andhra Pradesh (Old)", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala",
    "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman & Nicobar Islands",
    "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh",
    "97": "Other Territory",
}

BLOCKED_HSN_PREFIXES: Dict[str, str] = {
    "9963": "Section 17(5)(b)(i) - Food, beverages, outdoor catering, or restaurant services",
    "8703": "Section 17(5)(a) - Motor vehicles for transport of persons (seating <= 13)",
    "9964": "Section 17(5)(b)(i) - Rent-a-cab / passenger transport services",
    "9995": "Section 17(5)(b)(ii) - Membership of a club, health, or fitness centre",
    "9996": "Section 17(5)(b)(ii) - Club / recreational / wellness membership",
    "9954": "Section 17(5)(c)/(d) - Works contract / construction of immovable property",
}

BLOCKED_KEYWORDS: List[Tuple[str, str]] = [
    ("restaurant", "Section 17(5)(b)(i) - Food & restaurant expense"),
    ("catering", "Section 17(5)(b)(i) - Outdoor catering service"),
    ("lunch", "Section 17(5)(b)(i) - Food & beverages"),
    ("dinner", "Section 17(5)(b)(i) - Food & beverages"),
    ("swigg", "Section 17(5)(b)(i) - Food delivery / beverages"),
    ("zomato", "Section 17(5)(b)(i) - Food delivery / beverages"),
    ("uber", "Section 17(5)(b)(i) - Rent-a-cab / employee transit"),
    ("ola", "Section 17(5)(b)(i) - Rent-a-cab / employee transit"),
    ("cab", "Section 17(5)(b)(i) - Rent-a-cab service"),
    ("taxi", "Section 17(5)(b)(i) - Rent-a-cab service"),
    ("club", "Section 17(5)(b)(ii) - Club membership"),
    ("gym", "Section 17(5)(b)(ii) - Health & fitness membership"),
    ("fitness", "Section 17(5)(b)(ii) - Health & fitness membership"),
    ("car repair", "Section 17(5)(ab) - Servicing/repair of ineligible motor vehicle"),
    ("vehicle service", "Section 17(5)(ab) - Servicing/repair of ineligible motor vehicle"),
    ("gift", "Section 17(5)(h) - Goods disposed of by way of gift or free samples"),
]


def compute_gstin_check_digit(gstin_14: str) -> str:
    total = 0
    for idx, ch in enumerate(gstin_14.upper()):
        digit = GSTIN_CHARSET.index(ch)
        factor = 2 if idx % 2 != 0 else 1
        prod = digit * factor
        total += (prod // 36) + (prod % 36)
    check_val = (36 - (total % 36)) % 36
    return GSTIN_CHARSET[check_val]


def validate_gstin(gstin: str) -> Dict[str, Any]:
    cleaned = (gstin or "").strip().upper()
    if not cleaned:
        return {"is_valid": False, "checksum_valid": False, "state_code": "", "state_name": "Unknown", "message": "GSTIN is missing."}
    if len(cleaned) != 15 or not GSTIN_PATTERN.match(cleaned):
        return {"is_valid": False, "checksum_valid": False, "state_code": cleaned[:2] if len(cleaned) >= 2 else "", "state_name": INDIAN_STATES.get(cleaned[:2], "Invalid State"), "message": "Invalid 15-character GSTIN format."}
    state_code = cleaned[:2]
    if state_code not in INDIAN_STATES:
        return {"is_valid": False, "checksum_valid": False, "state_code": state_code, "state_name": "Invalid State", "message": f"Unknown Indian state code '{state_code}'."}
    expected_check = compute_gstin_check_digit(cleaned[:14])
    checksum_ok = cleaned[14] == expected_check
    return {
        "is_valid": True,
        "checksum_valid": checksum_ok,
        "state_code": state_code,
        "state_name": INDIAN_STATES[state_code],
        "message": f"Valid GSTIN ({state_code}-{INDIAN_STATES[state_code]})" if checksum_ok else f"Format valid, but check digit '{cleaned[14]}' != expected '{expected_check}' (verify OCR).",
    }


def detect_section_17_5(item_description: str, hsn_code: str) -> Tuple[bool, str]:
    hsn_clean = re.sub(r"\D", "", hsn_code or "")
    for prefix, reason in BLOCKED_HSN_PREFIXES.items():
        if hsn_clean.startswith(prefix):
            return True, reason
    desc_lower = (item_description or "").lower()
    for kw, reason in BLOCKED_KEYWORDS:
        if kw in desc_lower:
            return True, reason
    return False, "Eligible Business Input (No Section 17(5) restriction detected)"


def recalculate_taxes(taxable_value: float, gst_rate: float, is_intra_state: bool) -> Dict[str, float]:
    total_tax = round(taxable_value * (gst_rate / 100.0), 2)
    if is_intra_state:
        cgst = round(total_tax / 2.0, 2)
        sgst = round(total_tax - cgst, 2)
        igst = 0.0
    else:
        cgst = 0.0
        sgst = 0.0
        igst = total_tax
    return {"cgst": cgst, "sgst": sgst, "igst": igst, "grand_total": round(taxable_value + cgst + sgst + igst, 2)}


def evaluate_gst_compliance(bill: Dict[str, Any], default_buyer_gstin: str = "33AABCT3518Q1Z2") -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    supplier_gstin = (bill.get("supplier_gstin") or "").strip().upper()
    buyer_gstin = (bill.get("buyer_gstin") or default_buyer_gstin).strip().upper()

    sup_check = validate_gstin(supplier_gstin)
    buy_check = validate_gstin(buyer_gstin)

    if not sup_check["is_valid"]:
        errors.append(f"Supplier GSTIN Error: {sup_check['message']}")
    elif not sup_check["checksum_valid"]:
        warnings.append(f"Supplier GSTIN Warning: {sup_check['message']}")

    if not buy_check["is_valid"]:
        warnings.append(f"Buyer GSTIN Warning: {buy_check['message']}")
    elif not buy_check["checksum_valid"]:
        warnings.append(f"Buyer GSTIN Warning: {buy_check['message']}")

    sup_state = sup_check["state_code"]
    pos_state = buy_check["state_code"] or sup_state
    pos_label = f"{pos_state}-{INDIAN_STATES.get(pos_state, 'Unknown')}" if pos_state else "Unknown"

    is_intra_state = (sup_state == pos_state) if (sup_state and pos_state) else True
    supply_type = "Intra-State (CGST + SGST)" if is_intra_state else "Inter-State (IGST)"

    taxable = float(bill.get("taxable_value") or 0.0)
    cgst = float(bill.get("cgst") or 0.0)
    sgst = float(bill.get("sgst") or 0.0)
    igst = float(bill.get("igst") or 0.0)
    round_off = float(bill.get("round_off") or 0.0)
    grand_total = float(bill.get("grand_total") or 0.0)
    total_tax = round(cgst + sgst + igst, 2)

    if sup_state and pos_state:
        if is_intra_state and igst > 0:
            errors.append(f"Place of Supply Violation: Supplier ({sup_state}) and Buyer ({pos_state}) are in the same state; IGST must be 0 and CGST+SGST must apply.")
        if not is_intra_state and (cgst > 0 or sgst > 0):
            errors.append(f"Place of Supply Violation: Supplier ({sup_state}) and Buyer ({pos_state}) are in different states; IGST must apply instead of CGST/SGST.")

    if is_intra_state and abs(cgst - sgst) > 0.50:
        errors.append(f"Tax Split Error: CGST (₹{cgst:.2f}) and SGST (₹{sgst:.2f}) must be equal.")

    computed_total = round(taxable + total_tax + round_off, 2)
    if abs(computed_total - grand_total) > 1.0:
        errors.append(f"Math Mismatch: Taxable (₹{taxable:.2f}) + Tax (₹{total_tax:.2f}) + Round-off (₹{round_off:.2f}) = ₹{computed_total:.2f}, but Grand Total is ₹{grand_total:.2f}.")

    hsn_clean = re.sub(r"\D", "", str(bill.get("hsn_code") or ""))
    if len(hsn_clean) < 4:
        warnings.append("HSN/SAC Code is missing or fewer than 4 digits (mandatory for B2B GST filing).")

    auto_blocked, reason_17_5 = detect_section_17_5(bill.get("item_description", ""), hsn_clean)
    is_blocked = bool(bill.get("is_blocked_17_5")) if "is_blocked_17_5" in bill else auto_blocked
    if is_blocked and not auto_blocked:
        reason_17_5 = "Marked as Ineligible / Blocked ITC under Section 17(5) during review"

    eligible_itc = 0.0 if is_blocked else total_tax
    blocked_itc = total_tax if is_blocked else 0.0
    gst_rate = round((total_tax / taxable) * 100, 2) if taxable > 0 else 0.0

    return {
        "is_valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "supply_type": supply_type,
        "is_intra_state": is_intra_state,
        "place_of_supply": pos_label,
        "supplier_state_name": sup_check["state_name"],
        "buyer_state_name": buy_check["state_name"],
        "effective_gst_rate": gst_rate,
        "total_tax": total_tax,
        "is_blocked_17_5": is_blocked,
        "section_17_5_reason": reason_17_5,
        "eligible_itc": eligible_itc,
        "blocked_itc": blocked_itc,
    }
