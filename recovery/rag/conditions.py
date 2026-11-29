"""Evaluates a policy clause's `applies_when` against the facts of this disruption.

Deterministic on purpose: the retriever decides WHICH clauses the agent reads, Python decides
whether each one applies. Returns True / False, or None when a needed fact is not known yet
(e.g. `overnight` before the passenger has chosen an itinerary).

Grammar:  group ("|" group)*      group := clause ("," clause)*
          clause := always | [!]flag | key=value | key!=value | key>=N | key>N | key<=N | key<N
"""
from __future__ import annotations

import re
from typing import Optional

_CMP = re.compile(r"^([a-z_]+)\s*(>=|<=|!=|=|>|<)\s*([A-Za-z0-9_.-]+)$")


def _clause(clause: str, facts: dict) -> Optional[bool]:
    clause = clause.strip()
    if not clause or clause == "always":
        return True
    if m := _CMP.match(clause):
        key, op, raw = m[1], m[2], m[3]
        value = facts.get(key)
        if value is None:
            return None
        if op in ("=", "!="):
            eq = str(value).lower() == raw.lower()
            return eq if op == "=" else not eq
        try:
            num, ref = float(value), float(raw)
        except (TypeError, ValueError):
            return None
        return {">=": num >= ref, ">": num > ref, "<=": num <= ref, "<": num < ref}[op]
    negate = clause.startswith("!")
    key = clause.lstrip("!").strip()
    if not re.fullmatch(r"[a-z_]+", key):
        raise ValueError(f"bad condition clause: {clause!r}")
    value = facts.get(key)
    if value is None:
        return None
    return (not bool(value)) if negate else bool(value)


def _all(results: list[Optional[bool]]) -> Optional[bool]:
    if any(r is False for r in results):
        return False
    return None if any(r is None for r in results) else True


def _any(results: list[Optional[bool]]) -> Optional[bool]:
    if any(r is True for r in results):
        return True
    return None if any(r is None for r in results) else False


def evaluate(condition: str, facts: dict) -> Optional[bool]:
    groups = [g for g in (condition or "always").split("|")]
    return _any([_all([_clause(c, facts) for c in g.split(",")]) for g in groups])
