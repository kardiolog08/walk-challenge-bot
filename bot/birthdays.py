"""Tug'ilgan kun tabrigi (doktor 2026-12-26: «har doim jo'natib tur»).

Telegram kontaktlaridan bugun tug'ilgan kuni bo'lganlarni topadi (contacts.getBirthdays — kontakt profilida
sanasi ko'rsatilgan bo'lsa), ayol/erkakka mos tabriknoma rasm bilan doktor nomidan yuboradi.
Har odamga yiliga bir marta (meta `bday:<uid>:<yil>`). Doktorga «Избранное»ga kimlar tabriklangani.
Loglar ochiq — faqat sonlar chiqariladi.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from telethon.tl import functions

from . import tg

log = logging.getLogger(__name__)
ASSETS = Path(__file__).resolve().parent.parent / "assets" / "bday"
MAX_PER_PASS = 20

TEXT = {
    "f": ("{hi}туғилган кунингиз билан чин қалбимдан табриклайман! 🌷\n\n"
          "Сизга мустаҳкам соғлиқ, юрагингизга хотиржамлик, хонадонингизга файз ва барака тилайман. "
          "Ҳар доим гўзал ва бардам бўлинг!\n\n"
          "Ҳурмат билан, кардиолог Машхура Сирожиддиновна"),
    "m": ("{hi}туғилган кунингиз муборак! 🎉\n\n"
          "Сизга мустаҳкам соғлиқ, бақувват юрак, ишларингизда омад ва оилангиз бағрида узоқ, "
          "бахтли умр тилайман!\n\n"
          "Ҳурмат билан, кардиолог Машхура Сирожиддиновна"),
    "n": ("{hi}туғилган кунингиз муборак!\n\n"
          "Сизга мустаҳкам соғлиқ, хотиржамлик, оилангизга тинчлик ва бахт тилайман!\n\n"
          "Ҳурмат билан, кардиолог Машхура Сирожиддиновна"),
}
CARD = {"f": "ayol.jpg", "m": "erkak.jpg", "n": "erkak.jpg"}

_STOP = {"бемор", "bemor", "пациент", "patient", "клиент", "klient", "кардио", "новамед", "novamed",
         "админ", "admin", "администратор", "administrator", "challenge", "челлендж", "group", "доктор", "doktor"}
_F_SUR = re.compile(r"(ova|eva|yeva|skaya|ова|ева|ёва|ская)$", re.I)
_M_SUR = re.compile(r"(ov|ev|yev|skiy|ов|ев|ёв|ский)$", re.I)
_F_NAME = re.compile(r"(a|ya|oy|niso|gul|xon|khon|а|я|ой|нисо|гул|хон)$", re.I)
_M_NAME = re.compile(r"(bek|jon|ali|бек|жон|али)$", re.I)
_M_A = {"musa", "муса", "iso", "исо", "yahyo", "яхё", "mustafa", "мустафа", "hamza", "ҳамза", "хамза", "ilya",
        "илья", "nikita", "никита", "akbarxon", "mirzo", "мирзо", "muxtor", "mullo", "ota", "ота", "aka", "ака",
        "luqmon", "usmon", "усмон", "sulton", "султон", "shoxrux", "farhod"}
_F_WORD = {"opa", "опа", "xola", "хола", "ая", "aya", "momo", "апа", "ona", "она"}
_M_WORD = {"aka", "ака", "ota", "ота", "domla", "домла", "bobo", "бобо"}


def _words(u) -> list[str]:
    raw = f"{u.first_name or ''} {u.last_name or ''}"
    return [w for w in re.split(r"[\s,.()/_\-]+", raw) if w and w.isalpha() and w.lower() not in _STOP]


def name_and_gender(u) -> tuple[str, str]:
    """(murojaat uchun ism yoki "", "f"|"m"|"n")."""
    ws = _words(u)
    low = [w.lower() for w in ws]
    g = ""
    if any(w in _F_WORD for w in low):
        g = "f"
    elif any(w in _M_WORD for w in low):
        g = "m"
    first = ""
    for w in ws:
        if len(w) < 3 or w.lower() in _F_WORD | _M_WORD:
            continue
        if len(ws) < 2:
            first = first or w
            continue
        if _F_SUR.search(w) and len(w) > 5:
            g = g or "f"
            continue
        if _M_SUR.search(w) and len(w) > 4 and w.lower() not in _M_A:
            g = g or "m"
            continue
        first = first or w
    if first and not g:
        lw = first.lower()
        if lw in _M_A or _M_NAME.search(lw):
            g = "m"
        elif _F_NAME.search(lw):
            g = "f"
    if first and not g:
        g = _ask_gender(first)
    if first and not first[0].isupper():
        first = first.capitalize()
    return first, g or "n"


def _ask_gender(name: str) -> str:
    try:
        from .humanize import _call
        from .voice import api_key
        key = api_key()
        if not key:
            return ""
        r = _call(key, f'Ўзбекистонда "{name}" исми аёлникими ёки эркакникими? Аниқ билмасанг "n". '
                       'JSON: {"g": "f"|"m"|"n"}')
        return r.get("g") if r.get("g") in ("f", "m") else ""
    except Exception as exc:  # noqa: BLE001
        log.warning("jins: %s", type(exc).__name__)
        return ""


async def run(client, store, now: datetime) -> str:
    if not (9 <= now.hour < 21):
        return "tug'ilgan kun: vaqti emas"
    try:
        res = await client(functions.contacts.GetBirthdaysRequest())
    except Exception as exc:  # noqa: BLE001
        return f"tug'ilgan kun: o'qilmadi ({type(exc).__name__})"
    users = {u.id: u for u in res.users}
    me = await client.get_me()
    sent, done = 0, []
    for cb in res.contacts:
        b = cb.birthday
        if (b.day, b.month) != (now.day, now.month):
            continue
        u = users.get(cb.contact_id)
        if not u or u.bot or u.deleted or u.id == me.id:
            continue
        key = f"bday:{u.id}:{now.year}"
        if store.meta_get(key):
            continue
        if sent >= MAX_PER_PASS:
            break
        name, g = name_and_gender(u)
        text = TEXT[g].format(hi=f"{name}, " if name else "Ассалому алайкум! Сизни ")
        if not name:
            text = text.replace("Сизни туғилган кунингиз муборак!", "Туғилган кунингиз муборак!")
        card = ASSETS / CARD[g]
        msg = (await tg.send_file(client, u, str(card), caption=text) if card.is_file()
               else await tg.send(client, u, text))
        if msg is None:
            continue
        store.meta_set(key, json.dumps({"at": now.isoformat(timespec="minutes"), "g": g}))
        sent += 1
        full = " ".join(x for x in (u.first_name, u.last_name) if x)
        done.append(f"🎂 {full} — {'аёл' if g == 'f' else 'эркак' if g == 'm' else 'умумий'} табрик")
    if done:
        await tg.send(client, "me", "Бугун туғилган кун табриги юборилди:\n" + "\n".join(done))
    return f"tug'ilgan kun: {sent} ta tabrik"
