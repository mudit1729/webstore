"""Read a supplier bill photo with Gemini and turn it into lines to check."""
from __future__ import annotations

import json
import logging
import re

from flask import current_app

from app.services.stock_service import gst_rate_for, suggest_price

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-4-hydrogen"
# Used only when Google refuses DEFAULT_MODEL (unknown model, no access), so
# a model problem never stops the shop from reading bills.
FALLBACK_MODEL = "gemini-2.5-flash"
VALID_GST = {0, 5, 12, 18, 28}

PROMPT = """This is a photo of an Indian GST purchase bill (tax invoice) from a clothing
supplier to a boutique. Read it and reply with JSON only, in this shape:

{
  "supplier": "trading name of the seller, as printed at the top",
  "supplier_gstin": "seller's 15-character GSTIN, or empty",
  "bill_no": "invoice number",
  "bill_date": "YYYY-MM-DD",
  "total_inr": grand total payable in rupees (number),
  "lines": [
    {
      "description": "item text exactly as printed",
      "tag_name": "a short name for a shop tag in sentence case, e.g. Salwar suit, Kurti with pant, Three piece set",
      "hsn": "HSN code digits, or empty",
      "quantity": number of pieces (integer),
      "rate_inr": price of ONE piece BEFORE GST in rupees (number),
      "gst_rate": GST percent for this line (number)
    }
  ]
}

Rules: one entry per printed item line; skip freight, discount and round-off
lines; if a line shows only an amount, divide the taxable amount by the
quantity to get rate_inr; never invent lines you cannot read."""


class BillReadError(RuntimeError):
    pass


def _number(value, default=0.0) -> float:
    try:
        return float(str(value).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return default


def normalise(raw: dict) -> dict:
    """Clean the model's answer into what the Add stock screen shows."""
    lines = []
    for item in raw.get("lines") or []:
        quantity = int(_number(item.get("quantity"), 0))
        cost_inr = round(_number(item.get("rate_inr")), 2)
        if quantity <= 0 or cost_inr <= 0:
            continue
        cost_paise = round(cost_inr * 100)
        rate = int(_number(item.get("gst_rate"), -1))
        if rate not in VALID_GST:
            rate = gst_rate_for(cost_paise)
        tag_name = re.sub(r"\s+", " ", str(item.get("tag_name") or item.get("description") or "")).strip()
        lines.append({
            "description": re.sub(r"\s+", " ", str(item.get("description") or "")).strip()[:255],
            "title": tag_name[:1].upper() + tag_name[1:].lower() if tag_name else "",
            "hsn": re.sub(r"\D", "", str(item.get("hsn") or ""))[:10],
            "quantity": min(quantity, 200),
            "cost_inr": cost_inr,
            "gst_rate": rate,
            "price_inr": suggest_price(cost_paise) // 100,
        })
    date = str(raw.get("bill_date") or "")
    return {
        "supplier": re.sub(r"\s+", " ", str(raw.get("supplier") or "")).strip()[:120],
        "supplier_gstin": re.sub(r"[^0-9A-Za-z]", "", str(raw.get("supplier_gstin") or "")).upper()[:15],
        "bill_no": str(raw.get("bill_no") or "").strip()[:40],
        "bill_date": date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else "",
        "total_inr": round(_number(raw.get("total_inr")), 2),
        "lines": lines,
    }


def _model_refused(exc: Exception) -> bool:
    """True when Google turned down the model itself (unknown name, no access)."""
    code = getattr(exc, "code", None)
    try:
        return int(code) in (400, 403, 404)
    except (TypeError, ValueError):
        return False


def read_bill(jpeg: bytes) -> dict:
    api_key = current_app.config.get("GEMINI_API_KEY")
    if not api_key:
        raise BillReadError("Reading bills needs GEMINI_API_KEY. Type the lines in instead.")
    import google.generativeai as genai

    genai.configure(api_key=api_key)
    first = current_app.config.get("GEMINI_BILL_MODEL") or DEFAULT_MODEL
    models = [first] + ([FALLBACK_MODEL] if first != FALLBACK_MODEL else [])
    raw = None
    for name in models:
        try:
            response = genai.GenerativeModel(name).generate_content(
                [PROMPT, {"mime_type": "image/jpeg", "data": jpeg}],
                generation_config={"response_mime_type": "application/json", "temperature": 0},
                request_options={"timeout": 60},
            )
            raw = json.loads(response.text)
            break
        except Exception as exc:  # network, quota, safety block or bad JSON
            if name != models[-1] and _model_refused(exc):
                logger.warning("Bill model %s refused (%s); trying %s", name, exc, models[-1])
                continue
            logger.exception("Bill reading failed with %s", name)
            raise BillReadError("The bill couldn't be read. Try a sharper photo, or type the lines in.") from exc
    if not isinstance(raw, dict):
        raise BillReadError("The bill couldn't be read. Try a sharper photo, or type the lines in.")
    return normalise(raw)
