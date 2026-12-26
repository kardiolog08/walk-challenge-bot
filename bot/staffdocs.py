"""Xodimlarga lavozim yo'riqnomasi (doktor 2026-12-26): PDF + «o'qib, javob yozing» xabari, kontakt nomini
yangilash va javobni nazorat qilish. Ismlar, raqamlar va PDF'lar ochiq kodda emas — `staff.enc` ichida
(CMS, recipient.pem bilan shifrlangan tar.gz: staff.json + PDF'lar).

staff.json:
  {"text": "... {ism} ...",
   "remind": "...", "people": [{"key": "a", "ism": "...", "phone": "+998..."|null,
   "name_has": ["...", ...]|null, "new_name": "...", "pdf": "fayl.pdf"}]}

Logga faqat sonlar chiqadi. Natija (kim javob berdi) doktorning «Избранное»siga boradi.
"""
from __future__ import annotations

import io
import json
import logging
import subprocess
import tarfile
from datetime import datetime, timedelta
from pathlib import Path

from telethon import functions, types

from . import tg

log = logging.getLogger("staffdocs")
ROOT = Path(__file__).resolve().parents[1]
ENC = ROOT / "staff.enc"
REMIND_AFTER = timedelta(hours=24)
GIVE_UP_AFTER = timedelta(hours=48)


def unpack(data_dir: Path) -> tuple[dict, dict[str, bytes]]:
    raw = subprocess.run(["openssl", "cms", "-decrypt", "-binary", "-inform", "PEM",
                          "-inkey", str(data_dir / "cms.key"), "-recip", str(data_dir / "recipient.pem"),
                          "-in", str(ENC)], capture_output=True, check=True).stdout
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for m in tar.getmembers():
            if m.isfile():
                files[Path(m.name).name] = tar.extractfile(m).read()
    return json.loads(files.pop("staff.json").decode("utf-8")), files


def _digits(s: str | None) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit())


async def _contacts(client) -> list[types.User]:
    res = await client(functions.contacts.GetContactsRequest(hash=0))
    return [u for u in res.users if isinstance(u, types.User)]


async def resolve(client, person: dict, contacts: list[types.User]):
    """Bitta aniq odam: telefon bo'yicha, bo'lmasa kontakt nomi bo'yicha (faqat yagona moslik)."""
    phone = _digits(person.get("phone"))
    if phone:
        for u in contacts:
            if _digits(u.phone) == phone:
                return u
        res = await client(functions.contacts.ImportContactsRequest([types.InputPhoneContact(
            client_id=0, phone="+" + phone, first_name=person["new_name"], last_name="")]))
        return res.users[0] if res.users else None
    keys = [k.lower() for k in person.get("name_has") or []]
    hits = [u for u in contacts
            if any(k in f"{u.first_name or ''} {u.last_name or ''}".lower() for k in keys)]
    return hits[0] if len(hits) == 1 else None


async def rename(client, user: types.User, new_name: str) -> None:
    try:
        await client(functions.contacts.AddContactRequest(id=user, first_name=new_name, last_name="",
                                                          phone=user.phone or "", add_phone_privacy_exception=False))
    except Exception as exc:  # noqa: BLE001
        log.warning("kontakt nomi: %s", type(exc).__name__)


async def send_all(client, store, data_dir: Path, now: datetime) -> str:
    cfg, files = unpack(data_dir)
    contacts = await _contacts(client)
    sent, missing, already, lines = 0, 0, 0, []
    for p in cfg["people"]:
        key = f"staff:{p['key']}"
        if store.meta_get(key):
            already += 1
            continue
        user = await resolve(client, p, contacts)
        if user is None:
            missing += 1
            lines.append(f"❓ {p['ism']} — Telegram'да топилмади, юборилмади")
            continue
        await rename(client, user, p["new_name"])
        old_key, deleted = p.get("replaces") and f"staff:{p['replaces']}", False
        if old_key and store.meta_get(old_key):
            ost = json.loads(store.meta_get(old_key))
            try:
                await client.delete_messages(ost["uid"], [ost["msg"]], revoke=True)
                deleted = True
            except Exception as exc:  # noqa: BLE001
                log.warning("eski xabar: %s", type(exc).__name__)
            ost["state"] = "superseded"
            store.meta_set(old_key, json.dumps(ost))
        caption = cfg["text"].format(ism=p["ism"])
        doc = io.BytesIO(files[p["pdf"]])
        doc.name = p["pdf"]
        msg = await tg.send_file(client, user, doc, caption=caption, force_document=True)
        if msg is None:
            missing += 1
            lines.append(f"❌ {p['ism']} — юбориб бўлмади")
            continue
        store.meta_set(key, json.dumps({"uid": user.id, "ism": p["ism"], "msg": msg.id,
                                        "at": now.isoformat(timespec="seconds"), "state": "sent"}))
        sent += 1
        lines.append(f"📤 {p['ism']} — юборилди{' (эски нусха ўчирилди)' if deleted else ''}, "
                     f"контакт «{p['new_name']}» деб сақланди")
    store.meta_set("staff:remind_text", cfg.get("remind", ""))
    if lines:
        await tg.send(client, "me", "📋 Лавозим йўриқномалари:\n\n" + "\n".join(lines)
                      + "\n\nЖавоб ёзганларни ҳар текширувда сизга хабар қиламан.")
    return f"yo'riqnoma: {sent} ta yuborildi, {already} ta oldin, {missing} ta topilmadi"


async def follow_up(client, store, now: datetime) -> str:
    """Har pass: javob berganlarni doktorga xabar qiladi; 24 soatda javob bo'lmasa bitta eslatma; 48 soatda doktorga."""
    rows = [(k, json.loads(v)) for k, v in store.meta_items("staff:") if k != "staff:remind_text"]
    if not rows:
        return "yo'riqnoma: kuzatuv yo'q"
    news, pending = [], 0
    for key, st in rows:
        if st["state"] in ("ok", "gave_up", "superseded"):
            continue
        replied = None
        async for m in client.iter_messages(st["uid"], min_id=st["msg"], limit=20):
            if not m.out:
                replied = m
                break
        if replied:
            st["state"] = "ok"
            news.append(f"✅ {st['ism']} жавоб ёзди: «{(replied.message or '[файл/овоз]')[:120]}»")
        else:
            age = now - datetime.fromisoformat(st["at"])
            if st["state"] == "sent" and age >= REMIND_AFTER and 9 <= now.hour < 20:
                text = (store.meta_get("staff:remind_text") or "").format(ism=st["ism"])
                if text and await tg.send(client, st["uid"], text):
                    st["state"] = "reminded"
                    news.append(f"🔔 {st['ism']} — 24 соатда жавоб йўқ, эслатма юборилди")
            elif st["state"] == "reminded" and age >= GIVE_UP_AFTER:
                st["state"] = "gave_up"
                news.append(f"⚠️ {st['ism']} — 2 кунда ҳам жавоб ёзмади, ўзингиз гаплашинг")
            pending += st["state"] in ("sent", "reminded")
        store.meta_set(key, json.dumps(st))
    if news:
        await tg.send(client, "me", "📋 Лавозим йўриқномаси — назорат:\n\n" + "\n".join(news))
    return f"yo'riqnoma: {len(news)} ta yangilik, {pending} ta javob kutilmoqda"
