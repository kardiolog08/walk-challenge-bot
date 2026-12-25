"""Savollar shabloni (doktor 2026-12-18 so'radi, 2026-12-23 ruxsat berdi).

«Chellenj» kanalidagi (doktorning bazasi) 28-xabar — «Челленжга хуш келибсиз … саволларга жавоб беринг» —
olmagan ishtirokchiga Переслать qilinadi, yuboruvchi nomi yashiriladi (drop_author).
Kitob havolasi bu yerda emas: uni bot/booklink.py yuboradi (2026-12-20).

Kimga allaqachon borgan bo'lsa, qayta yuborilmaydi: chatda biz yuborgan shablon bor yoki ishtirokchi
savollarga javob yozgan. Natija meta `onboard:qa:<user_id>` da (had / sent:<sana>).

[onboard] live = false — hech kim olmaydi: doktorning «Избранное»siga kunda bir marta reja
(kimga nima ketadi) boradi. live = true — har tekshiruvda yuboriladi (faqat 09:00–21:00).
Reja (ismlar ro'yxati) faqat «Избранное»ga boradi, GitHub logiga emas.
"""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import time

from telethon.tl import types as T

from . import pause, tg

log = logging.getLogger("onboard")

CHANNEL_ID = 6005869598  # «Chellenj»
QA_POSTS = [28, 29]      # savol-javob shabloni + tagidagi doktor audiosi (doktor 2026-12-23)
MAX_PER_PASS = 8         # Telegram spam-filtri uchun bir tekshiruvda ko'pi bilan shuncha odam

QA_OUT = ("саволларга жавоб беринг", "savollarga javob bering")
QA_IN = ("Исм-фамилиянгиз", "Ёшингиз", "familiyangiz", "Yoshingiz")


async def _has(client, user, words, out: bool) -> bool:
    for w in words:
        async for m in client.iter_messages(user, search=w, limit=10):
            if bool(m.out) == out:
                return True
    return False


async def needs(mon, user) -> dict[str, bool]:
    """{'qa': yuborish kerakmi}; topilganini meta'ga «had» deb yozadi."""
    out = {}
    for part, check in (("qa", lambda: _qa_done(mon.client, user)),):
        key = f"onboard:{part}:{user.id}"
        if mon.store.meta_get(key):
            out[part] = False
            continue
        if await check():
            mon.store.meta_set(key, "had")
            out[part] = False
        else:
            out[part] = True
    return out


async def _qa_done(client, user) -> bool:
    return await _has(client, user, QA_OUT, True) or await _has(client, user, QA_IN, False)


async def _forward(mon, user, ids: list[int]) -> bool:
    target = user if mon.cfg.live else "me"
    async with mon.send_lock:
        try:
            res = await tg._guarded(user, lambda: mon.client.forward_messages(
                target, ids, from_peer=T.PeerChannel(CHANNEL_ID), drop_author=True))
        except tg.SendBlocked as exc:
            log.error("Darslik yuborilmadi: %s", exc)
            return False
        await asyncio.sleep(random.uniform(*mon.cfg.send_delay))
    return bool(res)


async def run(mon, now) -> str:
    cfg = mon.cfg
    if cfg.onboard_live and not (time(9, 0) <= now.time() < time(21, 0)):
        return "savollar shabloni: vaqti emas"  # ishtirokchilarga faqat kunduzi; reja «Избранное»ga istalgan payt
    today = now.date()
    todo = []  # (user, name, [qismlar])
    for p in mon.store.participants(active_only=True):
        if pause.is_paused(p, today):
            continue
        user = mon.users.get(p["user_id"])
        if user is None:
            continue
        need = await needs(mon, user)
        parts = [k for k in ("qa",) if need[k]]
        if parts:
            todo.append((user, p["name"], parts))
    if not todo:
        return "savollar shabloni: hammada bor"

    if not cfg.onboard_live:
        key = f"onboard_preview:{today.isoformat()}"
        if mon.store.meta_get(key):
            return f"savollar shabloni: {len(todo)} kishiga kerak (sinov rejimi, reja yuborilgan)"
        label = {"qa": "📝 саволлар шаблони"}
        lines = [f"• {name} — {', '.join(label[x] for x in parts)}" for _, name, parts in todo]
        text = ("🧪 Savollar shabloni (sinov): hali hech kimga yuborilmadi.\n"
                f"Ruxsat bersangiz, quyidagi {len(todo)} kishiga «Chellenj» kanalidan Переслать qilinadi:\n\n"
                + "\n".join(lines))
        await tg.send(mon.client, "me", text)
        mon.store.meta_set(key, "1")
        return f"savollar shabloni: {len(todo)} kishiga kerak — reja «Избранное»ga yuborildi (sinov)"

    sent = {"qa": 0}
    for user, name, parts in todo[:MAX_PER_PASS]:
        for part in parts:
            ids = QA_POSTS
            if await _forward(mon, user, ids):
                mon.store.meta_set(f"onboard:{part}:{user.id}", f"sent:{today.isoformat()}")
                sent[part] += 1
                log.info("Savollar shabloni yuborildi → %s", name)
    left = max(0, len(todo) - MAX_PER_PASS)
    return f"savollar shabloni: {sent['qa']} kishiga yuborildi" + (f"; {left} kishi navbatda" if left else "")
