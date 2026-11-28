"""Loads browser cookies exported as Netscape cookies.txt or JSON (Cookie-Editor / Playwright)."""

from __future__ import annotations

import json
from pathlib import Path

_SAMESITE = {"lax": "Lax", "strict": "Strict", "none": "None", "no_restriction": "None"}


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def normalize_cookie(c: dict) -> dict | None:
    name, value = c.get("name"), c.get("value")
    domain = c.get("domain") or ""
    if not name or value is None or "reddit.com" not in domain:
        return None
    out = {
        "name": name,
        "value": str(value),
        "domain": domain,
        "path": c.get("path") or "/",
        "secure": bool(c.get("secure", True)),
        "httpOnly": bool(c.get("httpOnly", False)),
    }
    exp = _num(c.get("expires", c.get("expirationDate")))
    if exp > 0:
        out["expires"] = exp
    ss = _SAMESITE.get(str(c.get("sameSite", "")).lower())
    if ss:
        out["sameSite"] = ss
    return out


def load_cookies(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    raw: list[dict] = []
    if text.lstrip().startswith(("[", "{")):
        data = json.loads(text)
        raw = data.get("cookies", []) if isinstance(data, dict) else data
    else:
        for line in text.splitlines():
            # "#HttpOnly_" prefix marks httpOnly cookies in Netscape format.
            http_only = line.startswith("#HttpOnly_")
            if http_only:
                line = line[len("#HttpOnly_"):]
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain, _, path_, secure, expires, name, value = parts[:7]
            raw.append({
                "domain": domain, "path": path_, "secure": secure.upper() == "TRUE",
                "expires": _num(expires), "name": name, "value": value.strip(),
                "httpOnly": http_only,
            })
    return [c for c in (normalize_cookie(r) for r in raw) if c]
