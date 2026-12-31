"""GitHub Actions uchun kirish nuqtasi: doimiy dastur o'rniga jadval bo'yicha qisqa ishga tushiriladi.

  python gh_run.py prepare                 Secrets (TG_API_ID, TG_API_HASH, CHALLENGE_BOT_TOKEN) → data/secrets.json
  python gh_run.py login-code PHONE        Telegram kirish kodini yuborish (1-qadam)
  python gh_run.py login-finish CODE       Kod bilan kirish (2-qadam; ikki bosqichli parol TG_2FA env'dan)
  python gh_run.py once [--seconds N]      Bitta aylanish: o'qish, javoblar, eslatma/hisobot, N soniya bot buyruqlari

Maxfiy qiymatlar hech qachon logga chiqarilmaydi.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from telethon import events  # noqa: E402

from bot import tg  # noqa: E402
from bot.ai import PhotoChecker  # noqa: E402
from bot.config import DATA_DIR, DB_PATH, SESSION_PATH, load_config, load_secrets, save_secrets  # noqa: E402
from bot.service import Monitor, start_panel  # noqa: E402
from bot.store import Store  # noqa: E402

LOGIN_STATE = DATA_DIR / "login.json"
log = logging.getLogger("gh_run")


def cmd_prepare() -> int:
    sec = load_secrets()
    from bot import people
    priv = people.load()  # shifrlangan private.enc dan (kalitlar, karta)
    for k in ("gemini_key", "fine_card", "api_id", "api_hash", "bot_token"):
        if priv.get(k):
            sec[k] = priv[k]
    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip().lower()
    token = os.environ.get("CHALLENGE_BOT_TOKEN", "").strip()
    if api_id:
        if not api_id.isdigit():
            print("❌ TG_API_ID faqat raqam bo'lishi kerak.")
            return 3
        sec["api_id"] = int(api_id)
    if api_hash:
        sec["api_hash"] = api_hash
    if token:
        sec["bot_token"] = token
    save_secrets(sec)
    print("api_id:", "bor" if sec.get("api_id") else "YO'Q", "| api_hash:", "bor" if sec.get("api_hash") else "YO'Q",
          "| bot token:", "bor" if sec.get("bot_token") else "yo'q",
          "| Telegram sessiyasi:", "bor" if tg.session_file().exists() else "yo'q")
    return 0 if sec.get("api_id") and sec.get("api_hash") else 3


def _client():
    sec = load_secrets()
    return tg.new_client(str(SESSION_PATH), int(sec["api_id"]), sec["api_hash"])


async def cmd_login_code(phone: str) -> int:
    phone = phone.strip().replace(" ", "")
    client = _client()
    await client.connect()
    try:
        if await client.is_user_authorized():
            print("✅ Telegram allaqachon ulangan — qayta kirish shart emas.")
            return 0
        sent = await client.send_code_request(phone)
        LOGIN_STATE.write_text(json.dumps({"phone": phone, "hash": sent.phone_code_hash}), encoding="utf-8")
        print("✅ Kod Telegram ilovangizga yuborildi. Endi «login-finish» ni kod bilan ishga tushiring.")
        return 0
    finally:
        await client.disconnect()


async def cmd_login_finish(code: str) -> int:
    from telethon import errors as tgerr

    if not LOGIN_STATE.exists():
        print("❌ Avval 1-qadam (kod yuborish) bajarilishi kerak.")
        return 3
    st = json.loads(LOGIN_STATE.read_text(encoding="utf-8"))
    client = _client()
    await client.connect()
    try:
        try:
            await client.sign_in(phone=st["phone"], code=code.strip().replace(" ", ""), phone_code_hash=st["hash"])
        except tgerr.SessionPasswordNeededError:
            pw = os.environ.get("TG_2FA", "")
            if not pw:
                print("❌ Akkauntda ikki bosqichli parol bor. TG_2FA secret'ini qo'shib, 2-qadamni qayta ishga tushiring.")
                return 3
            await client.sign_in(password=pw)
        except (tgerr.PhoneCodeInvalidError, tgerr.PhoneCodeExpiredError) as exc:
            LOGIN_STATE.unlink(missing_ok=True)
            print(f"❌ Kod noto'g'ri yoki eskirgan ({type(exc).__name__}). 1-qadamdan qayta boshlang.")
            return 3
        me = await client.get_me()
        LOGIN_STATE.unlink(missing_ok=True)
        print(f"✅ Telegramga ulandi: {tg.display_name(me)}" + (f" (@{me.username})" if me.username else ""))
        return 0
    finally:
        await client.disconnect()


# Ochiq repo (2026-12-25): GitHub loglarini hamma ko'radi. Batafsil log — shifrlangan keshdagi data/logs/ ga,
# ekranga faqat qisqa natijalar, ishtirokchilar ismlari «•••» bilan yopiladi.
_builtin_print = print
_SECRET_WORDS: set[str] = set()


def _hide_names(store) -> None:
    import re as _re
    for p in store.participants(active_only=False):
        for part in _re.split(r"[\s,.()«»\"']+", f"{p['name'] or ''} {p['first_name'] or ''}"):
            if len(part) >= 3:
                _SECRET_WORDS.add(part.lower())


def print(*args, **kw):  # noqa: A001
    import re as _re
    text = " ".join(str(a) for a in args)
    for w in sorted(_SECRET_WORDS, key=len, reverse=True):
        text = _re.sub(_re.escape(w), "•••", text, flags=_re.IGNORECASE)
    _builtin_print(text[:300], **kw)


async def cmd_once(seconds: int) -> int:
    cfg = load_config()
    try:
        client = await tg.connect(clone=False)
    except tg.NotLoggedIn as exc:
        print(f"⏸ {exc} Telegram hali ulanmagan — tekshiruv o'tkazib yuborildi.")
        return 0
    store = Store(DB_PATH)
    mon = Monitor(cfg, client, store, PhotoChecker(cfg.ai_enabled, cfg.ai_model))
    from bot import humanize as _hz
    from bot import people
    _hz.STORE = store
    _builtin_print(people.apply())
    try:
        me = await client.get_me()
        users = await mon.refresh_participants()
        _hide_names(store)
        mon.initialized = True
        today = cfg.today()
        if not store.meta_get(f"first_day:{cfg.mode}"):
            store.meta_set(f"first_day:{cfg.mode}", today.isoformat())
        from bot import assistant
        assistant.load_overrides(store)
        try:
            print(await assistant.handle_commands(mon, today))
        except Exception as exc:  # noqa: BLE001
            print(f"yordamchi: xato — {exc}")
        client.add_event_handler(mon.on_new_message, events.NewMessage(incoming=True))
        bot_status = await start_panel(cfg, mon, me)
        if mon.panel is not None:
            try:
                await mon.panel.client.catch_up()  # ishga tushmagan paytda botga yozilgan buyruqlar
            except Exception as exc:  # noqa: BLE001
                log.warning("Bot yangilanishlarini olib bo'lmadi: %s", exc)
        print(f"{cfg.now():%d.%m.%Y %H:%M} | rejim: {'LIVE' if cfg.live else 'TEST'} | "
              f"ishtirokchilar: {len(users)} | bot: {bot_status}")
        added = await mon.sync_day(today)
        print(f"Bugungi yangi qaydlar: {added}")
        if cfg.live:
            try:
                from bot import redflag
                print(await redflag.scan_texts(mon, today))
            except Exception:  # noqa: BLE001
                log.exception("Shoshilinch tekshiruvda xato")
        reacted = 0
        for user in list(mon.users.values()):
            reacted += await mon.react_day(user, today)
        print(f"Reaksiyalar (❤ video, 👍 rasm): {reacted}")
        if cfg.auto_ack:
            for user in list(mon.users.values()):
                await mon.send_ack(user, today)
        await mon.tick()
        try:
            from bot.voice import answer_voices
            print(await answer_voices(mon, today))
        except Exception as exc:  # noqa: BLE001
            print(f"ovoz: xato — {exc}")
        try:
            from bot.pause import send_checkins, send_notices
            print(await send_notices(mon, today))
            print(await send_checkins(mon, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"pauza: xato — {exc}")
        try:
            from bot import monthly
            for step in (monthly.ask_all, monthly.collect, monthly.send_summary):
                print(await step(mon, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"oylik: xato — {exc}")
        try:
            from bot import onboard
            print(await onboard.run(mon, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"savollar shabloni: xato — {exc}")
        try:
            from bot import gift
            print(await gift.run(mon, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"sovg'a: xato — {exc}")
        try:
            from bot.fines import send_fine_notices
            print(await send_fine_notices(mon, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"jarima: xato — {exc}")
        try:
            from bot import staffdocs
            now = cfg.now()
            if cfg.live and staffdocs.ENC.is_file() and 9 <= now.hour < 20:
                print(await staffdocs.send_all(client, store, DATA_DIR, now))
            print(await staffdocs.follow_up(client, store, now))
            if cfg.live and staffdocs.ENC.is_file():
                from bot import staffctl
                scfg, sfiles = staffdocs.unpack(DATA_DIR)
                print(await staffctl.run(client, store, scfg, sfiles, now))
        except Exception as exc:  # noqa: BLE001
            print(f"yo'riqnoma: xato — {type(exc).__name__}")
        try:
            from bot import birthdays
            if cfg.live:
                print(await birthdays.run(client, store, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"tug'ilgan kun: xato — {type(exc).__name__}")
        try:
            from bot import newyear
            if cfg.live:
                print(await newyear.run(client, store, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"yangi yil: xato — {type(exc).__name__}")
        try:
            from bot import booklink
            print(await booklink.send_missing(mon, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"kitob havolasi: xato — {exc}")
        try:
            from bot.story import post_story
            print(await post_story(client, store, cfg.now()))
        except Exception as exc:  # noqa: BLE001
            print(f"story: xato — {exc}")
        import time as _t
        t0 = _t.monotonic()
        if seconds > 0:
            await asyncio.sleep(seconds)
            print(f"[{_t.monotonic() - t0:.0f}s] tick boshlandi")
            try:
                await asyncio.wait_for(mon.tick(), timeout=300)
                print(f"[{_t.monotonic() - t0:.0f}s] tick tugadi")
            except asyncio.TimeoutError:
                print(f"[{_t.monotonic() - t0:.0f}s] tick 300 s da tugamadi — to'xtatildi")
        if mon.panel is not None:
            for task in list(mon.panel.tasks):
                try:
                    await asyncio.wait_for(task, timeout=120)
                except Exception:  # noqa: BLE001
                    pass
        return 0
    finally:
        print(f"yakunlash: {len(mon.ack_tasks)} ta javob vazifasi to'xtatiladi")
        for task in list(mon.ack_tasks.values()):
            task.cancel()
        if mon.panel is not None and mon.panel.client.is_connected():
            await mon.panel.client.disconnect()
        store.close()
        if client.is_connected():
            try:
                await asyncio.wait_for(client.disconnect(), timeout=30)
            except Exception as exc:  # noqa: BLE001
                print(f"uzilish: {type(exc).__name__}")
        print("tugadi")


def cmd_kinds() -> int:
    """Bazadagi xabar turlari statistikasi (matn yo'q): kitob qanday topshirilayotganini ko'rish uchun."""
    import sqlite3
    db = sqlite3.connect(DB_PATH)
    print("kun | tur | usul | vazifa | soni | odam")
    for row in db.execute("SELECT day, kind, method, COALESCE(task,'-'), COUNT(*), COUNT(DISTINCT user_id) "
                          "FROM submissions GROUP BY 1,2,3,4 ORDER BY 1,2,3,4"):
        print(" | ".join(map(str, row)))
    print("kun | amal | soni")
    for row in db.execute("SELECT day, kind, COUNT(*) FROM actions GROUP BY 1,2 ORDER BY 1,2"):
        print(" | ".join(map(str, row)))
    return 0


async def cmd_style(limit: int) -> int:
    """Doktorning ishtirokchilarga o'zi yozgan oxirgi matnlari — xabar uslubini o'rganish uchun."""
    cfg = load_config()
    client = await tg.connect(clone=True)
    try:
        store = Store(DB_PATH)
        mon = Monitor(cfg, client, store, PhotoChecker(False, cfg.ai_model))
        users = await mon.refresh_participants()
        for user in users:
            shown = 0
            async for msg in client.iter_messages(user, limit=200):
                if msg.out and (msg.message or "").strip() and not msg.fwd_from:
                    text = msg.message.strip().replace("\n", " / ")
                    print(f"[{tg.display_name(user)} | {msg.date:%Y-%m-%d}] {text[:400]}")
                    shown += 1
                    if shown >= limit:
                        break
        store.close()
        return 0
    finally:
        await client.disconnect()


async def cmd_discussion() -> int:
    """Doktor 2026-12-12 «Ҳа»: kanal izohlari uchun guruh, kanalga ulash, @jms_cardiologist_bot admin.
    Takror ishga tushsa, bor guruhni ishlatadi."""
    from telethon.tl.functions.channels import (CreateChannelRequest, EditAdminRequest, GetFullChannelRequest,
                                                InviteToChannelRequest, SetDiscussionGroupRequest)
    from telethon.tl.types import ChatAdminRights
    client = await tg.connect(clone=False)
    try:
        channel = await client.get_entity("mashhurkardiolog_ai")
        full = await client(GetFullChannelRequest(channel))
        linked = full.full_chat.linked_chat_id
        if linked:
            group = await client.get_entity(linked)
            print(f"Guruh allaqachon ulangan: {group.title} (id {group.id})")
        else:
            res = await client(CreateChannelRequest(title="Mashhur Kardiolog AI — izohlar",
                                                    about="Kanal izohlari", megagroup=True))
            group = res.chats[0]
            await client(SetDiscussionGroupRequest(broadcast=channel, group=group))
            print(f"✅ Guruh ochildi va kanalga ulandi: id {group.id}")
        bot = await client.get_entity("jms_cardiologist_bot")
        try:
            await client(InviteToChannelRequest(group, [bot]))
        except Exception as exc:  # noqa: BLE001
            print(f"(botni qo'shish: {exc.__class__.__name__} — admin qilib ko'ramiz)")
        await client(EditAdminRequest(group, bot, ChatAdminRights(delete_messages=True, pin_messages=True), rank=""))
        print(f"✅ @jms_cardiologist_bot admin: xabar o'chirish + qadash. Guruh id: {group.id} (-100{group.id})")
        return 0
    finally:
        await client.disconnect()


def cmd_gemini_pubkey() -> int:
    """Gemini kalitini shifrlab kiritish uchun RSA kalit juftligi (yopiq qismi faqat keshda)."""
    import subprocess
    key = DATA_DIR / "gem.key"
    if not key.exists():
        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                        "-out", str(key)], check=True, capture_output=True)
        key.chmod(0o600)
    pub = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"], check=True,
                         capture_output=True, text=True).stdout
    print("GEMPUB-BEGIN"); print(pub.strip()); print("GEMPUB-END")
    return 0


def cmd_gemini_set(enc: str) -> int:
    """control.txt dagi shifrlangan kalitni ochib secrets.json ga yozadi (kalit logga chiqmaydi)."""
    import base64
    import subprocess
    from bot.config import load_secrets, save_secrets
    out = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", str(DATA_DIR / "gem.key"),
                          "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                         input=base64.b64decode(enc), check=True, capture_output=True).stdout.decode().strip()
    sec = load_secrets()
    if out.startswith("card:"):  # jarima kartasi (doktor 2026-12-13) — git'da emas
        sec["fine_card"] = out[5:].strip()
        save_secrets(sec)
        print("✅ Karta raqami saqlandi")
        return 0
    if not out.startswith("AIza"):
        print("❌ Kalit noto'g'ri ochildi")
        return 1
    sec["gemini_key"] = out
    save_secrets(sec)
    print("✅ Gemini kaliti saqlandi")
    return 0


async def cmd_monthly_test() -> int:
    """Oylik so'rov xabarining sinov nusxasi — FAQAT doktorning «Избранное»siga (ishtirokchilarga emas)."""
    from bot.monthly import ASK_TEXT
    client = await tg.connect(clone=False)
    try:
        await client.send_message("me", "🧪 SINOV — har oyning 1-kuni ishtirokchilarga shu xabar boradi "
                                        "(ism har biriga o'zgacha):\n\n" + ASK_TEXT.format(ism="Баходир ака"))
        print("✅ Sinov nusxasi Saved Messages ga yuborildi")
        return 0
    finally:
        await client.disconnect()


async def cmd_month_list(ym: str) -> int:
    """Doktor so'rovi: oy bo'yicha pul to'lagan bemorlar ro'yxati — faqat «Избранное»ga. Logga faqat sonlar."""
    from bot import reconcile
    diag_only = ym.endswith(":diag")
    y, m = (int(x) for x in ym.split(":")[0].split("-"))
    client = await tg.connect(clone=True)
    try:
        text, c = await reconcile.month_list(client, y, m, diag_only)
        if diag_only:
            print("diag:", json.dumps(c))
            return 0
        for part in tg.split_text(text):
            await tg.send(client, "me", part)
        print("✅ ro'yxat «Избранное»ga yuborildi:", json.dumps(c))
        return 0
    finally:
        await client.disconnect()


async def cmd_book_find() -> int:
    """Faqat o'qish: kitob havolasini qidirish."""
    from bot import booklink
    from bot.config import load_config
    cfg = load_config()
    client = await tg.connect(clone=False)
    try:
        folder = await tg.find_folder(client, cfg.folder)
        await booklink.describe(client, folder)
        return 0
    finally:
        await client.disconnect()


async def cmd_qa_list() -> int:
    """Faqat ro'yxat (doktor 2026-12-23 «menga shu chatga chiqar»): savollar shabloni kimga kerak.
    Faqat ismlar chiqadi, chat matni emas. Ro'yxat «Избранное»ga ham qayta yuboriladi. Ishtirokchilarga hech narsa."""
    from bot import onboard, pause
    cfg = load_config()
    client = await tg.connect(clone=True)
    store = Store(DB_PATH)
    try:
        mon = Monitor(cfg, client, store, PhotoChecker(False, cfg.ai_model))
        await mon.refresh_participants()
        today = cfg.today()
        names = []
        for p in store.participants(active_only=True):
            user = mon.users.get(p["user_id"])
            if user is None or pause.is_paused(p, today):
                continue
            if (await onboard.needs(mon, user))["qa"]:
                names.append(p["name"])
        print(f"QALIST-BEGIN {len(names)} / {len(mon.users)}")
        for i, n in enumerate(names, 1):
            print(f"{i}. {n}")
        print("QALIST-END")
        text = ("📝 Саволлар шаблони — ҳали олмаганлар (" + str(len(names)) + " киши). Ҳеч кимга юборилмади:\n\n"
                + "\n".join(f"{i}. {n}" for i, n in enumerate(names, 1)))
        await tg.send(client, "me", text)
        return 0
    finally:
        store.close()
        await client.disconnect()


async def cmd_note(path: str) -> int:
    """challenge/docs/ dagi matnni doktorning «Избранное»siga yuborish (doktor so'rovi bilan)."""
    from pathlib import Path as _P
    f = (_P(__file__).resolve().parent / "docs" / _P(path).name)
    if not f.is_file():
        print(f"❌ topilmadi: {f.name}")
        return 1
    client = await tg.connect(clone=True)
    try:
        parts = tg.split_text(f.read_text(encoding="utf-8").strip())
        for part in parts:
            await tg.send(client, "me", part)
        print(f"✅ «Избранное»ga yuborildi: {f.name} ({len(parts)} ta xabar)")
        return 0
    finally:
        await client.disconnect()


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    (DATA_DIR / "logs").mkdir(parents=True, exist_ok=True)
    import datetime as _dt
    for old in sorted((DATA_DIR / "logs").glob("*.log"))[:-10]:
        old.unlink(missing_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        filename=str(DATA_DIR / "logs" / f"{_dt.date.today().isoformat()}.log"), encoding="utf-8")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(prog="gh_run.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare")
    s = sub.add_parser("login-code")
    s.add_argument("phone")
    s = sub.add_parser("login-finish")
    s.add_argument("code")
    sub.add_parser("kinds")
    sub.add_parser("discussion")
    sub.add_parser("monthly-test")
    sub.add_parser("book-find")
    s = sub.add_parser("month-list")
    s.add_argument("ym")
    sub.add_parser("qa-list")
    s = sub.add_parser("note")
    s.add_argument("path")
    sub.add_parser("gemini-pubkey")
    s = sub.add_parser("gemini-set")
    s.add_argument("enc")
    s = sub.add_parser("style")
    s.add_argument("--limit", type=int, default=6)
    s = sub.add_parser("once")
    s.add_argument("--seconds", type=int, default=60)
    a = p.parse_args()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if a.cmd == "prepare":
        return cmd_prepare()
    if a.cmd == "login-code":
        return asyncio.run(cmd_login_code(a.phone))
    if a.cmd == "login-finish":
        return asyncio.run(cmd_login_finish(a.code))
    if a.cmd == "gemini-pubkey":
        return cmd_gemini_pubkey()
    if a.cmd == "gemini-set":
        return cmd_gemini_set(a.enc)
    if a.cmd == "monthly-test":
        return asyncio.run(cmd_monthly_test())
    if a.cmd == "discussion":
        return asyncio.run(cmd_discussion())
    if a.cmd == "note":
        return asyncio.run(cmd_note(a.path))
    if a.cmd == "qa-list":
        return asyncio.run(cmd_qa_list())
    if a.cmd == "month-list":
        return asyncio.run(cmd_month_list(a.ym))
    if a.cmd == "book-find":
        return asyncio.run(cmd_book_find())
    if a.cmd == "kinds":
        return cmd_kinds()
    if a.cmd == "style":
        return asyncio.run(cmd_style(a.limit))
    return asyncio.run(cmd_once(a.seconds))


if __name__ == "__main__":
    sys.exit(main())
