"""Challenge nazoratchisi — Telegram akkauntingiz orqali ishtirokchilarni kuzatadi.

Buyruqlar (shu papkada, PowerShell yoki cmd oynasida):
  python challenge.py login                Telegramga kirish (bir marta)
  python challenge.py folders              Telegram papkalari va ulardagi chatlar
  python challenge.py status [--date D]    Holat jadvali (hech kimga yozmaydi)
  python challenge.py report [--date D] [--send]   Hisobot: ko'rish / yuborish
  python challenge.py remind [--level N] [--send]  Eslatma: ko'rish / yuborish
  python challenge.py run                  Doimiy nazorat (start.bat shuni ishlatadi)
  python challenge.py chat NOM [--limit N] Ishtirokchi bilan oxirgi yozishmalar
  python challenge.py send NOM "matn" --yes  Bitta odamga xabar yuborish
  python challenge.py bot                  Kardiolog uchun boshqaruv botini ulash (token kiritish)
  python challenge.py selftest             Telegramsiz ichki sinov
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import re
import socket
import sys
from datetime import date, timedelta
from logging.handlers import RotatingFileHandler

from telethon import types

from bot import tg
from bot.ai import PhotoChecker
from bot.config import DB_PATH, LOG_DIR, SESSION_PATH, ConfigError, load_config, load_secrets, save_secrets
from bot.service import Monitor, run_forever
from bot.status import reminder_text, report_text, status_table
from bot.store import Store

LOCK_PORT = 47831


def setup_logging(verbose: bool) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(LOG_DIR / "bot.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO if verbose else logging.WARNING)
    ch.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
    root.addHandler(ch)
    for name in ("telethon", "httpx", "httpx2", "anthropic"):
        logging.getLogger(name).setLevel(logging.WARNING)


def acquire_lock() -> socket.socket | None:
    """Dastur ikki marta ishga tushib, xabarlarni ikki baravar yubormasligi uchun."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
        sock.listen(1)
    except OSError:
        sock.close()
        return None
    return sock


def parse_day(cfg, value: str | None) -> date:
    if not value or value in ("bugun", "today"):
        return cfg.today()
    if value in ("kecha", "yesterday"):
        return cfg.today() - timedelta(days=1)
    return date.fromisoformat(value)


# ---------------- login ----------------
LOGIN_HELP = """
==============================================================
  TELEGRAMGA ULASH (bir marta qilinadi)
==============================================================
Kerak bo'ladi:
  - api_id va api_hash (my.telegram.org saytidan, QOLLANMA.md 1-qadam)
  - telefon raqamingiz
  - Telegram ilovangizga keladigan kod
  - ikki bosqichli parol (agar qo'yilgan bo'lsa)

Bu ma'lumotlar faqat shu kompyuterda (data papkasida) saqlanadi.
Ularni hech kimga, chatga ham yubormang — faqat shu oynaga yozing.
"""


async def cmd_login() -> int:
    from telethon import errors as tgerr

    print(LOGIN_HELP)
    sec = load_secrets()
    if sec.get("api_id") and sec.get("api_hash"):
        ans = input(f"Saqlangan api_id={sec['api_id']} ishlatilsinmi? [Enter = ha, n = yangisini kiritish]: ")
        if ans.strip().lower().startswith("n"):
            sec = {}
    if not (sec.get("api_id") and sec.get("api_hash")):
        while True:
            api_id = input("1) api_id (faqat raqam): ").strip()
            if api_id.isdigit():
                break
            print("   api_id faqat raqamlardan iborat. Qayta kiriting.")
        while True:
            api_hash = input("2) api_hash (32 ta belgi): ").strip()
            if re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
                break
            print("   api_hash 32 ta belgidan (0-9, a-f) iborat. Qayta kiriting.")
        sec.update(api_id=int(api_id), api_hash=api_hash.lower())
        save_secrets(sec)

    client = tg.new_client(str(SESSION_PATH), int(sec["api_id"]), sec["api_hash"])
    try:
        await client.start(
            phone=lambda: input("3) Telefon raqamingiz (masalan +998901234567): ").strip(),
            code_callback=lambda: input("4) Telegram ilovangizga kelgan kod: ").strip(),
            password=lambda: getpass.getpass("5) Ikki bosqichli parol (yozganingiz ko'rinmaydi): "),
        )
    except tgerr.ApiIdInvalidError:
        save_secrets({})
        print("❌ api_id yoki api_hash noto'g'ri. login.bat ni qayta ishga tushirib, to'g'risini kiriting.")
        return 3
    except tgerr.PhoneNumberInvalidError:
        print("❌ Telefon raqam noto'g'ri. Masalan: +998901234567")
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"❌ Kirib bo'lmadi: {exc}")
        return 3

    try:
        me = await client.get_me()
        print(f"\n✅ Telegramga ulandi: {tg.display_name(me)}" + (f" (@{me.username})" if me.username else ""))
        folders = await tg.list_folders(client)
        if folders:
            print("Papkalaringiz: " + ", ".join(f"«{tg.folder_title(f)}»" for f in folders))
        else:
            print("Telegramda papka (folder) topilmadi.")
    finally:
        await client.disconnect()
    print("\nTayyor. Endi Claude'ga \"login bo'ldi\" deb yozing.")
    return 0


