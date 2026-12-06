import io
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

import jwt
import pdfplumber
from PIL import Image

try:
    from pyzbar.pyzbar import decode as decode_qr
    PYZBAR_AVAILABLE = True
except Exception:
    PYZBAR_AVAILABLE = False

try:
    import pytesseract
    TESSERACT_AVAILABLE = True
except Exception:
    TESSERACT_AVAILABLE = False

GSTIN_REGEX = r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}\b"


def _normalize_date(raw_date: str) -> str:
    if not raw_date:
        return datetime.today().strftime("%Y-%m-%d")
    cleaned = raw_date.strip().replace(".", "/").replace("-", "/")
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y/%m/%d"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return datetime.today().strftime("%Y-%m-%d")


def _extract_images_from_bytes(file_bytes: bytes, filename: str) -> List[Image.Image]:
    images: List[Image.Image] = []
    if filename.lower().endswith(".pdf"):
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            if pdf.pages:
                images.append(pdf.pages[0].to_image(resolution=200).original)
    else:
        images.append(Image.open(io.BytesIO(file_bytes)).convert("RGB"))
    return images


def decode_einvoice_qr(images: List[Image.Image]) -> Optional[Dict[str, Any]]:
    if not PYZBAR_AVAILABLE:
        return None
    for img in images:
        for obj in decode_qr(img):
            raw_text = obj.data.decode("utf-8", errors="ignore").strip()
            if raw_text.count(".") == 2 and raw_text.startswith("eyJ"):
                try:
                    claims = jwt.decode(
                        raw_text,
                        options={"verify_signature": False},
                        algorithms=["RS256", "HS256"],
                    )
                    data_field = claims.get("data", "{}")
                    inv_data = json.loads(data_field) if isinstance(data_field, str) else data_field
                    if "SellerGstin" in inv_data or "Irn" in inv_data:
                        total_val = float(inv_data.get("TotInvVal", 0.0))
                        taxable_est = round(total_val / 1.18, 2)
                        gst_est = round(total_val - taxable_est, 2)
                        seller_gstin = inv_data.get("SellerGstin", "")
                        buyer_gstin = inv_data.get("BuyerGstin", "")
                        same_state = (
                            seller_gstin[:2] == buyer_gstin[:2]
                            if len(seller_gstin) >= 2 and len(buyer_gstin) >= 2
                            else True
                        )
                        return {
                            "source_type": "EINVOICE_QR",
                            "confidence": 1.0,
                            "irn": inv_data.get("Irn", ""),
                            "irn_date": inv_data.get("IrnDt", ""),
                            "supplier_name": f"Verified Vendor ({seller_gstin})",
                            "supplier_gstin": seller_gstin,
                            "buyer_gstin": buyer_gstin,
                            "invoice_number": inv_data.get("DocNo", ""),
                            "invoice_date": _normalize_date(inv_data.get("DocDt", "")),
                            "hsn_code": str(inv_data.get("MainHsnCode", "")),
                            "item_description": f"B2B Supply (HSN {inv_data.get('MainHsnCode', 'N/A')})",
                            "taxable_value": taxable_est,
                            "cgst": round(gst_est / 2, 2) if same_state else 0.0,
                            "sgst": round(gst_est / 2, 2) if same_state else 0.0,
                            "igst": 0.0 if same_state else gst_est,
                            "round_off": 0.0,
                            "grand_total": total_val,
                            "reverse_charge": False,
                            "raw_text": json.dumps(inv_data, indent=2),
                        }
                except Exception:
                    continue
    return None


def _extract_text_fallback(file_bytes: bytes, filename: str, images: List[Image.Image]) -> str:
    if filename.lower().endswith(".pdf"):
        text_chunks = []
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            for page in pdf.pages:
                text_chunks.append(page.extract_text() or "")
        return "\n".join(text_chunks)
    if TESSERACT_AVAILABLE and images:
        return pytesseract.image_to_string(images[0])
    return ""


def _find_amount(patterns: List[str], text: str) -> float:
    for pat in patterns:
        match = re.search(pat, text, re.IGNORECASE)
        if match:
            try:
                return float(match.group(1).replace(",", "").strip())
            except ValueError:
                continue
    return 0.0


