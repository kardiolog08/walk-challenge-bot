"""Shaxsiy ro'yxatlar (ismlar, pauzalar) — ochiq kodda emas. `private.json` (workflow `private.enc` dan
ochadi, git'ga tushmaydi) dagi "people" bo'limi bilan pause/status/fines konstantalarini to'ldiradi.

private.json → "people":
  paused:   [{"names": [...], "until": "YYYY-MM-DD", "checkin": [matn, maqsad] | null}]
  notice:   [{"names": [...], "date": "YYYY-MM-DD", "text": "..."}]
  book_no_ask: [...]                       — kitob so'ralmaydi
  book_no_ask_until: [{"names": [...], "until": "YYYY-MM-DD"}]
  coach_only: [...]                        — muntazam yurmaguncha jarima yozilmaydi
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

PRIVATE = Path(__file__).resolve().parents[1] / "private.json"


def load(path: Path = PRIVATE) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def apply(cfg: dict | None = None) -> str:
    from . import fines, pause, status
    ppl = (cfg if cfg is not None else load()).get("people") or {}
    for e in ppl.get("paused", []):
        names = tuple(e["names"])
        pause.PAUSED[names] = date.fromisoformat(e["until"])
        if e.get("checkin"):
            pause.CHECKIN[names] = tuple(e["checkin"])
    for e in ppl.get("notice", []):
        pause.NOTICE[tuple(e["names"])] = (date.fromisoformat(e["date"]), e["text"])
    status.BOOK_NO_ASK = tuple(ppl.get("book_no_ask", ()))
    status.BOOK_NO_ASK_UNTIL = {tuple(e["names"]): e["until"] for e in ppl.get("book_no_ask_until", [])}
    fines.COACH_ONLY = tuple(ppl.get("coach_only", ()))
    return f"ro'yxatlar: {len(pause.PAUSED)} pauza, {len(status.BOOK_NO_ASK)} kitobsiz, {len(fines.COACH_ONLY)} murabbiy"
