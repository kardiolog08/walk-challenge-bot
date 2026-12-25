"""Shaxsiy yordamchi: doktor «Избранное»ga «Бот, …» deb yozgan buyruqlarni har tekshiruvda o'qib bajaradi.

Doktor 2026-12-15: «shaxsiy yordamchi nima bo'ldi?» — «Избранное»dan buyruq berish.
Faqat «Бот» / «Bot» / «Ёрдамчи» / «Yordamchi» bilan boshlangan xabarlar buyruq hisoblanadi (bot o'zi yozgan
hisobot va ogohlantirishlar buyruq bo'lib qolmasligi uchun). Javob o'sha xabarga «🤖» bilan qaytadi.

Amallar: send (ishtirokchiga yozish), pause (shu sanagacha yozmaslik), unpause, no_book (kitob so'ramaslik),
status (bugun kim topshirdi/topshirmadi), answer (oddiy javob), unclear (aniqlashtirish so'raladi).
Ism aniq bitta odamga to'g'ri kelmasa — hech narsa yuborilmaydi, doktordan aniqlashtirish so'raladi.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date

from . import pause, status
from .humanize import _call
from .voice import api_key

log = logging.getLogger("assistant")

TRIGGER = re.compile(r"^\s*(бот|bot|ёрдамчи|yordamchi|ердамчи)\b[\s,:.!-]*", re.IGNORECASE)
LAST_KEY = "assistant:last_id"

PROMPT = """Сен кардиолог Машҳура Сирожиддиновнанинг юриш челленжидаги ёрдамчисисан. У сенга Telegram «Избранное»дан
буйруқ ёзди. Бугун: {today}.

Иштирокчилар (id | исм | бугун ҳолати):
{people}

Буйруқ: «{command}»

Фақат JSON қайтар:
{{"action": "send" | "pause" | "unpause" | "no_book" | "status" | "answer" | "unclear",
  "user_id": рақам ёки null,
  "text": "send учун: иштирокчига кетадиган тайёр хабар (докторнинг ўзи ёзгандек, ўзбек кириллицасида, илиқ) ёки бўш",
  "until": "pause учун YYYY-MM-DD (охирги кун эмас, қайтадан бошланадиган кун) ёки бўш",
  "reply": "докторга қисқа жавоб, ўзбекча (лотин), нима қилинганини ёки саволга жавобни айт"}}

Қоидалар:
- user_id фақат рўйхатдан; исм бир нечта одамга тўғри келса ёки топилмаса — action "unclear" ва reply да аниқлаштириш сўра;
- send: доктор матнни айтган бўлса — айнан шуни ёз (фақат имлосини тузат); мазмунини айтган бўлса — ўзинг илиқ қилиб ёз;
- тиббий маслаҳат, ташхис, дори ёзма; доктор айтмаса жарима ҳақида ёзма;
- status: «бугун ким юборди/юбормади» каби саволга reply да рўйхат бер;
- бир буйруқда бир неча одам бўлса — "unclear" қилиб, ҳар бирини алоҳида ёзишни сўра.
"""


def load_overrides(store) -> None:
    """Meta'dagi pauza va «kitob so'rama» ro'yxatini xotiraga yuklaydi (har tekshiruv boshida)."""
    pause.EXTRA.clear()
    status.BOOK_NO_ASK_IDS.clear()
    for row in store.db.execute("SELECT key, value FROM meta WHERE key LIKE 'pause:%' OR key LIKE 'no_book:%'"):
        kind, _, uid = row["key"].partition(":")
        if not uid.isdigit():
            continue
        if kind == "pause":
            try:
                pause.EXTRA[int(uid)] = date.fromisoformat(row["value"])
            except ValueError:
                pass
        elif kind == "no_book":
            status.BOOK_NO_ASK_IDS.add(int(uid))


