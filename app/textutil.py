"""Text helpers: normalisation, salary parsing, city/market matching, work mode."""
from __future__ import annotations

import html
import re
import unicodedata
from typing import Optional

from bs4 import BeautifulSoup

COMPANY_NOISE = {
    "pt", "tbk", "cv", "ltd", "pte", "inc", "llc", "co", "corp", "corporation", "limited",
    "sdn", "bhd", "pty", "plc", "gmbh", "persero", "company", "the",
}


def norm(text: Optional[str]) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return text.strip()


def company_norm(text: Optional[str]) -> str:
    tokens = [t for t in norm(text).split() if t not in COMPANY_NOISE]
    return " ".join(tokens)


def title_norm(text: Optional[str]) -> str:
    text = re.sub(r"\((?:id|ref|req)[^)]*\)", " ", text or "", flags=re.I)
    return norm(text)


def html_to_text(value: Optional[str]) -> str:
    if not value:
        return ""
    if "<" not in value:
        return html.unescape(value).strip()
    soup = BeautifulSoup(value, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    text = soup.get_text("\n")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def contains_phrase(haystack_norm: str, phrase: str) -> bool:
    """Whole-word phrase match on normalised text."""
    p = norm(phrase)
    if not p:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", haystack_norm) is not None


# --- salary ---------------------------------------------------------------
_CURRENCIES = [
    (r"(?:\bidr\b|\brp\b\.?)", "IDR"),
    (r"(?:a\$|\baud\b|\bau\$)", "AUD"),
    (r"(?:s\$|\bsgd\b)", "SGD"),
    (r"(?:\bmyr\b|\brm\b)", "MYR"),
    (r"(?:us\$|\busd\b)", "USD"),
    (r"(?:€|\beur\b)", "EUR"),
    (r"(?:£|\bgbp\b)", "GBP"),
    (r"\$", "USD"),
]
_PERIODS = [
    (r"(?:per|a|an|/)\s*(?:hour|hr|jam)\b|\bhourly\b", "hour"),
    (r"(?:per|a|/)\s*(?:day|hari)\b|\bdaily\b", "day"),
    (r"(?:per|a|/)\s*(?:week|minggu)\b|\bweekly\b", "week"),
    (r"(?:per|a|/)\s*(?:month|bulan|mo)\b|\bmonthly\b|\bp\.?m\.?\b", "month"),
    (r"(?:per|a|/)\s*(?:year|annum|tahun|yr)\b|\bannual(?:ly)?\b|\byearly\b|\bp\.?a\.?\b", "year"),
]
_NUM = r"(\d[\d.,]*)(?:\s*(k|m|jt|juta|rb|ribu)\b)?"


def _to_number(raw: str, suffix: Optional[str], currency: str) -> Optional[float]:
    raw = raw.strip(".,")
    if not raw:
        return None
    if currency == "IDR":
        # Indonesian style: dots are thousand separators, comma is decimal.
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", raw):
            raw = raw.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", raw):
            raw = raw.replace(",", "")
        else:
            raw = raw.replace(",", ".")
    else:
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
            raw = raw.replace(",", "")
        elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
            raw = raw.replace(".", "")
        else:
            raw = raw.replace(",", "")
    try:
        value = float(raw)
    except ValueError:
        return None
    mult = {"k": 1e3, "rb": 1e3, "ribu": 1e3, "m": 1e6, "jt": 1e6, "juta": 1e6}.get((suffix or "").lower(), 1)
    return value * mult


def parse_salary(text: Optional[str]) -> Optional[dict]:
    """Extract {min, max, currency, period} from a short salary string.

    Returns None when no currency marker is present (we never guess a salary
    out of a bare number).
    """
    if not text:
        return None
    t = text.replace("\xa0", " ").lower()
    currency = None
    for pattern, code in _CURRENCIES:
        if re.search(pattern, t):
            currency = code
            break
    if not currency:
        return None
    period = None
    for pattern, name in _PERIODS:
        if re.search(pattern, t):
            period = name
            break
    stripped = t
    for pattern, _ in _CURRENCIES:
        stripped = re.sub(pattern, " ", stripped)
    numbers = []
    for m in re.finditer(_NUM, stripped):
        value = _to_number(m.group(1), m.group(2), currency)
        if value is not None and value > 0:
            numbers.append(value)
    if not numbers:
        return None
    lo, hi = numbers[0], (numbers[1] if len(numbers) > 1 else numbers[0])
    if hi < lo:
        lo, hi = hi, lo
    if period is None:
        if currency == "IDR":
            period = "month"
        else:
            period = "year" if hi >= 20000 else "month"
    return {"min": lo, "max": hi, "currency": currency, "period": period}


def monthly(amount: Optional[float], period: Optional[str]) -> Optional[float]:
    if amount is None:
        return None
    factor = {"year": 1 / 12, "month": 1, "week": 4.33, "day": 22, "hour": 160}.get(period or "month", 1)
    return amount * factor


# --- location / work mode -------------------------------------------------
def detect_work_mode(*texts: Optional[str]) -> Optional[str]:
    blob = norm(" ".join(t for t in texts if t))
    if not blob:
        return None
    if re.search(r"\bhybrid\b|\bhibrida\b", blob):
        return "hybrid"
    if re.search(r"\b(remote|work from home|wfh|work from anywhere|wfa|telecommute|kerja jarak jauh)\b", blob):
        return "remote"
    if re.search(r"\b(on site|onsite|wfo|work from office|in office)\b", blob):
        return "onsite"
    return None


def match_market(location: Optional[str], markets: dict) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (market_key, city_name, country) for a free-text location.

    City aliases win over country names. Markets are checked whether enabled
    or not; the caller decides what to do with a disabled market.
    """
    loc = norm(location)
    if not loc:
        return None, None, None
    for key, market in markets.items():
        for city in market.cities:
            for name in [city.name] + list(city.aliases):
                if contains_phrase(loc, name):
                    return key, city.name, market.country
    for key, market in markets.items():
        for name in [market.country] + list(market.country_aliases):
            if contains_phrase(loc, name):
                return key, None, market.country
    return None, None, None


def remote_eligibility(region: Optional[str], text: Optional[str], allowed: list[str], block_patterns: list[str]) -> tuple[str, str]:
    """Can this remote job be done from Indonesia? -> (yes|no|unknown, reason)."""
    blob = (text or "").lower()
    for pattern in block_patterns:
        try:
            m = re.search(pattern, blob, flags=re.I)
        except re.error:
            continue
        if m:
            return "no", f"restricted: '{m.group(0)[:60]}'"
    reg = norm(region)
    if reg:
        for name in allowed:
            if contains_phrase(reg, name):
                return "yes", f"region '{region}' allowed"
        return "no", f"region '{region}' not in allowed list"
    return "unknown", "no region stated"
