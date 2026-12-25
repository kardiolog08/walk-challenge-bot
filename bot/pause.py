"""Vaqtincha ishtirok etmaydiganlar (doktor so'rovi). Bu muddatgacha ularga hech narsa yozilmaydi,
hisobotda ham, jarimada ham yo'q. Ism bo'yicha (participants.name / first_name, kichik harf).

Ochiq repo (2026-12-25): ismlar kodda emas — shifrlangan `private.enc` → `bot/people.py` to'ldiradi.
"""
from __future__ import annotations

import logging
from datetime import date

log = logging.getLogger("pause")

# Ism variantlari (tuple): «a+b» — ikkala so'z ham bo'lishi kerak. Sana — qaytadan boshlanadigan kun.
PAUSED: dict[tuple, date] = {}
# Pauza paytida 2–3 kunda bir hol so'rash: names -> (matn, maqsad). Matnni humanize har gal o'zgacha yozadi.
CHECKIN: dict[tuple, tuple[str, str]] = {}
# Bir martalik xabar: names -> (sana, matn)
NOTICE: dict[tuple, tuple[date, str]] = {}


def _who(p) -> str:
    return f"{p['name'] or ''} {p['first_name'] or ''}".lower()


# Doktor «Избранное»dan bergan pauzalar (bot/assistant.py, meta `pause:<user_id>` = YYYY-MM-DD)
EXTRA: dict[int, date] = {}


def _match(who: str, names) -> bool:
    return any(all(w in who for w in alt.split("+")) for alt in names)


def is_paused(p, day: date) -> bool:
    if p is None:
        return False
    until = EXTRA.get(p["user_id"])
    if until and day < until:
        return True
    who = _who(p)
    return any(day < until and _match(who, names) for names, until in PAUSED.items())


async def send_notices(mon, today: date) -> str:
    out = []
    for names, (day, text) in NOTICE.items():
        if today != day:
            continue
        key = f"pause_notice:{names[0]}:{day.isoformat()}"
        if mon.store.meta_get(key):
            continue
        found = [p for p in mon.store.participants(active_only=True) if _match(_who(p), names)]
        if len(found) != 1:
            out.append(f"{names[0]}: {len(found)} ta topildi — yuborilmadi")
            continue
        user = mon.users.get(found[0]["user_id"])
        if user is None:
            continue
        if await mon.deliver(user, found[0]["name"], text, force=True):
            mon.store.meta_set(key, "1")
            out.append(f"{found[0]['name']}: ✅")
    return "pauza: " + ("; ".join(out) or "—")


async def send_checkins(mon, now) -> str:
    """Pauzadagilarga 2–3 kunda bir hol so'rash (kunduzi 10:00–20:00)."""
    import random
    from datetime import time, timedelta

    from . import humanize
    from .status import compute_status, greeting_name

    today = now.date()
    if not (time(10, 0) <= now.time() < time(20, 0)):
        return "hol so'rash: vaqti emas"
    out = []
    for names, (tpl, purpose) in CHECKIN.items():
        until = PAUSED.get(names)
        if not until or today >= until:
            continue
        found = [p for p in mon.store.participants(active_only=True) if _match(_who(p), names)]
        if len(found) != 1:
            out.append(f"{names[0]}: {len(found)} ta topildi")
            continue
        p = found[0]
        uid = p["user_id"]
        nxt = mon.store.meta_get(f"checkin_next:{uid}")
        if nxt and today.isoformat() < nxt:
            continue
        user = mon.users.get(uid)
        if user is None:
            continue
        ism = greeting_name(compute_status(mon.cfg, today, p, []))
        left = (until - today).days
        base = tpl.format(ism=ism, left=left)
        text, _ = await humanize.rewrite(mon.client, user, ism, base, purpose.format(left=left))
        if await mon.deliver(user, p["name"], text, force=True):
            mon.store.meta_set(f"checkin_next:{uid}", (today + timedelta(days=random.choice((2, 3)))).isoformat())
            out.append(f"{p['name']}: ✅")
    return "hol so'rash: " + ("; ".join(out) or "—")