def _people(mon, today: date) -> tuple[str, dict]:
    sts = {s.user_id: s for s in mon.statuses(today)}
    lines, by_id = [], {}
    for p in mon.store.participants(active_only=True):
        uid = p["user_id"]
        st = sts.get(uid)
        if st is None:
            state = "пауза"
        elif st.complete:
            state = "ҳаммаси келди"
        else:
            state = "етишмайди: " + ", ".join(st.missing)
        lines.append(f"{uid} | {p['name']} ({status.greeting_name(st) if st else p['first_name'] or ''}) | {state}")
        by_id[uid] = p
    return "\n".join(lines), by_id


async def _do(mon, cmd: str, today: date) -> str:
    key = api_key()
    if not key:
        return "Gemini kaliti yo'q — buyruqni tushunib bo'lmadi."
    people, by_id = _people(mon, today)
    res = await asyncio.to_thread(_call, key, PROMPT.format(today=today.isoformat(), people=people, command=cmd))
    action = str(res.get("action") or "unclear")
    reply = str(res.get("reply") or "").strip()
    uid = res.get("user_id")
    uid = int(uid) if isinstance(uid, (int, str)) and str(uid).isdigit() else None
    p = by_id.get(uid) if uid else None
    if action in ("send", "pause", "unpause", "no_book") and p is None:
        return reply or "Kimni nazarda tutganingizni aniqlay olmadim — ismini to'liqroq yozing."
    store = mon.store
    if action == "send":
        text = str(res.get("text") or "").strip()
        user = mon.users.get(uid)
        if not text or user is None:
            return "Xabar yuborilmadi: matn yoki ishtirokchi topilmadi."
        ok = await mon.deliver(user, p["name"], text, force=True)
        return (f"✅ {p['name']} ga yuborildi:\n«{text}»" if ok else f"❌ {p['name']} ga yuborib bo'lmadi.")
    if action == "pause":
        try:
            until = date.fromisoformat(str(res.get("until") or ""))
        except ValueError:
            return "Qaysi sanagacha ekanini tushunmadim — masalan: «Бот, Дилноза опага 20-декабргача ёзма»."
        store.meta_set(f"pause:{uid}", until.isoformat())
        load_overrides(store)
        return f"✅ {p['name']}: {until:%d.%m.%Y} gacha hech narsa yozilmaydi, hisobot va jarimada ham yo'q."
    if action == "unpause":
        store.meta_del(f"pause:{uid}")
        load_overrides(store)
        return f"✅ {p['name']}: pauza olib tashlandi, bugundan oddiy ishtirokchi."
    if action == "no_book":
        store.meta_set(f"no_book:{uid}", "1")
        load_overrides(store)
        return f"✅ {p['name']}dan kitob so'ralmaydi."
    return reply or "Tushunmadim — boshqacha yozib ko'ring."


async def handle_commands(mon, today: date) -> str:
    client, store = mon.client, mon.store
    last = int(store.meta_get(LAST_KEY) or 0)
    msgs = await client.get_messages("me", limit=40)
    if not last:  # birinchi ishga tushish: eski xabarlar buyruq hisoblanmaydi
        store.meta_set(LAST_KEY, str(max((m.id for m in msgs), default=0)))
        return "yordamchi: tayyor"
    done = 0
    for m in sorted((m for m in msgs if m.id > last), key=lambda m: m.id):
        store.meta_set(LAST_KEY, str(m.id))
        text = (m.message or "").strip()
        match = TRIGGER.match(text)
        if not match or m.fwd_from is not None:
            continue
        cmd = text[match.end():].strip()
        if not cmd:
            continue
        try:
            answer = await _do(mon, cmd, today)
        except Exception as exc:  # noqa: BLE001
            log.exception("Buyruqni bajarib bo'lmadi")
            answer = f"Xatolik: {exc}. Keyinroq yana yozib ko'ring."
        await client.send_message("me", f"🤖 {answer}", reply_to=m.id)
        done += 1
        await asyncio.sleep(3)
    return f"yordamchi: {done} ta buyruq"
