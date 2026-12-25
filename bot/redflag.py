"""Shoshilinch belgilar (doktor 2026-12-19): bosim ≥180/110, ko'krak og'rig'i, nafas qisishi, hushdan ketish.

Bunday gap kelsa (oylik javob, kundalik matn yoki ovozli xabar) — bemorning o'ziga darhol:
«Бу шошилинч ҳолат бўлиши мумкин. Ҳозир 103 га қўнғироқ қилинг.» (pauzada bo'lsa ham), keyin doktorga 🚨.
Bir odamga kuniga bir marta (meta `redflag:<sana>:<id>`).

Kundalik matnlar: avval kalit so'z / bosim raqami bilan saralanadi, keyin Gemini tasdiqlaydi (masalan «нафас машқи»
yoki boshqa odam haqida gap shoshilinch emas). Gemini ishlamasa — bemorga yozilmaydi, faqat doktorga
«tasdiqlanmadi» deb xabar boradi.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date

from .voice import api_key

log = logging.getLogger("redflag")

URGENT_TEXT = "Бу шошилинч ҳолат бўлиши мумкин. Ҳозир 103 га қўнғироқ қилинг."
FLAGS = {"chest_pain": "ko'krak og'rig'i", "dyspnea": "nafas qisishi", "syncope": "hushdan ketish"}
HIGH = (180, 110)
SCAN_ACTION = "live:redflag_scan"

KEYWORDS = re.compile(
    r"кўкра|кукра|кокра|ko'krak|kokrak|грудн|юрак.{0,15}оғри|yurak.{0,15}og'ri|сердц|"
    r"нафас|nafas|одышк|задыха|ҳаво етиш|havo yetish|"
    r"ҳушдан|хушдан|hushdan|обморо|сознани|кетиб қол|ketib qol|"
    r"(?<!\d)(1[89]\d|2[0-6]\d)\s*[/\\]\s*\d{2,3}|(?<!\d)\d{2,3}\s*[/\\]\s*(1[1-9]\d)(?!\d)",
    re.IGNORECASE)

PROMPT = """Челленж иштирокчиси шифокорга ёзди. Шошилинч белги борми — аниқла.
Матн: «{text}»
Фақат JSON: {{"red_flag": bool, "sys": int|null, "dia": int|null,
  "chest_pain": bool, "dyspnea": bool, "syncope": bool}}
red_flag = true фақат шу ҳолларда: ёзувчининг ўзида (ёки ҳозир ёнидаги одамда) ҳозир ёки яқинда кўкракда/юракда оғриқ,
нафас қисиши, ҳушдан кетиш бўлса, ёки қон босими юқориси ≥180 ёки пасти ≥110 бўлса.
«нафас машқи», ўтмишдаги эски касаллик ҳақида ҳикоя, бошқалар ҳақида умумий гап — red_flag эмас."""


def bp_high(sys_, dia) -> bool:
    try:
        return int(sys_) >= HIGH[0] or int(dia) >= HIGH[1]
    except (TypeError, ValueError):
        return False


def _ask(key: str, text: str) -> dict:
    from .humanize import _call
    return _call(key, PROMPT.format(text=text[:1500]))


async def check_text(text: str) -> tuple[bool | None, list[str]]:
    """(shoshilinchmi, sabablar). None — Gemini ishlamadi (faqat kalit so'z topildi)."""
    if not KEYWORDS.search(text or ""):
        return False, []
    key = api_key()
    if not key:
        return None, ["kalit so'z"]
    try:
        res = await asyncio.to_thread(_ask, key, text)
    except Exception as exc:  # noqa: BLE001
        log.warning("Gemini tasdiqlay olmadi: %s", exc)
        return None, ["kalit so'z"]
    why = [label for k, label in FLAGS.items() if res.get(k) is True]
    if bp_high(res.get("sys"), res.get("dia")):
        why.insert(0, f"bosim {res.get('sys')}/{res.get('dia')}")
    return bool(res.get("red_flag")) or bool(why), why


async def escalate(mon, user, name: str, why: list[str], raw: str, source: str, day: date) -> bool:
    """Bemorga darhol 103 haqida, keyin doktorga 🚨. Bugun allaqachon yuborilgan bo'lsa — False."""
    key = f"redflag:{day.isoformat()}:{user.id}"
    if mon.store.meta_get(key):
        return False
    mon.store.meta_set(key, "1")
    ok = await mon.deliver(user, name, URGENT_TEXT, force=True)
    await mon.client.send_message(
        "me", f"🚨 {name}: {', '.join(why) or 'shoshilinch belgi'} ({source})\nYozgani: «{raw[:400]}»\n"
              + (f"Unga darhol yozildi: «{URGENT_TEXT}»" if ok else "⚠️ Unga xabar yetkazilmadi!")
              + "\nO'zingiz ham bog'laning.")
    log.warning("Shoshilinch → %s: %s", name, why)
    return True


async def scan_texts(mon, day: date) -> str:
    """Bugungi yangi matnli xabarlarni tekshiradi."""
    dkey, found = day.isoformat(), 0
    for user in list(mon.users.values()):
        rows = [r for r in mon.store.submissions(dkey, user.id) if r["kind"] in ("text", "photo", "doc")]
        done = set(filter(None, (mon.store.action_detail(dkey, SCAN_ACTION, user.id) or "").split(",")))
        todo = [r["msg_id"] for r in rows if str(r["msg_id"]) not in done]
        if not todo:
            continue
        try:
            msgs = await mon.client.get_messages(user, ids=todo)
        except Exception as exc:  # noqa: BLE001
            log.warning("Xabarlarni o'qib bo'lmadi: %s", exc)
            continue
        texts = [m.message for m in msgs if m is not None and (m.message or "").strip()]
        if texts:
            raw = "\n".join(texts)
            urgent, why = await check_text(raw)
            p = mon.store.participant(user.id)
            name = p["name"] if p else str(user.id)
            if urgent:
                if await escalate(mon, user, name, why, raw, "kundalik xabar", day):
                    found += 1
            elif urgent is None and not mon.store.meta_get(f"redflag_unsure:{dkey}:{user.id}"):
                mon.store.meta_set(f"redflag_unsure:{dkey}:{user.id}", "1")
                await mon.client.send_message(
                    "me", f"🩺 {name} yozganida shoshilinch belgi bo'lishi mumkin (AI tasdiqlay olmadi, bemorga "
                          f"hech narsa yozilmadi):\n«{raw[:400]}»\nO'zingiz ko'rib chiqing.")
        mon.store.set_action(dkey, SCAN_ACTION, user.id, ",".join(sorted(done | {str(i) for i in todo})))
    return f"shoshilinch: {found} ta"
