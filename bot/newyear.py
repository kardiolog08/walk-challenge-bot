"""Yangi yil tabrigi (doktor 2026-12-31): doktorning rasmi bilan tabriknoma, uning nomidan.

1) Avval faqat «Избранное»ga namuna (rasm + matn) va kimlarga ketishi (sonlar).
2) Doktor «Юбор» (hammaga: challenge ishtirokchilari + Telegram kontaktlari) yoki «Челленжга юбор»
   (faqat challenge) deb yozgandan keyingina yuboriladi. Har odamga bir marta (meta `ny:<yil>:<uid>`).
Loglar ochiq — faqat sonlar.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import random
import re
from datetime import datetime
from pathlib import Path

from telethon import errors
from telethon.tl import functions

from . import tg
from .birthdays import name_and_gender

log = logging.getLogger(__name__)
YEAR = 2027
FONTS = Path(__file__).resolve().parent.parent / "assets" / "fonts"
PER_PASS = 200
META = f"ny:{YEAR}"

TEXT_CH = ("{hi}Янги {y} йилингиз муборак! 🎄\n\n"
           "Челленждаги ҳар бир қадамингиз — юрагингизга қилган ғамхўрлигингиз. Шу йўлдан тўхтаманг. "
           "Сизга ва оилангизга мустаҳкам соғлиқ, юрагингизга хотиржамлик, хонадонингизга тинчлик ва барака "
           "тилайман.\n\n"
           "Ҳурмат билан, кардиолог Машхура Сирожиддиновна")
TEXT_ALL = ("{hi}Янги {y} йилингиз муборак! 🎄\n\n"
            "Сизга ва яқинларингизга мустаҳкам соғлиқ, юрагингизга хотиржамлик, хонадонингизга тинчлик, "
            "файз ва барака тилайман. Янги йил қувонч ва яхши янгиликларга тўла бўлсин.\n\n"
            "Ҳурмат билан, кардиолог Машхура Сирожиддиновна")


def _font(size: int, bold: bool = True):
    from PIL import ImageFont
    return ImageFont.truetype(str(FONTS / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")), size)


def make_card(photo: bytes | None) -> bytes:
    from PIL import Image, ImageDraw, ImageFilter
    W, H = 1080, 1350
    img = Image.new("RGB", (W, H), (12, 27, 58))
    d = ImageDraw.Draw(img)
    for y in range(H):  # to'q ko'k gradient
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(12 + 14 * t), int(27 + 20 * t), int(58 + 40 * t)))
    rnd = random.Random(YEAR)
    for _ in range(140):  # qor / yulduzchalar
        x, y, r = rnd.randint(0, W), rnd.randint(0, H), rnd.choice((1, 1, 2, 2, 3))
        if 140 < x < 940 and y > 760:
            continue  # matn ustiga tushmasin
        c = rnd.choice(((255, 255, 255), (240, 214, 140)))
        d.ellipse([x - r, y - r, x + r, y + r], fill=c)
    gold = (232, 196, 110)
    cx, cy, R = W // 2, 430, 270
    glow = Image.new("L", (W, H), 0)
    ImageDraw.Draw(glow).ellipse([cx - R - 40, cy - R - 40, cx + R + 40, cy + R + 40], fill=120)
    img.paste((70, 60, 30), (0, 0), glow.filter(ImageFilter.GaussianBlur(40)))
    d = ImageDraw.Draw(img)
    d.ellipse([cx - R - 12, cy - R - 12, cx + R + 12, cy + R + 12], fill=gold)
    if photo:
        p = Image.open(io.BytesIO(photo)).convert("RGB")
        s = min(p.size)
        p = p.crop(((p.width - s) // 2, (p.height - s) // 2, (p.width + s) // 2, (p.height + s) // 2))
        p = p.resize((2 * R, 2 * R))
        m = Image.new("L", (2 * R, 2 * R), 0)
        ImageDraw.Draw(m).ellipse([0, 0, 2 * R, 2 * R], fill=255)
        img.paste(p, (cx - R, cy - R), m)
    else:
        d.ellipse([cx - R, cy - R, cx + R, cy + R], fill=(30, 50, 95))

    def center(y, text, font, fill):
        w = d.textlength(text, font=font)
        d.text(((W - w) / 2, y), text, font=font, fill=fill)

    center(770, "Янги", _font(64), (255, 255, 255))
    center(845, f"{YEAR}", _font(170), gold)
    center(1035, "йилингиз муборак!", _font(64), (255, 255, 255))
    d.line([(W / 2 - 220, 1135), (W / 2 + 220, 1135)], fill=gold, width=3)
    # yurak + EKG chizig'i
    hx, hy = W // 2, 1170
    d.line([(hx - 200, hy), (hx - 60, hy), (hx - 40, hy - 20), (hx - 20, hy + 22), (hx, hy - 30),
            (hx + 20, hy + 15), (hx + 40, hy), (hx + 200, hy)], fill=(235, 90, 110), width=5)
    center(1225, "Ҳурмат билан, кардиолог", _font(36, False), (220, 225, 240))
    center(1272, "Машхура Сирожиддиновна", _font(44), gold)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


async def _recipients(client, store, everyone: bool) -> list[tuple[object, str, bool]]:
    """(user, murojaat, challenge'danmi)."""
    me = await client.get_me()
    out: dict[int, tuple] = {}
    for p in store.participants(active_only=True):
        try:
            u = await client.get_entity(p["user_id"])
        except Exception:  # noqa: BLE001
            continue
        hi = (p["first_name"] if "first_name" in p.keys() and p["first_name"] else "") or name_and_gender(u)[0]
        out[u.id] = (u, hi, True)
    if everyone:
        res = await client(functions.contacts.GetContactsRequest(hash=0))
        for u in res.users:
            if u.id in out or u.bot or u.deleted or u.id == me.id or getattr(u, "support", False):
                continue
            out[u.id] = (u, name_and_gender(u)[0], False)
    return list(out.values())


async def run(client, store, now: datetime) -> str:
    st = json.loads(store.meta_get(META) or "{}")
    if now.year > YEAR or (now.year == YEAR and now.month > 1) or (now.year == YEAR and now.day > 3):
        return "yangi yil: muddati o'tdi"
    if not st.get("preview"):
        try:
            photo = await client.download_profile_photo("me", file=bytes)
        except Exception:  # noqa: BLE001
            photo = None
        card = make_card(photo)
        ch = len(store.participants(active_only=True))
        try:
            cn = len((await client(functions.contacts.GetContactsRequest(hash=0))).users)
        except Exception:  # noqa: BLE001
            cn = 0
        f = io.BytesIO(card)
        f.name = "yangi_yil.jpg"
        await tg.send_file(client, "me", f, caption=TEXT_CH.format(hi="Баходир ака, ", y=YEAR)[:1000])
        m = await tg.send(client, "me",
                          "👀 НАМУНА — ҳали ҳеч кимга юборилмади. Юқоридаги табрик (расмингиз билан) челлендж "
                          "иштирокчиларига шу матнда, бошқа контактларга эса қуйидаги матнда кетади:\n\n"
                          + TEXT_ALL.format(hi="Дилноза, ", y=YEAR) +
                          f"\n\nЧеллендж: {ch} киши. Telegram контактлари: {cn} та.\n"
                          "✅ Ҳаммага юбориш учун: «Юбор» деб ёзинг.\n"
                          "✅ Фақат челлендж иштирокчиларига: «Челленжга юбор».")
        st = {"preview": getattr(m, "id", 1)}
        store.meta_set(META, json.dumps(st))
        return "yangi yil: namuna yuborildi"
    if not st.get("mode"):
        async for msg in client.iter_messages("me", min_id=st["preview"], limit=30):
            if not msg.out or not msg.text:
                continue
            t = msg.text.strip().lower()
            if re.search(r"(челленж|челлендж|chellenj|challenge)\w*\s+(юбор|yubor)", t):
                st["mode"] = "ch"
            elif re.match(r"^\s*(юбор|yubor|тасдиқ|tasdiq|ҳа|ha)\b", t):
                st["mode"] = "all"
            if st.get("mode"):
                store.meta_set(META, json.dumps(st))
                await tg.send(client, "me", "✅ Янги йил табриги юборила бошлади.")
                break
        if not st.get("mode"):
            return "yangi yil: ruxsat kutilmoqda"
    if not (8 <= now.hour or now.hour < 1):
        return "yangi yil: vaqti emas"
    try:
        photo = await client.download_profile_photo("me", file=bytes)
    except Exception:  # noqa: BLE001
        photo = None
    card = make_card(photo)
    sent = left = 0
    for u, hi, is_ch in await _recipients(client, store, st["mode"] == "all"):
        key = f"{META}:{u.id}"
        if store.meta_get(key):
            continue
        if sent >= PER_PASS:
            left += 1
            continue
        text = (TEXT_CH if is_ch else TEXT_ALL).format(hi=f"{hi}, " if hi else "", y=YEAR)
        if not hi:
            text = text[0].upper() + text[1:]
        f = io.BytesIO(card)
        f.name = "yangi_yil.jpg"
        try:
            msg = await tg.send_file(client, u, f, caption=text)
        except Exception as exc:  # noqa: BLE001 — FloodWait va h.k.: keyingi o'tishda davom
            log.warning("yangi yil: %s", type(exc).__name__)
            left += 1
            break
        store.meta_set(key, "1")
        if msg is not None:
            sent += 1
        await asyncio.sleep(1.5)
    st["sent"] = st.get("sent", 0) + sent
    store.meta_set(META, json.dumps(st))
    if not left and not st.get("done"):
        st["done"] = True
        store.meta_set(META, json.dumps(st))
        await tg.send(client, "me", f"🎄 Янги йил табриги юборилди: {st['sent']} кишига.")
    return f"yangi yil: {sent} ta yuborildi, {left} ta qoldi"
