"""Read a supplier bill photo with Gemini and turn it into lines to check."""
from __future__ import annotations

import json
import logging
import math
import re
import time

from flask import current_app

from app.services.stock_service import GST_HIGH, GST_LOW, GST_THRESHOLD_PAISE, suggest_price

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-4-hydrogen"
# Used when Google refuses DEFAULT_MODEL (unknown model, no access) or it is
# too slow or busy, so a model problem never stops the shop reading bills.
FALLBACK_MODEL = "gemini-2.5-flash"
# Seconds each try may take. The chosen model gets less, so a slow answer
# still leaves time for the quicker one; on 4 Dec 2026 hydrogen timed out
# twice at 60 s and the bills weren't read at all.
FIRST_TIMEOUT = 45
LAST_TIMEOUT = 60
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
        number = float(str(value).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def normalise(raw: dict) -> dict:
    """Clean the model's answer into what the Add stock screen shows."""
    lines = []
    items = raw.get("lines")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        quantity = int(_number(item.get("quantity"), 0))
        cost_inr = round(_number(item.get("rate_inr")), 2)
        if quantity <= 0 or cost_inr <= 0:
            continue
        cost_paise = round(cost_inr * 100)
        rate = int(_number(item.get("gst_rate"), -1))
        if rate not in VALID_GST:
            # A supplier's rate is before GST: 5% up to Rs 2,500, 18% above.
            rate = GST_LOW if cost_paise <= GST_THRESHOLD_PAISE else GST_HIGH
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
    """True when another model may do better: Google turned this one down
    (unknown name, no access), or it was too slow, busy or out of quota."""
    code = getattr(exc, "code", None) or getattr(getattr(exc, "cause", None), "code", None)  # RetryError wraps it
    try:
        return int(code) in (400, 403, 404, 429, 500, 503, 504)
    except (TypeError, ValueError):
        return False


def read_bill(jpeg: bytes) -> dict:
    api_key = current_app.config.get("GEMINI_API_KEY")
    if not api_key:
        raise BillReadError("Reading bills needs GEMINI_API_KEY. Type the items in instead.")
    import google.generativeai as genai

    genai.configure(api_key=api_key)
    first = current_app.config.get("GEMINI_BILL_MODEL") or DEFAULT_MODEL
    models = [first] + ([FALLBACK_MODEL] if first != FALLBACK_MODEL else [])
    raw = None
    # pragma: the loop never runs out: the last model always breaks or raises
    for name in models:  # pragma: no branch
        last = name == models[-1]
        started = time.monotonic()
        try:
            response = genai.GenerativeModel(name).generate_content(
                [PROMPT, {"mime_type": "image/jpeg", "data": jpeg}],
                generation_config={"response_mime_type": "application/json", "temperature": 0},
                # retry None: the client would otherwise retry a busy (503) model for 10 minutes
                request_options={"timeout": LAST_TIMEOUT if last else FIRST_TIMEOUT, "retry": None},
            )
            raw = json.loads(response.text)
            logger.info("Bill read by %s in %.1f s", name, time.monotonic() - started)
            break
        except Exception as exc:  # network, quota, timeout, safety block or bad JSON
            if not last and _model_refused(exc):
                logger.warning("Bill model %s failed after %.1f s (%s); trying %s",
                               name, time.monotonic() - started, exc, models[-1])
                continue
            logger.exception("Bill reading failed with %s", name)
            raise BillReadError("The bill couldn't be read. Try a sharper photo, or type the items in.") from exc
    if not isinstance(raw, dict):
        raise BillReadError("The bill couldn't be read. Try a sharper photo, or type the items in.")
    try:
        return normalise(raw)
    except Exception as exc:  # a malformed answer that still parsed as JSON
        logger.exception("Bill answer could not be cleaned up")
        raise BillReadError("The bill couldn't be read. Try a sharper photo, or type the items in.") from exc