# ---------------- boshqaruv boti ----------------
BOT_HELP = """
==============================================================
  KARDIOLOG UCHUN BOSHQARUV BOTINI ULASH (bir marta qilinadi)
==============================================================
1. Telegramda @BotFather ni oching va /newbot deb yozing.
2. Botga nom bering, masalan:  Challenge boshqaruv
3. Bot username'ini yozing — oxiri "bot" bilan tugashi kerak,
   masalan:  kardio_challenge_bot
4. BotFather bergan tokenni (123456789:AAH... ko'rinishida) nusxalang
   va pastga joylang (sichqonchaning o'ng tugmasi yoki Ctrl+V).
   Token ekranda ko'rinmaydi — bu normal. Keyin Enter bosing.

Tokenni hech kimga, chatga ham yubormang — u faqat shu kompyuterda saqlanadi.
"""


async def cmd_bot() -> int:
    from telethon import errors as tgerr
    from telethon.sessions import StringSession

    print(BOT_HELP)
    sec = load_secrets()
    if not (sec.get("api_id") and sec.get("api_hash")):
        print("❌ Avval login.bat orqali Telegramga kiring.")
        return 3
    for _ in range(3):
        token = getpass.getpass("Bot tokeni: ").strip()
        if re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{30,}", token):
            break
        print("   Token 123456789:AAH... ko'rinishida bo'lishi kerak. Qayta joylang.")
    else:
        return 3
    # Tokenni tekshirish: vaqtinchalik sessiya bilan botga ulanib ko'ramiz
    client = tg.new_client(StringSession(), int(sec["api_id"]), sec["api_hash"], receive_updates=False)
    try:
        await client.start(bot_token=token)
        me = await client.get_me()
    except (tgerr.AccessTokenInvalidError, tgerr.AccessTokenExpiredError):
        print("❌ Token noto'g'ri yoki eskirgan. @BotFather da /token buyrug'i bilan yangisini oling.")
        return 3
    except Exception as exc:  # noqa: BLE001
        print(f"❌ Botga ulanib bo'lmadi: {exc}")
        return 3
    finally:
        if client.is_connected():
            await client.disconnect()
    sec["bot_token"] = token
    save_secrets(sec)
    print(f"\n✅ Bot ulandi: @{me.username}")
    print("Endi Claude'ga «bot ulandi» deb yozing — u dasturni qayta ishga tushiradi.")
    print(f"Kardiolog Telegramda @{me.username} ni ochib, «Start» tugmasini bosishi kerak.")
    return 0


# ---------------- yordamchi ----------------
async def open_monitor(cfg) -> Monitor:
    client = await tg.connect(clone=True)
    store = Store(DB_PATH)
    mon = Monitor(cfg, client, store, PhotoChecker(cfg.ai_enabled, cfg.ai_model))
    try:
        await mon.refresh_participants()
    except Exception:
        store.close()
        await client.disconnect()
        raise
    mon.initialized = True
    return mon


