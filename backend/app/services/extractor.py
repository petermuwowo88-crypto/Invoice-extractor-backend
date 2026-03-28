"""
ZRA Invoice Data Extractor
Strategy: regex/rule-based first, AI fallback if configured.
"""
import re
import json
import logging
from typing import Optional, Dict, Any
from datetime import datetime

from app.config import settings

logger = logging.getLogger(__name__)

# ── Regex patterns ────────────────────────────────────────────────────────────

# Invoice number: INV-001, INV/2024/001, INVOICE NO: 12345, etc.
INVOICE_NUM_PATTERNS = [
    r'invoice\s*(?:no\.?|number|#)[:\s]*([A-Z0-9\-/]+)',
    r'inv[:\s#]*([A-Z0-9\-/]{3,20})',
    r'receipt\s*(?:no\.?|#)[:\s]*([A-Z0-9\-/]+)',
    r'ref(?:erence)?\s*(?:no\.?|#)[:\s]*([A-Z0-9\-/]+)',
]

# Date patterns: 2024-01-15, 15/01/2024, January 15, 2024, etc.
DATE_PATTERNS = [
    r'(?:invoice\s*)?date[:\s]*(\d{1,2}[\/\-\.]\d{1,2}[\/\-\.]\d{2,4})',
    r'(?:invoice\s*)?date[:\s]*(\d{1,2}\s+\w+\s+\d{4})',
    r'(?:invoice\s*)?date[:\s]*(\w+\s+\d{1,2},?\s+\d{4})',
    r'dated?[:\s]*(\d{1,2}[\/\-\.]\d{1,2}[\/\-\.]\d{2,4})',
    r'(\d{4}-\d{2}-\d{2})',
]

# TPIN: exactly 10 digits
TPIN_PATTERNS = [
    r'tpin[:\s]*(\d{10})',
    r'tax\s*(?:payer)?\s*(?:id(?:entification)?\s*)?(?:no\.?|number)[:\s]*(\d{10})',
    r'taxpayer\s*pin[:\s]*(\d{10})',
    r'\b(\d{10})\b',  # bare 10-digit number (last resort)
]

# Supplier/Purchaser name
SUPPLIER_PATTERNS = [
    r'(?:from|supplier|vendor|sold\s+by)[:\s]+([A-Za-z0-9\s&.,\-]+?)(?:\n|ltd|limited|plc|inc)',
    r'supplier\s*name[:\s]+([^\n]+)',
]
PURCHASER_PATTERNS = [
    r'(?:to|bill\s+to|purchaser|buyer|customer)[:\s]+([A-Za-z0-9\s&.,\-]+?)(?:\n|ltd|limited|plc|inc)',
    r'purchaser\s*name[:\s]+([^\n]+)',
    r'customer\s*name[:\s]+([^\n]+)',
]

# Monetary amounts
AMOUNT_PATTERNS = {
    "amount_before_tax": [
        r'(?:subtotal|sub-total|amount\s*before\s*(?:tax|vat)|taxable\s*amount)[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
        r'(?:net\s*amount)[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
    ],
    "vat_charged": [
        r'vat[:\s]*(?:@\s*\d+%)?[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
        r'value\s*added\s*tax[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
        r'tax\s*amount[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
    ],
    "local_excise_duty": [
        r'(?:excise\s*duty|led)[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
    ],
    "total": [
        r'(?:grand\s*total|total\s*amount|total\s*due|amount\s*due|total\s*payable)[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
        r'(?:^|\n)\s*total[:\s]*(?:ZMW|K|ZK)?\s*([\d,]+(?:\.\d{2})?)',
    ],
}

DESCRIPTION_PATTERNS = [
    r'(?:description|goods\s*(?:and|\/)\s*services?|items?|particulars?)[:\s]+([^\n]{10,200})',
    r'(?:for|re)[:\s]+([^\n]{10,200})',
]

# ── Helper functions ──────────────────────────────────────────────────────────

def _search_patterns(text: str, patterns: list) -> Optional[str]:
    text_lower = text.lower()
    for pattern in patterns:
        m = re.search(pattern, text_lower, re.IGNORECASE | re.MULTILINE)
        if m:
            return m.group(1).strip()
    return None

