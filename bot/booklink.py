"""«Савдогарлар устози» havolasi (doktor 2026-12-20): papkadagi «challenge» chatidagi birinchi darsdan olinadi
va hali olmagan ishtirokchilarga yuboriladi."""
from __future__ import annotations

import logging
import re

from telethon import functions, types

log = logging.getLogger("booklink")
URL = re.compile(r"https?://\S+|(?:t\.me|youtu\.be|youtube\.com)/\S+", re.I)
BOOK = re.compile(r"савдогар|savdogar|устози|ustozi", re.I)


async def source_chats(client, folder):
    out = []
    for peer in list(folder.pinned_peers) + list(folder.include_peers):
        if isinstance(peer, (types.InputPeerChannel, types.InputPeerChat)):
            try:
                out.append(await client.get_entity(peer))
            except Exception as exc:  # noqa: BLE001
                log.warning("chat: %s", exc)
    return out


def _links(msg) -> list[str]:
    found = URL.findall(msg.message or "")
    for e in msg.entities or []:
        if isinstance(e, types.MessageEntityTextUrl):
            found.append(e.url)
    btns = getattr(msg, "reply_markup", None)
    for row in getattr(btns, "rows", []) or []:
        for b in row.buttons:
            if getattr(b, "url", None):
                found.append(b.url)
    return found


async def describe(client, folder) -> None:
    """Faqat o'qish: papkadagi guruh/kanallar va ulardagi kitob havolalari."""
    for ch in await source_chats(client, folder):
        title = getattr(ch, "title", "?")
        print(f"\n== {type(ch).__name__} «{title}» id={ch.id} forum={getattr(ch, 'forum', False)}")
        if getattr(ch, "forum", False):
            res = await client(functions.messages.GetForumTopicsRequest(peer=ch, offset_date=None, offset_id=0,
                                                                         offset_topic=0, limit=50))
            for t in res.topics:
                print(f"   topic {t.id}: «{getattr(t, 'title', '')}»")
                k = 0
                async for m in client.iter_messages(ch, reply_to=t.id, reverse=True, limit=60):
                    links = _links(m)
                    if links and any("youtu" in u for u in links):
                        print(f"      #{m.id} media={type(m.media).__name__ if m.media else '-'} "
                              f"«{(m.message or '').replace(chr(10), ' ')[:90]}» links={links[:4]}")
                    k += 1
        n = 0
        async for m in client.iter_messages(ch, reverse=True, limit=400):
            links = _links(m)
            text = (m.message or "").replace("\n", " ")
            topic = getattr(getattr(m, "reply_to", None), "reply_to_top_id", None) or \
                getattr(getattr(m, "reply_to", None), "reply_to_msg_id", None)
            if False:
                print(f"   #{m.id} {m.date:%m-%d} topic={topic} media={type(m.media).__name__ if m.media else '-'} "
                      f"«{text[:90]}» links={links[:4]}")
            n += 1
        print(f"   jami xabar (≤400): {n}")


# «Chellenj» forumi → «1- дарс» → #23 (2026-11-29)
PLAYLIST_ID = "PLLtJC0nyMhIYUCvc5DOThqL2_l_6MQRTi"
LINK = f"https://youtube.com/playlist?list={PLAYLIST_ID}"
TEXT = """Ассалому алайкум, {ism}! 🙂
«Савдогарлар устози» аудиокитобининг ҳаволаси — шу ердан тинглашингиз мумкин:
{link}
Юриш пайтида қулоқчинда тинглаб юрсангиз, иккаласи бирга бўлади 🎧"""
ACTION = "live:booklink"


async def already_has(client, user) -> bool:
    """Chatda kitob havolasi bormi (Telegram qidiruvi uzun havolani bo'laklab izlaydi — ikki usul)."""
    for q in (PLAYLIST_ID, "playlist", "Савдогар", "savdogar"):
        for m in await client.get_messages(user, search=q, limit=30):
            links = _links(m)
            if any(PLAYLIST_ID in u for u in links) or (BOOK.search(m.message or "") and
                                                         any("youtu" in u for u in links)):
                return True
    return False


async def send_missing(mon, now) -> str:
    """Havolani hali olmaganlarga bir martadan (doktor 2026-12-20). Pauzadagilar va kitob so'ralmaydiganlarga emas."""
    from datetime import time as _t
    from .status import book_line, compute_status, greeting_name
    if not mon.cfg.live:
        return "kitob havolasi: TEST"
    if not (_t(9, 0) <= now.time() < _t(21, 0)):
        return "kitob havolasi: vaqti emas"
    store, sent, had, skip = mon.store, 0, 0, 0
    for p in store.participants():
        user = mon.users.get(p["user_id"])
        if user is None or store.action_done("booklink", ACTION, user.id):
            continue
        st = compute_status(mon.cfg, now.date(), p, [])
        if not book_line(mon.cfg, st):  # pauza emas, lekin kitob so'ralmaydigan odam (people.json: book_no_ask)
            skip += 1
            continue
        try:
            found = await already_has(mon.client, user)
        except Exception as exc:  # noqa: BLE001
            log.warning("qidiruv: %s", exc)
            continue
        if found:
            store.set_action("booklink", ACTION, user.id, "oldin olgan")
            had += 1
            continue
        if await mon.deliver(user, p["name"], TEXT.format(ism=greeting_name(st), link=LINK)):
            store.set_action("booklink", ACTION, user.id, now.isoformat(timespec="seconds"))
            sent += 1
    return f"kitob havolasi: {sent} kishiga yuborildi, {had} tasida oldin bor edi, {skip} tasi kitob so'ralmaydigan"