async def close_monitor(mon: Monitor) -> None:
    mon.store.close()
    await mon.client.disconnect()


async def find_person(mon: Monitor, who: str):
    want = who.strip().lstrip("@").lower()
    users = list(mon.users.values())
    found = [u for u in users if want in {(u.username or "").lower(), str(u.id), (u.phone or "").lstrip("+")}]
    if not found:
        found = [u for u in users if want in tg.display_name(u).lower()]
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise SystemExit("Bir nechta odam mos keldi: " + ", ".join(tg.display_name(u) for u in found))
    try:
        return await mon.client.get_entity(who.strip())
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"«{who}» topilmadi ({exc})") from exc


def describe(msg) -> str:
    if msg.video_note is not None:
        return "[dumaloq video] "
    if msg.gif is not None:
        return "[gif] "
    if msg.video is not None:
        return "[video] "
    if msg.photo is not None and isinstance(msg.media, types.MessageMediaPhoto):
        return "[rasm] "
    if msg.voice is not None:
        return "[ovozli xabar] "
    if msg.sticker is not None:
        return "[stiker] "
    if msg.document is not None:
        return "[fayl] "
    if isinstance(msg, types.MessageService):
        return f"[{type(msg.action).__name__}] "
    return ""


# ---------------- buyruqlar ----------------
async def cmd_folders(cfg, args) -> int:
    client = await tg.connect(clone=True)
    try:
        folders = await tg.list_folders(client)
        if not folders:
            print("Telegramda papka (folder) yo'q.")
            return 0
        for f in folders:
            title = tg.folder_title(f)
            users = await tg.folder_users(client, f, [])
            others = sum(1 for p in list(f.pinned_peers) + list(f.include_peers)
                         if not isinstance(p, types.InputPeerUser))
            mark = "   <-- config.toml dagi papka" if tg.norm_name(title) == tg.norm_name(cfg.folder) else ""
            print(f"\n«{title}» — {len(users)} ta shaxsiy chat"
                  + (f", {others} ta guruh/kanal" if others else "") + mark)
            for u in users:
                print(f"    • {tg.display_name(u)}" + (f" (@{u.username})" if u.username else ""))
    finally:
        await client.disconnect()
    return 0


async def cmd_status(cfg, args) -> int:
    day = parse_day(cfg, args.date)
    mon = await open_monitor(cfg)
    try:
        print(f"«{cfg.folder}»: {len(mon.users)} ishtirokchi. {day:%d.%m.%Y} xabarlari o'qilmoqda...")
        await mon.sync_day(day)
        print(status_table(cfg, day, mon.statuses(day)))
        print(f"Rejim: {cfg.mode.upper()} | AI tekshiruv: {mon.ai.status_text()}")
    finally:
        await close_monitor(mon)
    return 0


async def cmd_report(cfg, args) -> int:
    day = parse_day(cfg, args.date)
    mon = await open_monitor(cfg)
    try:
        await mon.sync_day(day)
        if args.send:
            await mon.send_report(day)
            mon.store.set_action(day.isoformat(), f"{cfg.mode}:report", 0, "qo'lda yuborildi")
            where = cfg.report_to if cfg.live else "Saved Messages (TEST)"
            print(f"✅ Hisobot yuborildi: {where}")
        else:
            print(report_text(cfg, day, mon.statuses(day), mon.store.fine_totals("live")))
            print("\n(Bu faqat ko'rinish. Yuborish uchun: python challenge.py report --send)")
    finally:
        await close_monitor(mon)
    return 0


async def cmd_remind(cfg, args) -> int:
    day = cfg.today()
    total = len(cfg.reminders)
    level = args.level if 1 <= args.level <= total else total
    mon = await open_monitor(cfg)
    try:
        await mon.sync_day(day)
        pending = [s for s in mon.statuses(day) if not s.complete]
        if args.send:
            n = await mon.send_reminders(day, level)
            print(f"✅ {n} kishiga {level}-eslatma yuborildi "
                  f"({'LIVE' if cfg.live else 'TEST — faqat Saved Messages ga'})")
        else:
            print(f"Vazifasi to'liq bo'lmagan: {len(pending)} kishi. {level}-eslatma namunasi:\n")
            for s in pending[:3]:
                print(f"----- {s.name} -----")
                print(reminder_text(cfg, s, level, total))
                print()
            if pending:
                print("Kimlarga boradi: " + ", ".join(s.name for s in pending))
            print("\n(Bu faqat ko'rinish. Yuborish uchun: python challenge.py remind --send)")
    finally:
        await close_monitor(mon)
    return 0


