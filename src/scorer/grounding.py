"""The grounding check: every number in an answer must appear in a tool
result (or in the user's own question). Deterministic, no model involved.

A number counts as found when it equals a tool value exactly, or equals it
after rounding to 0, 1 or 2 decimals (the answer may round 126.18 to 126.2).
Numbers the model computed in its head (a strike rate from runs and balls)
are not found, on purpose: rates must come from SQL.
"""
from __future__ import annotations

import re

NUM = re.compile(r"(?<![\w.\[])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w\]])")
LIST_MARK = re.compile(r"^\s*\d+[.)]\s", re.M)
REF = re.compile(r"\[r\d+(?:\s*,\s*r\d+)*\]")


def numbers_in_text(text: str) -> list[float]:
    text = REF.sub(" ", LIST_MARK.sub(" ", text))
    text = re.sub(r"\b(19|20)\d{2}/\d{2}\b", " ", text)       # season labels like 2020/21
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)         # dates
    months = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*"
    text = re.sub(rf"\b\d{{1,2}}(st|nd|rd|th)?\s+{months}\b|\b{months}\s+\d{{1,2}}(st|nd|rd|th)?\b", " ", text)  # 9 May, May 9
    text = re.sub(r"\b(T20I?s?|IT20|ODIs?)\b", " ", text)
    out = []
    for m in NUM.finditer(text):
        out.append(float(m.group(1).replace(",", "") + (m.group(2) or "")))
    return out


def numbers_in_data(obj) -> set[float]:
    found: set[float] = set()

    def walk(o):
        if isinstance(o, bool) or o is None:
            return
        if isinstance(o, (int, float)):
            found.add(float(o))
        elif isinstance(o, str):
            for n in numbers_in_text(o):
                found.add(n)
            if re.fullmatch(r"-?\d+(\.\d+)?", o.strip()):
                found.add(float(o))
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    walk(obj)
    return found


def _match(n: float, pool: set[float]) -> bool:
    if n in pool:
        return True
    for v in pool:
        for d in (0, 1, 2):
            if round(v, d) == n:
                return True
        if v != 0 and abs(v) >= 1 and abs(n - v) < 1e-9:
            return True
    return False


def check(answer: str, tool_results: list, question: str = "") -> list[float]:
    """Numbers in the answer that no tool result or the question contains."""
    pool = numbers_in_data(tool_results) | set(numbers_in_text(question))
    years = {float(y) for y in range(1877, 2101)}
    return [n for n in numbers_in_text(answer) if not _match(n, pool) and not (n in years and n.is_integer())]