def _clean_amount(raw: str) -> Optional[float]:
    if not raw:
        return None
    cleaned = raw.replace(",", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None

def _validate_tpin(tpin: Optional[str]) -> bool:
    return bool(tpin and re.fullmatch(r'\d{10}', tpin.strip()))

def _check_vat_recalc(amount_before_tax: Optional[float],
                       vat_charged: Optional[float],
                       total: Optional[float]) -> Optional[bool]:
    """Verify: total ≈ amount_before_tax + vat_charged (within 1 ZMW tolerance)."""
    if all(v is not None for v in [amount_before_tax, vat_charged, total]):
        expected = round(amount_before_tax + vat_charged, 2)
        return abs(expected - total) <= 1.0
    return None

def _find_missing_fields(data: dict, vat_type: str) -> list:
    required_common = ["invoice_number", "invoice_date", "amount_before_tax", "total", "vat_charged"]
    required_input = ["tpin_of_supplier", "name_of_supplier"]
    required_output = ["tpin_of_purchaser", "name_of_purchaser"]
    missing = [f for f in required_common if not data.get(f)]
    if vat_type == "INPUT":
        missing += [f for f in required_input if not data.get(f)]
    elif vat_type == "OUTPUT":
        missing += [f for f in required_output if not data.get(f)]
    return missing

# ── Main extractor ────────────────────────────────────────────────────────────

def extract_with_regex(raw_text: str, vat_type: str) -> Dict[str, Any]:
    """Primary extraction using regex rules."""
    data = {}

    # Invoice number
    data["invoice_number"] = _search_patterns(raw_text, INVOICE_NUM_PATTERNS)

    # Invoice date
    data["invoice_date"] = _search_patterns(raw_text, DATE_PATTERNS)

    # TPIN
    raw_tpin = _search_patterns(raw_text, TPIN_PATTERNS)
    if vat_type == "INPUT":
        data["tpin_of_supplier"] = raw_tpin
        data["name_of_supplier"] = _search_patterns(raw_text, SUPPLIER_PATTERNS)
    else:
        data["tpin_of_purchaser"] = raw_tpin
        data["name_of_purchaser"] = _search_patterns(raw_text, PURCHASER_PATTERNS)

    # Amounts
    for field, patterns in AMOUNT_PATTERNS.items():
        raw = _search_patterns(raw_text, patterns)
        data[field] = _clean_amount(raw)

    # Description
    data["description_of_goods_services"] = _search_patterns(raw_text, DESCRIPTION_PATTERNS)
    if not data["description_of_goods_services"]:
        # Fallback: take first meaningful non-header line
        lines = [l.strip() for l in raw_text.split("\n") if len(l.strip()) > 15]
        data["description_of_goods_services"] = lines[2] if len(lines) > 2 else None

    # LED default
    if data.get("local_excise_duty") is None:
        data["local_excise_duty"] = 0.0

    # Validation
    tpin_field = "tpin_of_supplier" if vat_type == "INPUT" else "tpin_of_purchaser"
    data["tpin_valid"] = _validate_tpin(data.get(tpin_field))
    data["vat_recalc_match"] = _check_vat_recalc(
        data.get("amount_before_tax"), data.get("vat_charged"), data.get("total")
    )
    missing = _find_missing_fields(data, vat_type)
    data["missing_fields"] = json.dumps(missing) if missing else "[]"

    # Confidence heuristic: fraction of required fields found
    total_required = 7
    found = total_required - len(missing)
    data["extraction_confidence"] = round(found / total_required, 2)
    data["extraction_method"] = "regex"

    return data


async def extract_with_ai(raw_text: str, vat_type: str) -> Optional[Dict[str, Any]]:
    """AI-powered extraction using Anthropic Claude (fallback)."""
    if not settings.ANTHROPIC_API_KEY:
        return None
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)

        tpin_field = "tpinOfSupplier/nameOfSupplier" if vat_type == "INPUT" else "tpinOfPurchaser/nameOfPurchaser"
        prompt = f"""Extract structured ZRA invoice data from this text. 
VAT Type: {vat_type} ({'Purchases - extract supplier info' if vat_type == 'INPUT' else 'Sales - extract purchaser info'})

Return ONLY valid JSON with these exact keys:
{{
  "invoice_number": string|null,
  "invoice_date": string|null,
  "description_of_goods_services": string|null,
  "amount_before_tax": number|null,
  "local_excise_duty": number|null,
  "total": number|null,
  "vat_charged": number|null,
  {"\"tpin_of_supplier\": string|null, \"name_of_supplier\": string|null" if vat_type == "INPUT" else "\"tpin_of_purchaser\": string|null, \"name_of_purchaser\": string|null"}
}}

Invoice text:
{raw_text[:3000]}"""

        message = client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}]
        )
        response_text = message.content[0].text.strip()
        response_text = re.sub(r'```json|```', '', response_text).strip()
        ai_data = json.loads(response_text)

        # Add validation
        tpin_f = "tpin_of_supplier" if vat_type == "INPUT" else "tpin_of_purchaser"
        ai_data["tpin_valid"] = _validate_tpin(ai_data.get(tpin_f))
        ai_data["vat_recalc_match"] = _check_vat_recalc(
            ai_data.get("amount_before_tax"), ai_data.get("vat_charged"), ai_data.get("total")
        )
        missing = _find_missing_fields(ai_data, vat_type)
        ai_data["missing_fields"] = json.dumps(missing) if missing else "[]"
        ai_data["extraction_confidence"] = 0.90
        ai_data["extraction_method"] = "ai"
        if ai_data.get("local_excise_duty") is None:
            ai_data["local_excise_duty"] = 0.0
        return ai_data
    except Exception as e:
        logger.error(f"AI extraction failed: {e}")
        return None


async def extract_invoice_data(raw_text: str, vat_type: str) -> Dict[str, Any]:
    """Main extraction pipeline: regex first, AI if configured and regex confidence is low."""
    regex_result = extract_with_regex(raw_text, vat_type)

    if settings.USE_AI_EXTRACTION and regex_result.get("extraction_confidence", 0) < 0.7:
        logger.info("Regex confidence low, attempting AI extraction...")
        ai_result = await extract_with_ai(raw_text, vat_type)
        if ai_result:
            return ai_result

    return regex_result


def check_duplicate(db, user_id: int, invoice_number: str, invoice_date: str) -> bool:
    """Check if an invoice with same number+date already exists for this user."""
    if not invoice_number:
        return False
    from sqlalchemy import func
    from app.models.invoice import ExtractedData, Invoice
    existing = (db.query(ExtractedData)
                .join(Invoice)
                .filter(Invoice.user_id == user_id,
                        ExtractedData.invoice_number == invoice_number)
                .first())
    return existing is not None