async def cmd_chat(cfg, args) -> int:
    mon = await open_monitor(cfg)
    try:
        user = await find_person(mon, args.who)
        msgs = [m async for m in mon.client.iter_messages(user, limit=args.limit)]
        print(f"— {tg.display_name(user)} bilan oxirgi {len(msgs)} xabar —")
        for m in reversed(msgs):
            when = m.date.astimezone(cfg.tz).strftime("%d.%m %H:%M")
            text = (getattr(m, "message", "") or "").replace("\n", " ")
            print(f"{when}  {'Siz' if m.out else 'U'}: {describe(m)}{text[:400]}")
    finally:
        await close_monitor(mon)
    return 0


async def cmd_send(cfg, args) -> int:
    mon = await open_monitor(cfg)
    try:
        user = await find_person(mon, args.who)
        print(f"Kimga: {tg.display_name(user)}\nMatn:\n{args.text}")
        if not args.yes:
            print("\nYuborilmadi. Tasdiqlash uchun oxiriga --yes qo'shing.")
            return 0
        sent = await tg.send(mon.client, user, args.text)
        print("✅ Yuborildi" if sent else "❌ Yetkazilmadi")
    finally:
        await close_monitor(mon)
    return 0


def cmd_run(cfg) -> int:
    lock = acquire_lock()
    if lock is None:
        print("❌ Dastur allaqachon boshqa oynada ishlab turibdi.")
        return 3
    try:
        return asyncio.run(run_forever(cfg))
    finally:
        lock.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="challenge.py", description="Challenge nazoratchisi")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="Telegramga kirish")
    sub.add_parser("folders", help="Papkalar ro'yxati")
    s = sub.add_parser("status", help="Holat jadvali")
    s.add_argument("--date", help="YYYY-MM-DD, 'bugun' yoki 'kecha'")
    s = sub.add_parser("report", help="Kunlik hisobot")
    s.add_argument("--date")
    s.add_argument("--send", action="store_true")
    s = sub.add_parser("remind", help="Eslatmalar")
    s.add_argument("--level", type=int, default=0)
    s.add_argument("--send", action="store_true")
    sub.add_parser("run", help="Doimiy nazorat")
    s = sub.add_parser("chat", help="Yozishmani ko'rish")
    s.add_argument("who")
    s.add_argument("--limit", type=int, default=20)
    s = sub.add_parser("send", help="Bitta odamga xabar")
    s.add_argument("who")
    s.add_argument("text")
    s.add_argument("--yes", action="store_true")
    sub.add_parser("bot", help="Boshqaruv botini ulash")
    sub.add_parser("selftest", help="Ichki sinov")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    args = build_parser().parse_args(argv)
    if args.cmd != "selftest":  # sinovning soxta yozuvlari haqiqiy logni chalkashtirmasin
        setup_logging(verbose=args.cmd == "run")
    try:
        if args.cmd == "login":
            return asyncio.run(cmd_login())
        if args.cmd == "bot":
            return asyncio.run(cmd_bot())
        if args.cmd == "selftest":
            from bot.selftest import run_selftest
            return run_selftest()
        cfg = load_config()
        if args.cmd == "run":
            return cmd_run(cfg)
        handler = {"folders": cmd_folders, "status": cmd_status, "report": cmd_report,
                   "remind": cmd_remind, "chat": cmd_chat, "send": cmd_send}[args.cmd]
        return asyncio.run(handler(cfg, args)) or 0
    except ConfigError as exc:
        print(f"❌ Sozlamalarda xato: {exc}")
        return 3
    except (tg.NotLoggedIn, tg.FolderError) as exc:
        print(f"❌ {exc}")
        return 3
    except KeyboardInterrupt:
        print("\nTo'xtatildi.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
