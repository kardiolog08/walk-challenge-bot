"""Sovg'alar (doktor 2026-12-23, Чалдини «ўзаро алмашиш»: sovg'a birinchi va shartsiz beriladi).

1) PDF kundalik — ishtirokchining 3-kunidan (participants.first_seen) boshlab, bir marta:
   shaxsiy «Қон босими ва қадамлар кундалиги» (bot/diary.py) + iliq izoh.
2) Doktorning ovozli xabari — 7-kunidan boshlab, bir marta. Manba: doktor ish akkauntining «Избранное»siga
   ovozli xabar yozadi va unga «Совға» deb javob (reply) qiladi. Eng oxirgisi ishlatiladi (meta `gift_voice`).
   Переслать, yuboruvchi nomi yashirin (drop_author).

Bir odamga bir kunda bittadan ortiq sovg'a ketmaydi. Faqat 10:00–20:00, bir tekshiruvda ≤8 kishi.
Pauzadagilarga yuborilmaydi (pauzadan keyin oladi). Meta: `gift:pdf:<id>`, `gift:voice:<id>` = sana.
[gift] live = false — hech kim olmaydi (faqat sonlar logga).
"""
from __future__ import annotations

import asyncio
import io
import logging
import random
from datetime import date, time

from . import pause, tg
from .status import compute_status, greeting_name

log = logging.getLogger("gift")

PDF_DAY = 3
VOICE_DAY = 7
MAX_PER_PASS = 12
KEYWORDS = ("совға", "совга", "sovg'a", "sovga", "sovg‘a", "sovgʻa")

PDF_TEXT = ("Ассалому алайкум, {ism}! 🎁\n"
            "Сизга кичкина совғам бор — шахсий кундалигингиз. Босим ва қадамларингизни ёзиб борсангиз, "
            "юрагингиз қандай ўзгараётганини ўзингиз кўрасиз.\n"
            "Телефонда тўлдирса бўлади: файлни очиб «Поделиться» → «Файлы» (iPhone) ёки Adobe Acrobat / "
            "Google PDF (Android) билан очинг ва катакчага босиб ёзинг. Хоҳласангиз, чоп этиб ҳам оласиз ❤️")


def _days_in(p, today: date) -> int:
    try:
        return (today - date.fromisoformat(str(p["first_seen"])[:10])).days
    except ValueError:
        return 0


def _is_voice(m) -> bool:
    return bool(getattr(m, "voice", None) or getattr(m, "audio", None))


async def _had_pdf(client, user) -> bool:
    try:
        for m in await client.get_messages(user, search="Кундалик", limit=20):
            if m.out and m.document is not None:
                return True
    except Exception as exc:  # noqa: BLE001
        log.warning("PDF qidiruv: %s", exc)
        return True  # shubhada qayta yubormaymiz
    return False


async def find_voice(mon) -> int | None:
    """«Избранное»da «Совға» deb javob berilgan eng oxirgi ovozli xabar (topilsa meta'ga yoziladi)."""
    async for m in mon.client.iter_messages("me", limit=60):
        text = (m.message or "").strip().lower().strip("!. ")
        rid = getattr(getattr(m, "reply_to", None), "reply_to_msg_id", None)
        if text in KEYWORDS and rid:
            src = await mon.client.get_messages("me", ids=rid)
            if src is not None and _is_voice(src):
                if mon.store.meta_get("gift_voice") != str(rid):
                    mon.store.meta_set("gift_voice", str(rid))
                    await tg.send(mon.client, "me", "🤖 Совға овози қабул қилинди: иштирокчиларга 7-кунидан "
                                                    "бошлаб бир мартадан боради (ким юборгани кўринмайди).",
                                  reply_to=m.id)
                return rid
    v = mon.store.meta_get("gift_voice")
    return int(v) if v else None


async def _send(mon, user, make):
    target = user if mon.cfg.live else "me"
    async with mon.send_lock:
        try:
            res = await make(target)
        except tg.SendBlocked as exc:
            log.error("Sovg'a yuborilmadi: %s", exc)
            return False
        await asyncio.sleep(random.uniform(*mon.cfg.send_delay))
    return bool(res)


async def run(mon, now) -> str:
    cfg = mon.cfg
    if not getattr(cfg, "gift_live", False):
        return "sovg'a: o'chiq (sinov)"
    if not (time(10, 0) <= now.time() < time(20, 0)):
        return "sovg'a: vaqti emas"
    from .diary import make_pdf
    today = now.date()
    voice_id = await find_voice(mon)
    sent_pdf = sent_voice = 0
    for p in mon.store.participants(active_only=True):
        if sent_pdf + sent_voice >= MAX_PER_PASS:
            break
        uid = p["user_id"]
        user = mon.users.get(uid)
        if user is None or pause.is_paused(p, today):
            continue
        days = _days_in(p, today)
        pdf_done = mon.store.meta_get(f"gift:pdf:{uid}")
        if not pdf_done and days >= PDF_DAY and await _had_pdf(mon.client, user):
            pdf_done = "had"  # baza yangilangan (ochiq repoga ko'chish 12-25): chatda allaqachon bor
            mon.store.meta_set(f"gift:pdf:{uid}", pdf_done)
        if not pdf_done and days >= PDF_DAY:
            ism = greeting_name(compute_status(cfg, today, p, []))
            data = io.BytesIO(make_pdf(ism))
            data.name = f"Кундалик — {ism}.pdf"
            caption = PDF_TEXT.format(ism=ism)
            if await _send(mon, user, lambda t: tg.send_file(mon.client, t, data, caption=caption, force_document=True)):
                mon.store.meta_set(f"gift:pdf:{uid}", today.isoformat())
                sent_pdf += 1
                log.info("Sovg'a (kundalik) → %s", p["name"])
            continue
        if (voice_id and pdf_done and pdf_done != today.isoformat() and days >= VOICE_DAY
                and not mon.store.meta_get(f"gift:voice:{uid}")):
            if await _send(mon, user, lambda t: tg._guarded(user, lambda: mon.client.forward_messages(
                    t, [voice_id], from_peer="me", drop_author=True))):
                mon.store.meta_set(f"gift:voice:{uid}", today.isoformat())
                sent_voice += 1
                log.info("Sovg'a (ovoz) → %s", p["name"])
    note = "" if voice_id else "; ovoz hali yo'q («Избранное»da ovozli xabarga «Совға» deb javob yozing)"
    return f"sovg'a: kundalik {sent_pdf} ta, ovoz {sent_voice} ta yuborildi{note}"