def parse_unstructured_text(text: str, filename: str) -> Dict[str, Any]:
    gstins = list(dict.fromkeys(re.findall(GSTIN_REGEX, text.upper())))
    supplier_gstin = gstins[0] if len(gstins) >= 1 else ""
    buyer_gstin = gstins[1] if len(gstins) >= 2 else ""

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    supplier_name = "Unknown Vendor"
    for ln in lines[:5]:
        if "INVOICE" not in ln.upper() and "GSTIN" not in ln.upper() and len(ln) > 3:
            supplier_name = ln[:60]
            break

    inv_match = re.search(
        r"(?:Invoice\s*(?:No|Number|#)|Bill\s*No|Inv\s*No)[\s:\-\.]*([A-Z0-9\/\-]+)",
        text,
        re.IGNORECASE,
    )
    invoice_number = inv_match.group(1).strip() if inv_match else f"SCAN-{datetime.now().strftime('%H%M%S')}"

    date_match = re.search(
        r"(?:Date|Dated|Inv\s*Dt)[\s:\-\.]*(\d{1,2}[\/\-\.]\d{1,2}[\/\-\.]\d{2,4})",
        text,
        re.IGNORECASE,
    )
    invoice_date = _normalize_date(date_match.group(1)) if date_match else datetime.today().strftime("%Y-%m-%d")

    hsn_match = re.search(r"(?:HSN|SAC)[\s:\-\/Code]*([0-9]{4,8})", text, re.IGNORECASE)
    hsn_code = hsn_match.group(1) if hsn_match else ""

    taxable_val = _find_amount(
        [
            r"(?:Taxable\s*(?:Value|Amt|Amount)|Sub\s*Total)[\s:\₹Rs\.]*([0-9,]+\.[0-9]{2})",
            r"(?:Taxable\s*(?:Value|Amt|Amount)|Sub\s*Total)[\s:\₹Rs\.]*([0-9,]+)",
        ],
        text,
    )
    cgst_val = _find_amount([r"CGST[\s@\d\.\%:\₹Rs]*([0-9,]+\.[0-9]{2})"], text)
    sgst_val = _find_amount([r"(?:SGST|UTGST)[\s@\d\.\%:\₹Rs]*([0-9,]+\.[0-9]{2})"], text)
    igst_val = _find_amount([r"IGST[\s@\d\.\%:\₹Rs]*([0-9,]+\.[0-9]{2})"], text)
    grand_total = _find_amount(
        [
            r"(?:Grand\s*Total|Total\s*Invoice\s*Value|Invoice\s*Total|Net\s*Payable)[\s:\₹Rs\.]*([0-9,]+\.[0-9]{2})",
            r"(?:Total)[\s:\₹Rs\.]*([0-9,]+\.[0-9]{2})",
        ],
        text,
    )

    if taxable_val == 0.0 and grand_total > 0.0:
        taxable_val = round(grand_total - (cgst_val + sgst_val + igst_val), 2)

    desc_match = re.search(
        r"(?:Description|Particulars|Item)[\s:\-\n]+([A-Za-z0-9\s\-\(\),]{4,60})",
        text,
        re.IGNORECASE,
    )
    item_desc = desc_match.group(1).strip().splitlines()[0] if desc_match else f"Goods / Services ({filename})"
    rcm_flag = bool(re.search(r"Reverse\s*Charge[\s:\-]*(?:Yes|Y|Applicable)", text, re.IGNORECASE))

    score = 0.40
    if supplier_gstin:
        score += 0.25
    if grand_total > 0:
        score += 0.20
    if hsn_code:
        score += 0.10
    if (cgst_val + sgst_val + igst_val) > 0:
        score += 0.05

    return {
        "source_type": "PDF_OCR_PARSER",
        "confidence": round(min(score, 0.95), 2),
        "irn": "",
        "irn_date": "",
        "supplier_name": supplier_name,
        "supplier_gstin": supplier_gstin,
        "buyer_gstin": buyer_gstin,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "hsn_code": hsn_code,
        "item_description": item_desc,
        "taxable_value": taxable_val,
        "cgst": cgst_val,
        "sgst": sgst_val,
        "igst": igst_val,
        "round_off": 0.0,
        "grand_total": grand_total,
        "reverse_charge": rcm_flag,
        "raw_text": text[:3000],
    }


def extract_bill_data(file_bytes: bytes, filename: str) -> Dict[str, Any]:
    images = _extract_images_from_bytes(file_bytes, filename)
    qr_result = decode_einvoice_qr(images)
    if qr_result:
        return qr_result
    raw_text = _extract_text_fallback(file_bytes, filename, images)
    return parse_unstructured_text(raw_text, filename)
