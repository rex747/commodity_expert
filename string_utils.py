# string_utils.py
# Port of string_utils.h + LoginWindow::normalizePhone from login_window.h

from __future__ import annotations

import re


def normalize_phone(raw: str) -> str:
    """
    Exact behaviour of LoginWindow::normalizePhone (login_window.h):
      - keep optional leading '+'
      - keep only digits after that
      - if no '+' was present, prepend '+'
      - require length >= 11, otherwise return empty string
    Server does exact SQL match: WHERE phone = $1 (no server-side normalization).
    """
    if not raw:
        return ""
    result = []
    has_plus = False
    for ch in raw:
        if ch == "+":
            if not has_plus and not result:
                has_plus = True
                result.append("+")
        elif ch.isdigit():
            result.append(ch)
    s = "".join(result)
    if not has_plus and s:
        s = "+" + s
    if len(s) < 11:
        return ""
    return s


def extract_digits(text: str) -> str:
    return re.sub(r"\D", "", text or "")


def trim(s: str) -> str:
    return (s or "").strip()
