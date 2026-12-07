"""Remove personal data from text before it is sent to the AI model."""
from __future__ import annotations

import re

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
URL = re.compile(r"(?:https?://|www\.)\S+|\b(?:linkedin|github)\.com/\S+", re.I)
PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
PERSONAL_LINE = re.compile(
    r"^\s*(address|alamat|domicile|domisili|phone|mobile|telp|telepon|hp|whatsapp|wa|e-?mail|linkedin|github|"
    r"website|nik|ktp|passport|paspor|date of birth|dob|tanggal lahir|tempat.{0,12}lahir|marital|status pernikahan|"
    r"nationality|kewarganegaraan|religion|agama)\s*[:\-]", re.I)
REMOVED = "[removed]"


def _phone_sub(m: re.Match) -> str:
    raw = m.group(0)
    digits = sum(ch.isdigit() for ch in raw)
    if digits >= 10 or (raw.startswith("+") and digits >= 9):
        return REMOVED
    return raw


def strip_pii(text: str, names: list[str] | None = None, extra_terms: list[str] | None = None) -> str:
    """Strip emails, phone numbers, links, personal-detail lines, names and extra terms."""
    if not text:
        return ""
    kept = [line for line in text.splitlines() if not PERSONAL_LINE.match(line)]
    out = "\n".join(kept)
    out = EMAIL.sub(REMOVED, out)
    out = URL.sub(REMOVED, out)
    out = PHONE.sub(_phone_sub, out)
    for term in sorted((names or []) + (extra_terms or []), key=len, reverse=True):
        term = term.strip()
        if len(term) >= 3:
            out = re.sub(rf"(?<!\w){re.escape(term)}(?!\w)", REMOVED, out, flags=re.I)
    return re.sub(r"(\[removed\][ ,;|/-]*){2,}", REMOVED + " ", out).strip()
