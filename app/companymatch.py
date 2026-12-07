"""Token-level company group matching (e.g. the Acme Energy group).

A job whose company matches a group is never dropped silently. It is routed to
that group's page, where the user decides. Two match strengths:

* exact    - a distinctive token (e.g. "acmeenergy") or a full group name appears
             as whole tokens in the company name.
* possible - a company token merely *looks like* a distinctive token
             ("acmeco" vs "acme"). These are listed as possible false matches.
"""
from __future__ import annotations

from typing import Optional

from rapidfuzz import fuzz

from .config import CompanyGroup
from .textutil import company_norm, norm


def _contains_sequence(tokens: list[str], seq: list[str]) -> bool:
    n = len(seq)
    return n > 0 and any(tokens[i:i + n] == seq for i in range(len(tokens) - n + 1))


def match_group(company: Optional[str], group: CompanyGroup) -> Optional[str]:
    """Return 'exact', 'possible' or None."""
    tokens = company_norm(company).split()
    if not tokens:
        return None
    distinctive = {norm(t) for t in group.tokens if norm(t)}
    if distinctive & set(tokens):
        return "exact"
    for name in group.names:
        seq = company_norm(name).split()
        if _contains_sequence(tokens, seq):
            return "exact"
    for tok in tokens:
        if len(tok) < 4:
            continue
        for d in distinctive:
            if tok != d and fuzz.ratio(tok, d) >= group.fuzzy_threshold:
                return "possible"
    return None


def find_group(company: Optional[str], profile_key: str, groups: dict[str, CompanyGroup],
               not_member: set[tuple[str, str]]) -> tuple[Optional[str], Optional[str]]:
    """-> (group_key, match_kind). `not_member` holds (group_key, company_norm) whitelists."""
    cn = company_norm(company)
    for key, group in groups.items():
        if profile_key not in group.applies_to:
            continue
        if (key, cn) in not_member:
            continue
        kind = match_group(company, group)
        if kind:
            return key, kind
    return None, None
