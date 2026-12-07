#!/usr/bin/env python3
"""Turn a real alert .eml into a shareable test fixture.

* drops delivery/authentication headers
* replaces the recipient's address and name (read from the To header) with
  "Test User <user@example.com>"
* strips tracking tokens from every link (keeps host, shortened path and the
  job-id parameters the parsers need)

Usage:
  python scripts/sanitize_eml.py IN.eml OUT.eml [--replace "OLD=NEW" ...]
"""
import argparse
import email
import hashlib
import re
from email import policy
from email.message import EmailMessage
from email.utils import getaddresses
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

KEEP_PARAMS = {"jk", "jobid", "job_id", "currentjobid"}
KEEP_HEADERS = ["From", "Subject", "Date", "X-LinkedIn-Template", "X-LinkedIn-Class"]
URL = re.compile(r"https?://[^\s\"'<>\])]+")


def _short(segment: str) -> str:
    return segment if len(segment) <= 40 else "t" + hashlib.sha1(segment.encode()).hexdigest()[:14]


def clean_url(url: str) -> str:
    trail = ""
    while url and url[-1] in ".,;":
        url, trail = url[:-1], url[-1] + trail
    parts = urlsplit(url.replace("&amp;", "&"))
    path = "/".join(_short(seg) for seg in parts.path.split("/"))
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k.lower() in KEEP_PARAMS])
    return urlunsplit((parts.scheme, parts.netloc, path, query, "")) + trail


def recipient_replacements(msg) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    headers = msg.get_all("To", []) + msg.get_all("Delivered-To", [])
    for name, addr in getaddresses([str(h) for h in headers]):
        if addr and "@" in addr:
            pairs.append((addr, "user@example.com"))
            pairs.append((addr.split("@")[0], "user"))
        if name:
            pairs.append((name, "Test User"))
            words = name.split()
            for i, word in enumerate(words):
                if len(word) > 2:
                    pairs.append((word, "Test" if i == 0 else "User"))
    return pairs


def scrub(text: str, replacements: list[tuple[str, str]]) -> str:
    text = URL.sub(lambda m: clean_url(m.group(0)), text)
    for old, new in replacements:
        text = re.sub(re.escape(old), new, text, flags=re.I)
    return text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--replace", action="append", default=[], help="extra OLD=NEW (repeatable)")
    args = ap.parse_args()
    with open(args.src, "rb") as fh:
        msg = email.message_from_binary_file(fh, policy=policy.default)
    replacements = recipient_replacements(msg) + [tuple(r.split("=", 1)) for r in args.replace]
    out = EmailMessage()
    for h in KEEP_HEADERS:
        if msg.get(h):
            out[h] = scrub(str(msg[h]), replacements)
    out["To"] = "Test User <user@example.com>"
    out["Message-ID"] = "<" + hashlib.sha1(str(msg.get("Message-ID", args.src)).encode()).hexdigest()[:24] + "@fixture.local>"
    text = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    out.set_content(scrub(text.get_content(), replacements) if text else "")
    if html:
        out.add_alternative(scrub(html.get_content(), replacements), subtype="html")
    with open(args.dst, "wb") as fh:
        fh.write(out.as_bytes())
    print(f"wrote {args.dst}")


if __name__ == "__main__":
    main()
