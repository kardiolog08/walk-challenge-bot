"""Kardiolog uchun boshqaruv boti (@BotFather orqali ochilgan alohida bot).

Bot bilan faqat adminlar va asosiy akkaunt ishlaydi. Admin ikki yo'l bilan qo'shiladi:
config.toml -> [bot] admins, approvers yoki botning o'zida — yangi odam /start yozadi, tasdiqlovchiga
«🔐 Botga kirish so'rovi» keladi va u «👤 Admin» yoki «👩‍⚕️ Doktor» ni bosadi (/adminlar — ro'yxat).
  • har bir eslatmadan oldin bot kimga, qanday matn ketishini ko'rsatadi; ishtirokchilarga faqat
    doktor «✅ Ha» bosgandan keyin yuboriladi ([bot] approve = true). Javob bo'lmasa — hech narsa ketmaydi;
  • avtomatik «qabul qilindi» javoblari ham doktor bir marta ruxsat bergandan keyingina (/javoblar);
  • botga yuborilgan xabar (matn, rasm, video, ovozli xabar, fayl, albom) «✅ Ha» bosilgach
    har bir ishtirokchining shaxsiy chatiga ASOSIY AKKAUNTDAN yuboriladi. Doktor bo'lmagan admin yozsa,
    xabar avval doktorga ko'rsatiladi va faqat doktor «✅ Ha» desa tarqatiladi;
  • /holat, /hisobot, /kecha — hisobotlar; kunlik va ertalabki hisobotlar ham shu botga keladi;
  • /ismlar, /ism — murojaat shakli («Баходир ака», «Dilnoza opa»).
Doktor (tasdiqlovchi) hali belgilanmagan bo'lsa, istalgan admin tasdiqlay oladi.
Ishtirokchilar bot bilan ishlamaydi va bot ularga yozmaydi.
"""
from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import secrets
import time as _time
from dataclasses import dataclass, field
from datetime import date, timedelta

from telethon import Button, events, functions, types

from . import tg
from .service import PANEL_USERS_KEY, BroadcastResult, Outgoing
from .status import DayStatus, ack_text, inline, reminder_text, status_brief

log = logging.getLogger("panel")

DRAFT_TTL = 2 * 3600       # tasdiqlanmagan xabar 2 soatdan keyin eskiradi
ASK_TTL = 12 * 3600        # doktorga tasdiqlashga yuborilgan xabar 12 soat kutadi
ACCESS_RETRY = 6 * 3600    # javobsiz qolgan kirish so'rovi 6 soatdan keyin qayta yuboriladi
ACCESS_BLOCK = 24 * 3600   # rad etilgan odam 24 soat qayta so'ray olmaydi
PROGRESS_EVERY = 5         # har 5 kishidan keyin botdagi holat yangilanadi

COMMANDS = [
    ("holat", "Bugun kim hali topshirmagan"),
    ("hisobot", "Bugungi hisobot (+ Excel)"),
    ("kecha", "Kechagi hisobot (+ Excel)"),
    ("ishtirokchilar", "Ishtirokchilar ro'yxati"),
    ("ismlar", "Murojaat: ism + aka/opa"),
    ("javoblar", "Avtomatik «qabul qilindi» javoblari"),
    ("adminlar", "Botdan kim foydalanadi (ruxsatlar)"),
    ("bekor", "Yuborilmagan xabarlarni bekor qilish"),
    ("yordam", "Bot qanday ishlaydi"),
]

ROLE_ADMIN, ROLE_DOCTOR = "admin", "doktor"
ROLE_TITLE = {ROLE_ADMIN: "👤 Admin", ROLE_DOCTOR: "👩‍⚕️ Doktor (tasdiqlovchi)"}

# Bot profilida ko'rinadigan matnlar (botni ochganda, «Start» bosishdan oldin)
BOT_ABOUT = "Kardiolog challenge'ining boshqaruv paneli. Faqat doktor va tashkilotchilar uchun."
BOT_DESCRIPTION = (
    "🩺 Kardiolog challenge'ining boshqaruv paneli.\n\n"
    "• kunlik va ertalabki hisobotlar (+ Excel)\n"
    "• ishtirokchilarga eslatma — faqat doktor tasdiqlagach\n"
    "• hamma ishtirokchiga xabar — doktor ruxsati bilan\n\n"
    "Bot faqat doktor va tashkilotchilar uchun. «Start» ni bosing — tashkilotchi ruxsat bergach ishlaydi."
)

REQUEST_STATE_ANSWER = {
    "approved": "Bu eslatma allaqachon tasdiqlangan — yuborilmoqda.",
    "done": "Bu eslatma allaqachon yuborilgan.",
    "rejected": "Bu eslatma rad etilgan — yuborilmaydi.",
    "expired": "Bu so'rovning muddati o'tgan — eslatma yuborilmadi.",
    "failed": "Bu eslatmani yuborishda xato bo'lgan.",
}


def message_kind(msg) -> str | None:
    """Tarqatish mumkin bo'lgan xabar turi. None — tarqatilmaydi (stiker, so'rovnoma, joylashuv va h.k.)."""
    media = msg.media
    if media is None or isinstance(media, types.MessageMediaWebPage):
        return "matn" if (msg.message or "").strip() else None
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        return "rasm"
    if isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document):
        if msg.sticker is not None:
            return None
        if msg.video_note is not None:
            return "dumaloq video"
        if msg.voice is not None:
            return "ovozli xabar"
        if msg.gif is not None:
            return "gif"
        if msg.video is not None:
            return "video"
        if msg.audio is not None:
            return "audio"
        return "fayl"
    return None


def describe(messages) -> str:
    kinds = [message_kind(m) or "?" for m in messages]
    if len(messages) > 1:
        return f"albom ({len(messages)} ta: {', '.join(dict.fromkeys(kinds))})"
    has_text = bool((messages[0].message or "").strip())
    return kinds[0] + (" + izoh" if has_text and kinds[0] != "matn" else "")


@dataclass
class Draft:
    id: int
    nonce: str          # eski tugma yangi xabarni tasdiqlab yubormasligi uchun
    admin_id: int
    chat_id: int
    messages: list
    created: float = field(default_factory=_time.monotonic)
    state: str = "new"  # new | asked (doktor tasdig'ini kutmoqda) | sending | done
    prompt_id: int | None = None
    author: str = ""                          # kim yozgan
    asks: list = field(default_factory=list)  # doktorga yuborilgan savollar: [(chat, xabar id)]
    asked_at: float = 0.0
    by: str = ""                              # kim tasdiqlagan


class ControlBot:
    def __init__(self, cfg, mon, client, owner_id: int, owner_name: str = ""):
        self.cfg = cfg
        self.mon = mon
        self.client = client          # bot sifatida ulangan TelegramClient
        self.owner_id = owner_id      # asosiy akkaunt (ishtirokchilarga xabar shundan ketadi) — doim admin
        self.owner_name = owner_name
        self.me = None
        self.drafts: dict[int, Draft] = {}
        self.busy: Draft | None = None
        self.tasks: set[asyncio.Task] = set()
        self._ids = itertools.count(1)

    @property
    def username(self) -> str:
        return getattr(self.me, "username", "") or ""

    async def setup(self) -> None:
        self.me = await self.client.get_me()
        self.client.add_event_handler(self.on_message, events.NewMessage(incoming=True))
        self.client.add_event_handler(self.on_album, events.Album())
        self.client.add_event_handler(self.on_callback, events.CallbackQuery())
        await self.setup_profile()
        log.info("Boshqaruv boti tayyor: @%s", self.username)

    async def setup_profile(self) -> None:
        """Buyruqlar menyusi va bot haqidagi matn. Telegramga faqat o'zgarganda yuboriladi."""
        sig = json.dumps([COMMANDS, BOT_ABOUT, BOT_DESCRIPTION], ensure_ascii=False)
        digest = hashlib.sha1(sig.encode()).hexdigest()
        key = f"bot_profile:{self.me.id}"
        if self.mon.store.meta_get(key) == digest:
            return
        try:
            await self.client(functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeDefault(), lang_code="",
                commands=[types.BotCommand(command=c, description=d) for c, d in COMMANDS]))
            await self.client(functions.bots.SetBotInfoRequest(
                lang_code="", about=BOT_ABOUT, description=BOT_DESCRIPTION))
        except Exception as exc:  # noqa: BLE001
            log.warning("Bot menyusi va tavsifini o'rnatib bo'lmadi: %s", exc)
            return
        self.mon.store.meta_set(key, digest)
        log.info("Bot menyusi va tavsifi o'rnatildi")

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---------------- adminlar ----------------
    def _entries(self) -> list[str]:
        return list(self.cfg.bot_admins) + list(self.cfg.bot_approvers)

    @staticmethod
    def _pin_key(name: str) -> str:
        return f"bot_admin:{name.lower()}"

    def known_id(self, entry: str) -> int | None:
        """Admin yozuvi («@username» yoki ID) uchun ma'lum raqamli ID."""
        e = entry.strip().lstrip("@")
        if e.isdigit():
            return int(e)
        pinned = self.mon.store.meta_get(self._pin_key(e)) if e else None
        return int(pinned) if pinned else None

    def panel_users(self) -> dict[str, dict]:
        """Botning o'zida ruxsat berilganlar: {id: {name, role, by, at}} (config.toml dagilardan tashqari)."""
        try:
            data = json.loads(self.mon.store.meta_get(PANEL_USERS_KEY) or "{}")
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if str(k).isdigit() and isinstance(v, dict)}

    def _save_users(self, data: dict) -> None:
        self.mon.store.meta_set(PANEL_USERS_KEY, json.dumps(data, ensure_ascii=False))

    def admin_ids(self) -> set[int]:
        ids = {self.owner_id}
        for entry in self._entries():
            known = self.known_id(entry)
            if known is not None:
                ids.add(known)
        ids |= {int(k) for k in self.panel_users()}
        return ids

    def doctor_ids(self) -> set[int]:
        """Aniq belgilangan tasdiqlovchilar: config.toml dagi approvers + botda «Doktor» qilinganlar."""
        ids = {k for k in (self.known_id(e) for e in self.cfg.bot_approvers) if k is not None}
        ids |= {int(k) for k, v in self.panel_users().items() if v.get("role") == ROLE_DOCTOR}
        return ids

    def doctor_set(self) -> bool:
        return bool(self.cfg.bot_approvers) or any(
            v.get("role") == ROLE_DOCTOR for v in self.panel_users().values())

    def roles_summary(self) -> tuple[str, str]:
        """Oynada ko'rsatish uchun: (adminlar, tasdiqlovchilar)."""
        users = self.panel_users()
        admins = [v.get("name") or k for k, v in users.items()] + self._entries()
        doctors = ([v.get("name") or k for k, v in users.items() if v.get("role") == ROLE_DOCTOR]
                   + list(self.cfg.bot_approvers))
        return ", ".join(admins) or "hozircha faqat shu akkaunt", ", ".join(doctors) or "istalgan admin"

    def is_admin(self, user) -> bool:
        if user is None or getattr(user, "bot", False):
            return False
        if user.id in self.admin_ids():
            return True
        names = {(user.username or "").lower()}
        names |= {(u.username or "").lower() for u in (getattr(user, "usernames", None) or [])}
        names.discard("")
        for entry in self._entries():
            e = entry.strip().lstrip("@").lower()
            if e and not e.isdigit() and e in names and self.mon.store.meta_get(self._pin_key(e)) is None:
                # Birinchi yozganda raqamli ID eslab qolinadi: username keyin boshqa odamga o'tsa ham u kira olmaydi
                self.mon.store.meta_set(self._pin_key(e), str(user.id))
                log.info("Bot admini tasdiqlandi: @%s (id %s)", e, user.id)
                return True
        return False

    def approver_ids(self) -> set[int]:
        """Eslatma, xabar va ruxsatlarni kim tasdiqlay oladi: doktor(lar); hech kim belgilanmagan bo'lsa — barcha adminlar."""
        if not self.doctor_set():
            return self.admin_ids()
        return self.doctor_ids()

    def is_approver(self, user) -> bool:
        return self.is_admin(user) and user.id in self.approver_ids()

    def needs_doctor(self, user) -> bool:
        """Bu admin yozgan xabar tarqatilishidan oldin doktor tasdig'i kerakmi."""
        return self.cfg.approve and not self.is_approver(user)

    def _chats_key(self) -> str:
        return f"bot_chats:{self.me.id}" if self.me is not None else "bot_chats"

    def chats(self) -> dict[str, str]:
        """Shu botda Start bosgan adminlar: {id: ism}."""
        try:
            data = json.loads(self.mon.store.meta_get(self._chats_key()) or "{}")
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {}

    def remember(self, user) -> None:
        chats = self.chats()
        name = tg.display_name(user)
        if chats.get(str(user.id)) != name:
            chats[str(user.id)] = name
            self.mon.store.meta_set(self._chats_key(), json.dumps(chats, ensure_ascii=False))

    def report_chats(self) -> list[int]:
        """Hisobotlar boradigan chatlar: botda Start bosgan, hozir ham admin bo'lganlar."""
        admins = self.admin_ids()
        return [int(k) for k in self.chats() if int(k) in admins]

    def approver_chats(self) -> list[int]:
        allowed = self.approver_ids()
        return [c for c in self.report_chats() if c in allowed]

    def acct(self, chat) -> str:
        """Ishtirokchilarga xabar qaysi akkauntdan ketishi — o'qiydigan odamga qarab."""
        if chat == self.owner_id:
            return "sizning akkauntingizdan"
        return f"«{self.owner_name}» akkauntidan" if self.owner_name else "asosiy akkauntdan"

    # ---------------- yuborish ----------------
    async def say(self, chat, text: str, buttons=None, reply_to=None):
        parts = tg.split_text(text) or ["—"]
        sent = None
        for i, part in enumerate(parts):
            sent = await self.client.send_message(
                chat, part, buttons=buttons if i == len(parts) - 1 else None,
                reply_to=reply_to if i == 0 else None, parse_mode=None, link_preview=False)
        return sent

    async def _edit(self, chat, msg_id, text: str) -> None:
        if msg_id is None:
            return
        try:
            await self.client.edit_message(chat, msg_id, text, parse_mode=None, link_preview=False)
        except Exception as exc:  # noqa: BLE001 — masalan, matn o'zgarmagan bo'lsa
            log.debug("Bot xabarini tahrirlab bo'lmadi: %s", exc)

    async def notify(self, text: str, chats=None) -> None:
        """Adminlarga qisqa xabar (xato bo'lsa ham boshqalarga yuboriladi)."""
        for chat in (self.report_chats() if chats is None else chats):
            try:
                await self.say(chat, text)
            except Exception:  # noqa: BLE001
                log.exception("Botdan xabar yuborib bo'lmadi (%s)", chat)

    # ---------------- kiruvchi xabarlar ----------------
    async def on_message(self, event) -> None:
        try:
            if not event.is_private or event.message.grouped_id:
                return  # albomni on_album bitta qilib oladi
            await self.handle(await event.get_sender(), [event.message], event.chat_id)
        except Exception:  # noqa: BLE001
            log.exception("Bot xabarini qayta ishlashda xato")

    async def on_album(self, event) -> None:
        try:
            if not event.is_private:
                return
            await self.handle(await event.get_sender(), list(event.messages), event.chat_id)
        except Exception:  # noqa: BLE001
            log.exception("Bot albomini qayta ishlashda xato")

    async def handle(self, sender, messages: list, chat_id) -> None:
        if not self.is_admin(sender):
            log.warning("Botga begona odam yozdi: %s (id %s)",
                        tg.display_name(sender) if sender else "?", getattr(sender, "id", "?"))
            await self.request_access(sender, chat_id)
            return
        self.remember(sender)
        first = messages[0]
        text = (first.message or "").strip()
        if len(messages) == 1 and first.media is None and text.startswith("/"):
            await self.command(chat_id, sender, text)
            return
        await self.new_draft(chat_id, sender, messages)

    async def command(self, chat_id, sender, text: str) -> None:
        head, _, args = text.partition(" ")
        cmd = head[1:].split("@")[0].lower()
        args = args.strip()
        today = self.cfg.today()
        if cmd in ("start", "yordam", "help"):
            await self.say(chat_id, self.help_text(chat_id))
        elif cmd == "holat":
            await self.say(chat_id, status_brief(self.cfg, today, self.mon.statuses(today), self.cfg.now()))
        elif cmd == "hisobot":
            await self.send_report(chat_id, today)
        elif cmd == "kecha":
            await self.send_report(chat_id, today - timedelta(days=1))
        elif cmd in ("ishtirokchilar", "royxat"):
            await self.say(chat_id, self.people_text())
        elif cmd == "ismlar":
            await self.say(chat_id, self.names_text())
        elif cmd == "ism":
            await self.set_name(chat_id, sender, args)
        elif cmd == "javoblar":
            if self.is_approver(sender):
                await self.say(chat_id, self.acks_text(chat_id), buttons=self.acks_buttons())
            else:
                await self.say(chat_id, self.acks_text(chat_id) + "\nO'zgartirishni faqat doktor qila oladi.")
        elif cmd == "adminlar":
            await self.say(chat_id, self.admins_text(),
                           buttons=self.admins_buttons() if self.is_approver(sender) else None)
        elif cmd == "bekor":
            gone = self.cancel_drafts(sender.id)
            for d in gone:
                for chat, msg_id in d.asks:
                    await self._edit(chat, msg_id, f"❌ {d.author or 'Admin'} xabarni bekor qildi — yuborilmaydi.")
            await self.say(chat_id, f"❌ {len(gone)} ta yuborilmagan xabar bekor qilindi." if gone
                           else "Bekor qilinadigan xabar yo'q.")
        else:
            await self.say(chat_id, "Bunday buyruq yo'q. Buyruqlar ro'yxati: /yordam")

    async def send_report(self, chat_id, day) -> None:
        await self.say(chat_id, "⏳ Hisobot tayyorlanmoqda...")
        await self.mon.sync_day(day)
        interim = day == self.cfg.today()
        text, excel = self.mon.report_parts(
            day, note="(oraliq hisobot — kun hali tugamagan)" if interim else "",
            suffix="_oraliq" if interim else "")
        await self.say(chat_id, text)
        if excel:
            await self.client.send_file(chat_id, str(excel), caption="📎 Batafsil jadval (Excel)")

    def people_text(self) -> str:
        ps = self.mon.store.participants()
        return "\n".join([f"👥 Ishtirokchilar: {len(ps)}"] + [f"{i}. {p['name']}" for i, p in enumerate(ps, 1)])

    def help_text(self, chat_id=None) -> str:
        times = ", ".join(r.strftime("%H:%M") for r in self.cfg.reminders)
        doctor = self.cfg.approve and chat_id is not None and chat_id not in self.approver_ids()
        if self.cfg.approve:
            ok = "Doktor «✅ Ha» bossagina" if doctor else "«✅ Ha» bosilsagina"
            remind = (f"🔔 Eslatmalar: har kuni {times} da vazifani to'liq topshirmaganlarga eslatma yuborishdan "
                      f"oldin kimga va qanday matn ketishini ko'rsataman. {ok} yuboraman, "
                      "javob bo'lmasa — hech kimga yubormayman.")
        else:
            remind = f"🔔 Eslatmalar: har kuni {times} da vazifani to'liq topshirmaganlarga o'zim yuboraman."
        people = f"ishtirokchiga (hozir {len(self.mon.users)} kishi) shaxsiy chatiga {self.acct(chat_id)} yuboriladi."
        lines = [
            "👋 Assalomu alaykum! Men — challenge yordamchisiman.",
            "",
            remind,
            "",
            "📣 Hamma ishtirokchiga xabar yuborish:",
            "shu yerga xabar yozing yoki rasm, video, ovozli xabar, fayl yuboring.",
        ]
        if doctor:
            lines += ["Xabar avval doktorga ko'rsatiladi. Doktor «✅ Ha» desa, u challenge'dagi har bir", people]
        else:
            lines += ["«Yuborilsinmi?» deb so'rayman. «✅ Ha» ni bossangiz, xabar challenge'dagi har bir", people]
        lines += [
            "",
            "🙋 Xabarlarda ism + aka/opa ishlatiladi: «Баходир ака», «Dilnoza opa» — /ismlar",
            "",
            "👥 Botga yangi odam (masalan, doktor) qo'shish: u botga /start yozsin — tasdiqlovchiga "
            "«🔐 Botga kirish so'rovi» keladi. Ro'yxat: /adminlar",
            "",
            "📊 Buyruqlar:",
        ]
        lines += [f"/{c} — {d}" for c, d in COMMANDS]
        auto = []
        if self.cfg.morning_report is not None:
            auto.append(f"har kuni {self.cfg.morning_report:%H:%M} da — kechagi kun yakuni")
        auto.append(f"{self.cfg.report_time:%H:%M} da — kunlik to'liq hisobot (+ Excel)")
        lines += ["", "⏰ Avtomatik hisobotlar: " + "; ".join(auto) + "."]
        if not self.cfg.live:
            lines += ["", "🧪 Hozir TEST rejimi: ishtirokchilarga hech narsa yuborilmaydi — hammasi sinov uchun."]
        return "\n".join(lines)

    # ---------------- murojaat (aka/opa) ----------------
    def names_text(self) -> str:
        ps = self.mon.store.participants()
        lines = [f"🙋 Murojaat shakllari ({len(ps)} kishi):"]
        for i, p in enumerate(ps, 1):
            flag = " ❓" if p["user_id"] in self.mon.unsure else ""
            lines.append(f"{i}. {p['name']} → {p['first_name'] or '—'}{flag}")
        unsure = sum(1 for p in ps if p["user_id"] in self.mon.unsure)
        lines.append("")
        if unsure:
            lines.append(f"❓ {unsure} kishining murojaati avtomatik aniq topilmadi — tekshirib qo'ying.")
        lines += ["To'g'rilash: /ism 5 Гулнора опа", "Avtomatikka qaytarish: /ism 5 -"]
        return "\n".join(lines)

    async def set_name(self, chat_id, sender, args: str) -> None:
        ps = self.mon.store.participants()
        num, _, text = args.partition(" ")
        text = " ".join(text.split())
        if not num.isdigit() or not 1 <= int(num) <= len(ps) or not text:
            await self.say(chat_id, "Masalan: /ism 5 Гулнора опа\nRaqamlar ro'yxati: /ismlar")
            return
        if len(text) > 40:
            await self.say(chat_id, "Juda uzun. Masalan: /ism 5 Гулнора опа")
            return
        p = ps[int(num) - 1]
        uid = p["user_id"]
        if text.lower() in ("-", "avto", "auto"):
            self.mon.store.meta_set(f"address:{uid}", "")
            user = self.mon.users.get(uid)
            clean = tg.clean_name(tg.raw_name(user)) if user is not None else p["name"]
            text, _ = self.mon.address_for(uid, clean)
        else:
            self.mon.store.meta_set(f"address:{uid}", text)
            self.mon.unsure.discard(uid)
        self.mon.store.set_first_name(uid, text)
        log.info("Murojaat o'zgartirildi: %s -> %s (%s)", p["name"], text, tg.display_name(sender))
        await self.say(chat_id, f"✅ {p['name']} → «{text}».\nXabarlar shunday boshlanadi: «Assalomu alaykum, {text}!»")

    # ---------------- botga kirish: so'rov, ruxsat, ro'yxat ----------------
    @staticmethod
    def _access_key(uid: int) -> str:
        return f"access:{uid}"

    def load_access(self, uid: int) -> dict | None:
        raw = self.mon.store.meta_get(self._access_key(uid))
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def save_access(self, uid: int, req: dict) -> None:
        self.mon.store.meta_set(self._access_key(uid), json.dumps(req, ensure_ascii=False))

    @staticmethod
    def who(user) -> str:
        """«Ism» (@username, ID 123) — kim ekanini aniq ko'rsatish uchun."""
        bits = [f"@{user.username}"] if getattr(user, "username", None) else []
        bits.append(f"ID {user.id}")
        return f"«{tg.display_name(user)}» ({', '.join(bits)})"

    def access_text(self, who: str) -> str:
        lines = [
            "🔐 BOTGA KIRISH SO'ROVI",
            f"{who} botdan foydalanmoqchi.",
            "",
            "👤 Admin — hisobotlar, eslatma rejalari va buyruqlar.",
            "👩‍⚕️ Doktor — bundan tashqari eslatma va xabarlarni tasdiqlaydi.",
        ]
        if self.doctor_set():
            lines.append("Ishtirokchilarga faqat doktor tasdiqlagan narsa ketadi.")
        else:
            lines.append("Doktor hali belgilanmagan — hozircha har bir admin tasdiqlay oladi. "
                         "Doktor belgilangach, faqat u tasdiqlaydi.")
        lines += ["", "Kimligini bilmasangiz — «❌ Rad etish»."]
        return "\n".join(lines)

    async def request_access(self, sender, chat_id) -> None:
        """Begona odam botga yozdi: tasdiqlovchidan ruxsat so'raladi. Ungacha u hech narsa qila olmaydi."""
        refuse = "Kechirasiz, bu bot faqat challenge tashkilotchilari uchun."
        if sender is None or getattr(sender, "bot", False):
            await self.say(chat_id, refuse)
            return
        now = _time.time()
        req = self.load_access(sender.id) or {}
        state, at = req.get("state"), float(req.get("at") or 0)
        if state == "rejected" and now - at < ACCESS_BLOCK:
            await self.say(chat_id, refuse)
            return
        if state == "asked" and now - at < ACCESS_RETRY:
            await self.say(chat_id, "⏳ So'rovingiz tashkilotchiga yuborilgan. Ruxsat berilsa, shu yerga xabar keladi.")
            return
        chats = self.approver_chats()
        if not chats:
            log.warning("Kirish so'rovini tasdiqlaydigan odam yo'q: %s", self.who(sender))
            await self.say(chat_id, refuse)
            return
        nonce = secrets.token_hex(4)
        req = {"state": "asked", "nonce": nonce, "at": now, "name": tg.display_name(sender),
               "who": self.who(sender), "chat": chat_id, "msgs": []}
        data = f"{sender.id}:{nonce}"
        buttons = [[Button.inline("👤 Admin", f"ac:a:{data}".encode()),
                    Button.inline("👩‍⚕️ Doktor", f"ac:d:{data}".encode())],
                   [Button.inline("❌ Rad etish", f"ac:n:{data}".encode())]]
        text = self.access_text(req["who"])
        for chat in chats:
            try:
                msg = await self.say(chat, text, buttons=buttons)
            except Exception:  # noqa: BLE001
                log.exception("Kirish so'rovini %s ga yuborib bo'lmadi", chat)
                continue
            req["msgs"].append([chat, msg.id])
        if not req["msgs"]:
            req["state"] = "failed"
        self.save_access(sender.id, req)
        if req["state"] == "failed":
            await self.say(chat_id, refuse)
            return
        log.info("Botga kirish so'rovi: %s", req["who"])
        await self.say(chat_id, "👋 Assalomu alaykum! Bu bot challenge tashkilotchilari uchun.\n"
                                "⏳ So'rovingiz tashkilotchiga yuborildi. Ruxsat berilsa, shu yerga xabar keladi.")

    async def on_access_button(self, event, parts: list[str]) -> None:
        if len(parts) != 4 or parts[1] not in ("a", "d", "n", "x") or not parts[2].isdigit():
            return
        _, action, sid, nonce = parts
        uid = int(sid)
        sender = await event.get_sender()
        if not self.is_approver(sender):
            await event.answer("Ruxsatlarni faqat doktor o'zgartira oladi.", alert=True)
            return
        if action == "x":
            await self.revoke(event, sender, uid)
            return
        req = self.load_access(uid)
        if req is None or req.get("nonce") != nonce:
            await event.answer("Bu so'rov eskirgan.", alert=True)
            return
        if req.get("state") != "asked":
            await event.answer("Bu so'rovga javob berilgan.", alert=True)
            return
        by = tg.display_name(sender)
        chat = req.get("chat") or uid
        if action == "n":
            req.update(state="rejected", at=_time.time(), by=by)
            self.save_access(uid, req)
            log.info("Kirish so'rovi rad etildi: %s (%s)", req.get("who"), by)
            await event.answer("Rad etildi")
            await self._set_prompts(req, f"❌ {req.get('who')} — ruxsat berilmadi ({by}).")
            await self.notify("Kechirasiz, ruxsat berilmadi.", chats=[chat])
            return
        role = ROLE_DOCTOR if action == "d" else ROLE_ADMIN
        self.grant(uid, req.get("name") or str(uid), role, by, chat)
        req.update(state="granted", role=role, by=by)
        self.save_access(uid, req)
        await event.answer("Ruxsat berildi")
        text = f"✅ {req.get('who')} — {ROLE_TITLE[role]} qilindi ({by})."
        if role == ROLE_DOCTOR:
            text += "\nEndi eslatma va xabarlarni faqat doktor tasdiqlaydi."
        await self._set_prompts(req, text)
        await self.notify(f"✅ Sizga ruxsat berildi: {ROLE_TITLE[role]}.\n\n" + self.help_text(chat), chats=[chat])
        await self.maybe_ask_acks()

    def grant(self, uid: int, name: str, role: str, by: str, chat=None) -> None:
        users = self.panel_users()
        users[str(uid)] = {"name": name, "role": role, "by": by, "at": self.cfg.now().strftime("%Y-%m-%d %H:%M")}
        self._save_users(users)
        chats = self.chats()  # u botga yozgan — hisobot va so'rovlar endi unga ham boradi
        chats[str(chat or uid)] = name
        self.mon.store.meta_set(self._chats_key(), json.dumps(chats, ensure_ascii=False))
        log.info("Botga ruxsat berildi: %s (id %s) — %s (%s)", name, uid, role, by)
        if role == ROLE_DOCTOR:
            self._acks_to_doctor()

    def _acks_to_doctor(self) -> None:
        """Avtomatik javoblar haqidagi qarorni doktor o'zi qilmagan bo'lsa — endi doktordan qayta so'raladi."""
        store = self.mon.store
        if store.meta_get("acks_policy") is None:
            return
        by = store.meta_get("acks_policy_by") or ""
        if by.isdigit() and int(by) in self.approver_ids():
            return
        store.meta_del("acks_policy")
        store.meta_del("acks_policy_by")
        if self.me is not None:
            for chat in self.approver_chats():
                store.meta_del(f"acks_asked:{self.me.id}:{chat}")
        log.info("Avtomatik javoblar haqidagi qaror doktorga qaytarildi")

    async def revoke(self, event, sender, uid: int) -> None:
        users = self.panel_users()
        entry = users.pop(str(uid), None)
        if entry is None:
            await event.answer("Bu odam ro'yxatda yo'q.", alert=True)
            return
        self._save_users(users)
        by = tg.display_name(sender)
        log.info("Botdan ruxsat olib tashlandi: %s (id %s) (%s)", entry.get("name"), uid, by)
        await event.answer("Olib tashlandi")
        await event.edit(self.admins_text(), buttons=self.admins_buttons())
        if uid != sender.id:
            await self.notify("Botdagi ruxsatingiz olib tashlandi.", chats=[uid])

    def admins_text(self) -> str:
        users = self.panel_users()
        lines = ["👥 BOTDAN FOYDALANUVCHILAR", "",
                 f"🔑 «{self.owner_name or 'Asosiy akkaunt'}» — asosiy akkaunt: ishtirokchilarga xabarlar shundan "
                 "ketadi (doim admin)."]
        for k, v in users.items():
            role = v.get("role") if v.get("role") in ROLE_TITLE else ROLE_ADMIN
            lines.append(f"{ROLE_TITLE[role]}: {v.get('name') or k} (ruxsat bergan: {v.get('by') or '—'}, "
                         f"{v.get('at') or '—'})")
        for entry in self.cfg.bot_admins:
            lines.append(f"👤 Admin: {entry} (config.toml)")
        for entry in self.cfg.bot_approvers:
            note = "" if self.known_id(entry) is not None else ", hali botga yozmagan"
            lines.append(f"👩‍⚕️ Doktor (tasdiqlovchi): {entry} (config.toml{note})")
        lines.append("")
        if self.doctor_set():
            lines.append("✅ Eslatma va xabarlarni faqat doktor tasdiqlaydi.")
        else:
            lines.append("ℹ️ Doktor hali belgilanmagan — hozircha har bir admin tasdiqlay oladi.")
        lines.append("Yangi odam qo'shish: u botga /start yozsin — tasdiqlovchiga «🔐 Botga kirish so'rovi» keladi.")
        return "\n".join(lines)

    def admins_buttons(self):
        rows = [[Button.inline(f"❌ {(v.get('name') or k)[:24]} — olib tashlash", f"ac:x:{k}:-".encode())]
                for k, v in self.panel_users().items()]
        return rows or None

    # ---------------- avtomatik javoblar ----------------
    def acks_state(self) -> str | None:
        return self.mon.store.meta_get("acks_policy")

    def _ack_samples(self) -> tuple[str, str]:
        required = self.cfg.required_for(self.cfg.today())
        ps = self.mon.store.participants()
        name = ps[0]["name"] if ps else "Laziz"
        first = (ps[0]["first_name"] if ps else "") or "Laziz aka"
        part = DayStatus(user_id=0, name=name, first_name=first, username=None, required=required,
                         done={required[0]: "aniq"})
        full = DayStatus(user_id=0, name=name, first_name=first, username=None, required=required,
                         done={t: "aniq" for t in required})
        return ack_text(self.cfg, part), ack_text(self.cfg, full)

    def acks_text(self, chat=None) -> str:
        part, full = self._ack_samples()
        delay = self.cfg.ack_delay
        wait = f"{delay // 60} daqiqa" if delay % 60 == 0 else f"{delay} soniya"
        state = {"on": "✅ yoqilgan", "off": "❌ o'chirilgan"}.get(
            self.acks_state(), "❓ hali tanlanmagan — javob yuborilmaydi")
        lines = ["🤖 AVTOMATIK JAVOBLAR",
                 f"Ishtirokchi vazifa yuborganda, taxminan {wait}dan keyin unga {self.acct(chat)} shunday javob boradi:"]
        if part != full:
            lines += ["———", part, "———", "Hamma vazifa kelganda:"]
        lines += ["———", full, "———", "", f"Hozir: {state}."]
        if not self.cfg.auto_ack:
            lines.append("(config.toml da auto_ack = false — javoblar umuman o'chiq.)")
        if not self.cfg.live:
            lines.append("🧪 TEST rejimida javoblar baribir yuborilmaydi — bu tanlov LIVE rejimda ishlaydi.")
        return "\n".join(lines)

    @staticmethod
    def acks_buttons():
        return [[Button.inline("✅ Ha, javob borsin", b"ak:on"), Button.inline("❌ Yo'q", b"ak:off")]]

    async def maybe_ask_acks(self) -> None:
        """Avtomatik javoblarga ruxsatni har bir tasdiqlovchidan bir marta so'raydi (botda Start bosgandan keyin)."""
        try:
            if not (self.cfg.approve and self.cfg.auto_ack) or self.acks_state() is not None:
                return
            store = self.mon.store
            for chat in self.approver_chats():
                key = f"acks_asked:{self.me.id}:{chat}"
                if store.meta_get(key):
                    continue
                store.meta_set(key, "1")
                await self.say(chat, self.acks_text(chat) + "\n\nShunday javoblar yuborilsinmi? "
                               "Keyin /javoblar buyrug'i bilan o'zgartirish mumkin.", buttons=self.acks_buttons())
        except Exception:  # noqa: BLE001
            log.exception("Avtomatik javoblar haqida so'rab bo'lmadi")

    async def on_acks_button(self, event, parts: list[str]) -> None:
        if len(parts) != 2 or parts[1] not in ("on", "off"):
            return
        sender = await event.get_sender()
        if not self.is_approver(sender):
            await event.answer("Buni faqat doktor o'zgartira oladi.", alert=True)
            return
        self.mon.store.meta_set("acks_policy", parts[1])
        self.mon.store.meta_set("acks_policy_by", str(sender.id))
        who = tg.display_name(sender)
        log.info("Avtomatik javoblar %s (%s)", "yoqildi" if parts[1] == "on" else "o'chirildi", who)
        if parts[1] == "on":
            await event.answer("Javoblar yoqildi")
            await event.edit(f"✅ Avtomatik «qabul qilindi» javoblari yoqildi ({who}).\nO'chirish: /javoblar")
        else:
            await event.answer("Javoblar o'chirildi")
            await event.edit(f"❌ Avtomatik javoblar o'chirildi ({who}) — ishtirokchilarga javob yuborilmaydi.\n"
                             "Yoqish: /javoblar")

    # ---------------- eslatmalarni tasdiqlash ----------------
    @staticmethod
    def _req_key(dkey: str, level: int) -> str:
        return f"approve:rm:{dkey}:{level}"

    def load_request(self, dkey: str, level: int) -> dict | None:
        raw = self.mon.store.meta_get(self._req_key(dkey, level))
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def save_request(self, dkey: str, level: int, req: dict) -> None:
        self.mon.store.meta_set(self._req_key(dkey, level), json.dumps(req, ensure_ascii=False))

    def _when(self, level: int) -> str:
        return self.cfg.reminders[level - 1].strftime("%H:%M")

    def _until(self, level: int) -> str:
        nxt = self.cfg.reminders[level] if level < len(self.cfg.reminders) else self.cfg.report_time
        return nxt.strftime("%H:%M")

    def plan_text(self, day: date, level: int, pending: list, chat) -> str:
        total = len(self.cfg.reminders)
        kind = "ogohlantirish — jarima haqida" if level >= total else "yumshoq eslatma"
        sample = pending[0]
        lines = [
            f"📝 ESLATMA REJASI — {self._when(level)}, {level}-eslatma ({kind})",
            f"Bugungi vazifalarni hali to'liq topshirmagan {len(pending)} kishiga har biriga alohida, o'z ismi "
            f"va yetishmagan vazifalari bilan {self.acct(chat)} xabar yuboriladi.",
            "",
            f"Namuna ({sample.name} uchun):",
            "———",
            reminder_text(self.cfg, sample, level, total),
            "———",
            "",
            f"Kimlarga ({len(pending)}):",
        ]
        lines += [f"{i}. {st.name} — {inline(st.missing)}" for i, st in enumerate(pending, 1)]
        unsure = [st for st in pending if st.user_id in self.mon.unsure]
        if unsure:
            lines += ["", "❓ Murojaati tekshirilsin: " + "; ".join(f"{st.name} → «{st.first_name}»" for st in unsure),
                      "To'g'rilash: /ismlar"]
        return "\n".join(lines)

    def question_text(self, level: int, n: int) -> str:
        lines = [f"❓ {self._when(level)} eslatmasini {n} kishiga yuboraymi?",
                 f"⏳ Javobingizni {self._until(level)} gacha kutaman. Javob bo'lmasa — hech kimga yubormayman."]
        if not self.cfg.live:
            lines.append("🧪 TEST rejimi: «Ha» bosilsa ham ishtirokchilarga yuborilmaydi — faqat sinov.")
        return "\n".join(lines)

    async def ask_reminders(self, day: date, level: int, pending: list) -> None:
        """Eslatma rejasini tasdiqlovchiga (doktorga) tugmalar bilan yuboradi. Qolgan adminlar faqat ko'radi."""
        chats = self.approver_chats()
        if not chats:
            raise RuntimeError("botda eslatmani tasdiqlaydigan odam yo'q")
        dkey = day.isoformat()
        nonce = secrets.token_hex(4)
        self.save_request(dkey, level, {"nonce": nonce, "state": "asked", "n": len(pending), "msgs": []})
        data = f"{dkey}:{level}:{nonce}"
        buttons = [[Button.inline("✅ Ha, yuborilsin", f"rm:ok:{data}".encode()),
                    Button.inline("❌ Yo'q", f"rm:no:{data}".encode())]]
        question = self.question_text(level, len(pending))
        error = None
        for chat in chats:
            try:
                await self.say(chat, self.plan_text(day, level, pending, chat))
                msg = await self.say(chat, question, buttons=buttons)
            except Exception as exc:  # noqa: BLE001
                error = exc
                log.exception("Eslatma rejasini %s ga yuborib bo'lmadi", chat)
                continue
            req = self.load_request(dkey, level) or {}
            req.setdefault("msgs", []).append([chat, msg.id])
            self.save_request(dkey, level, req)
        if not (self.load_request(dkey, level) or {}).get("msgs"):
            raise error or RuntimeError("eslatma rejasini yuborib bo'lmadi")
        others = [c for c in self.report_chats() if c not in chats]
        for chat in others:
            try:
                await self.say(chat, self.plan_text(day, level, pending, chat) + "\n\n⏳ Doktor tasdig'i kutilmoqda.")
            except Exception:  # noqa: BLE001
                log.exception("Eslatma rejasini %s ga yuborib bo'lmadi", chat)
        log.info("%s-eslatma rejasi botda tasdiqlashga yuborildi (%d kishi)", level, len(pending))

    async def _set_prompts(self, req: dict, text: str, inform_others: bool = False) -> None:
        for chat, msg_id in req.get("msgs") or []:
            await self._edit(chat, msg_id, text)
        if inform_others:
            approvers = set(self.approver_chats())
            await self.notify(text, chats=[c for c in self.report_chats() if c not in approvers])

    async def on_reminder_button(self, event, parts: list[str]) -> None:
        if len(parts) != 5 or not parts[3].isdigit():
            return
        _, action, dkey, lvl, nonce = parts
        level = int(lvl)
        sender = await event.get_sender()
        if not self.is_approver(sender):
            await event.answer("Eslatmani faqat doktor tasdiqlay oladi.", alert=True)
            return
        req = self.load_request(dkey, level)
        if req is None or req.get("nonce") != nonce:
            await event.answer("Bu so'rov eskirgan.", alert=True)
            return
        if req.get("state") != "asked":
            await event.answer(REQUEST_STATE_ANSWER.get(req.get("state"), "Bu so'rovga javob berilgan."), alert=True)
            return
        who, when = tg.display_name(sender), self._when(level)
        if action == "no":
            req.update(state="rejected", by=who)
            self.save_request(dkey, level, req)
            log.info("%s-eslatma rad etildi (%s)", level, who)
            await event.answer("Yuborilmaydi")
            await self._set_prompts(req, f"❌ {when} eslatmasi yuborilmadi — {who} rad etdi.", inform_others=True)
            return
        try:
            day = date.fromisoformat(dkey)
        except ValueError:
            return
        if not self.mon.reminder_valid(day, level):
            req["state"] = "expired"
            self.save_request(dkey, level, req)
            await event.answer("Kech qoldi: bu eslatmaning vaqti o'tib ketgan.", alert=True)
            await self._set_prompts(req, f"⌛️ {when} eslatmasi yuborilmadi — muddati o'tdi.", inform_others=True)
            return
        req.update(state="approved", by=who)
        self.save_request(dkey, level, req)
        log.info("%s-eslatma tasdiqlandi (%s)", level, who)
        await event.answer("Yuborish boshlandi")
        await self._set_prompts(req, f"✅ {when} eslatmasi tasdiqlandi ({who}) — yuborilmoqda...")
        self._spawn(self.run_reminders(day, level))

    async def run_reminders(self, day: date, level: int) -> None:
        dkey, when = day.isoformat(), self._when(level)
        try:
            await self.mon.sync_day(day)  # bu orada topshirganlarga eslatma ketmasin
            already = self.mon.store.count_actions(dkey, self.mon.remind_kind(level))
            res = await self.mon.send_reminders(day, level, digest=False)
            req = self.load_request(dkey, level) or {}
            meanwhile = max(0, int(req.get("n") or 0) - already - res.pending)
            req.update(state="done", sent=already + res.sent)
            self.save_request(dkey, level, req)
            if self.cfg.live:
                text = f"✅ {when} eslatmasi yuborildi: {already + res.sent} kishiga."
                if res.pending > res.sent:
                    text += f"\n⚠️ {res.pending - res.sent} kishiga yetkazib bo'lmadi."
            else:
                text = (f"🧪 TEST: {when} eslatmasi tasdiqlandi ({req.get('by', '')}), lekin ishtirokchilarga "
                        f"yuborilmadi. LIVE rejimda {res.sent} kishiga ketardi.")
            if meanwhile:
                text += f"\nℹ️ {meanwhile} kishi bu orada topshirib qo'ydi — ularga yuborilmadi."
            await self._set_prompts(req, text, inform_others=True)
        except Exception as exc:  # noqa: BLE001
            log.exception("Tasdiqlangan eslatmani yuborishda xato")
            req = self.load_request(dkey, level) or {}
            req["state"] = "failed"
            self.save_request(dkey, level, req)
            await self._set_prompts(req, f"⚠️ {when} eslatmasini yuborishda xato: {exc}", inform_others=True)

    async def expire_reminders(self, day: date, below: int | None = None) -> None:
        """Javobsiz qolgan so'rovlarni yopadi (keyingi eslatma yoki kun yakuni kelganda). Hech narsa yuborilmaydi."""
        dkey = day.isoformat()
        for level in range(1, len(self.cfg.reminders) + 1):
            if below is not None and level >= below:
                break
            req = self.load_request(dkey, level)
            if req is None or req.get("state") != "asked":
                continue
            req["state"] = "expired"
            self.save_request(dkey, level, req)
            log.info("%s-eslatma so'rovi javobsiz qoldi — yuborilmadi", level)
            await self._set_prompts(req, f"⌛️ {self._when(level)} eslatmasi yuborilmadi — javob bo'lmadi, "
                                         "muddati o'tdi.", inform_others=True)

    async def resume(self) -> None:
        """Dastur yuborish paytida qayta ishga tushgan bo'lsa — tasdiqlangan eslatmani davom ettiradi."""
        day = self.cfg.today()
        level = self.mon.reminder_level()
        req = self.load_request(day.isoformat(), level) if level else None
        if req and req.get("state") == "approved":
            log.info("Tasdiqlangan %s-eslatmani yuborish davom ettirilmoqda", level)
            self._spawn(self.run_reminders(day, level))

    # ---------------- hammaga yuborish ----------------
    def _expire(self) -> None:
        now = _time.monotonic()
        old = [d for d in self.drafts.values()
               if (d.state == "new" and now - d.created > DRAFT_TTL)
               or (d.state == "asked" and now - d.asked_at > ASK_TTL)]
        for d in old:
            self.drafts.pop(d.id, None)

    def cancel_drafts(self, admin_id: int) -> list[Draft]:
        gone = [d for d in self.drafts.values() if d.admin_id == admin_id and d.state in ("new", "asked")]
        for d in gone:
            self.drafts.pop(d.id, None)
        return gone

    async def new_draft(self, chat_id, sender, messages: list) -> None:
        if any(message_kind(m) is None for m in messages):
            await self.say(chat_id, "Bu turdagi xabarni tarqatib bo'lmaydi (stiker, so'rovnoma, joylashuv va h.k.).\n"
                                    "Matn, rasm, video, ovozli xabar yoki fayl yuboring.")
            return
        self._expire()
        draft = Draft(id=next(self._ids), nonce=secrets.token_hex(4), admin_id=sender.id,
                      chat_id=chat_id, messages=list(messages))
        self.drafts[draft.id] = draft
        doctor = self.needs_doctor(sender)
        where = (f"challenge'dagi {len(self.mon.users)} ishtirokchining har biriga shaxsiy chatiga "
                 f"{self.acct(chat_id)} yuboriladi.")
        lines = [f"📣 Tarqatishga tayyor: {describe(messages)}.",
                 ("Doktor tasdiqlasa, " if doctor else "«✅ Ha» ni bossangiz, ") + where]
        if not self.cfg.live:
            lines.append("🧪 Hozir TEST rejimi: ishtirokchilarga yuborilmaydi — namunasi faqat asosiy akkauntga boradi.")
        lines.append("Doktorga tasdiqlashga yuborilsinmi?" if doctor else "Yuborilsinmi?")
        data = f"{draft.id}:{draft.nonce}"
        buttons = [[Button.inline("✅ Doktorga yuborish" if doctor else "✅ Ha, hammaga yuborish",
                                  f"bc:ok:{data}".encode()),
                    Button.inline("❌ Bekor qilish", f"bc:no:{data}".encode())]]
        prompt = await self.say(chat_id, "\n".join(lines), buttons=buttons, reply_to=messages[-1].id)
        draft.prompt_id = getattr(prompt, "id", None)

    async def on_callback(self, event) -> None:
        try:
            parts = (event.data or b"").decode(errors="ignore").split(":")
            handler = {"bc": self.on_broadcast_button, "rm": self.on_reminder_button,
                       "ak": self.on_acks_button, "ac": self.on_access_button}.get(parts[0])
            if handler is not None:
                await handler(event, parts)
        except Exception:  # noqa: BLE001
            log.exception("Bot tugmasini qayta ishlashda xato")

    async def on_broadcast_button(self, event, parts: list[str]) -> None:
        if len(parts) != 4:
            return
        _, action, sid, nonce = parts
        sender = await event.get_sender()
        self._expire()
        draft = self.drafts.get(int(sid)) if sid.isdigit() else None
        if draft is None or draft.nonce != nonce or not self.is_admin(sender):
            await event.answer("Bu xabar eskirgan. Kerak bo'lsa, qaytadan yuboring.", alert=True)
            return
        if draft.state == "asked":
            await self.on_broadcast_decision(event, sender, draft, action)
            return
        if draft.admin_id != sender.id:
            await event.answer("Bu xabar eskirgan. Kerak bo'lsa, qaytadan yuboring.", alert=True)
            return
        if draft.state != "new":
            await event.answer("Bu xabar allaqachon yuborilmoqda yoki yuborilgan.")
            return
        if action == "no":
            self.drafts.pop(draft.id, None)
            await event.answer("Bekor qilindi")
            await event.edit("❌ Bekor qilindi — hech kimga yuborilmadi.")
            return
        if self.needs_doctor(sender):
            await self.ask_broadcast(event, sender, draft)
            return
        if self.busy is not None:
            await event.answer("Oldingi xabar hali yuborilmoqda. Tugagach, qayta bosing.", alert=True)
            return
        draft.state = "sending"
        self.busy = draft
        self._spawn(self.run_broadcast(draft))
        await event.answer("Yuborish boshlandi")

    async def ask_broadcast(self, event, sender, draft: Draft) -> None:
        """Doktor bo'lmagan admin yozgan xabar avval doktorga ko'rsatiladi; tarqatish — faqat uning «✅ Ha» sidan keyin."""
        chats = [c for c in self.approver_chats() if c != draft.chat_id]
        if not chats:
            await event.answer("Doktor hali botda «Start» bosmagan — tasdiqlaydigan odam yo'q.", alert=True)
            return
        draft.state, draft.asked_at, draft.author = "asked", _time.monotonic(), tg.display_name(sender)
        data = f"{draft.id}:{draft.nonce}"
        buttons = [[Button.inline("✅ Ha, hammaga yuborilsin", f"bc:ok:{data}".encode()),
                    Button.inline("❌ Yo'q", f"bc:no:{data}".encode())]]
        for chat in chats:
            lines = [f"📣 {draft.author} hamma ishtirokchiga yuqoridagi xabarni yubormoqchi: {describe(draft.messages)}.",
                     f"Challenge'dagi {len(self.mon.users)} ishtirokchining har biriga shaxsiy chatiga "
                     f"{self.acct(chat)} yuboriladi."]
            if not self.cfg.live:
                lines.append("🧪 TEST rejimi: «Ha» bosilsa ham ishtirokchilarga yuborilmaydi.")
            lines.append("Yuborilsinmi?")
            try:
                await self.client.forward_messages(chat, draft.messages)
                msg = await self.say(chat, "\n".join(lines), buttons=buttons)
            except Exception:  # noqa: BLE001
                log.exception("Xabarni doktorga ko'rsatib bo'lmadi (%s)", chat)
                continue
            draft.asks.append((chat, msg.id))
        if not draft.asks:
            draft.state = "new"
            await event.answer("Doktorga yuborib bo'lmadi. Birozdan keyin qayta urinib ko'ring.", alert=True)
            return
        log.info("Tarqatish uchun xabar doktorga tasdiqlashga yuborildi (%s)", draft.author)
        await event.answer("Doktorga yuborildi")
        await event.edit(f"⏳ Doktor tasdig'i kutilmoqda: {describe(draft.messages)}.\n"
                         "Doktor «✅ Ha» desa — hammaga yuboriladi. Bekor qilish: /bekor")

    async def on_broadcast_decision(self, event, sender, draft: Draft, action: str) -> None:
        if not self.is_approver(sender):
            await event.answer("Xabarni faqat doktor tasdiqlay oladi.", alert=True)
            return
        by = tg.display_name(sender)
        if action == "no":
            self.drafts.pop(draft.id, None)
            draft.state = "done"
            log.info("Tarqatish rad etildi (%s)", by)
            await event.answer("Yuborilmaydi")
            text = f"❌ Xabar yuborilmadi — {by} rad etdi."
            for chat, msg_id in draft.asks:
                await self._edit(chat, msg_id, text)
            await self._edit(draft.chat_id, draft.prompt_id, text)
            return
        if self.busy is not None:
            await event.answer("Oldingi xabar hali yuborilmoqda. Tugagach, qayta bosing.", alert=True)
            return
        draft.state, draft.by = "sending", by
        self.busy = draft
        log.info("Tarqatish tasdiqlandi (%s)", by)
        await event.answer("Yuborish boshlandi")
        for chat, msg_id in draft.asks:
            await self._edit(chat, msg_id, f"✅ Tasdiqlandi ({by}) — yuborilmoqda...")
        self._spawn(self.run_broadcast(draft))

    async def prepare(self, draft: Draft) -> Outgoing:
        msgs = draft.messages
        keys = [tg.media_key(m) for m in msgs]
        if all(k is None for k in keys):
            m = msgs[0]
            return Outgoing(text=m.message or "", entities=list(m.entities or []))
        if draft.admin_id != self.owner_id:
            # Fayl boshqa adminniki: avval asosiy akkaunt chatiga o'tkaziladi, so'ng o'sha nusxa yuboriladi.
            # Asosiy akkauntning o'zi yuborgan bo'lsa, fayl allaqachon uning bot bilan chatida bor.
            await self.client.forward_messages(self.owner_id, msgs)
        media = await self.mon.find_bot_media(self.username, keys)
        return Outgoing(media=media, captions=[m.message or "" for m in msgs],
                        caption_entities=[list(m.entities or []) for m in msgs])

    async def run_broadcast(self, draft: Draft) -> None:
        chat = draft.chat_id
        try:
            await self._edit(chat, draft.prompt_id, "⏳ Tayyorlanmoqda...")
            out = await self.prepare(draft)

            async def progress(done: int, total: int, ok: int) -> None:
                if done < total and done % PROGRESS_EVERY == 0:
                    await self._edit(chat, draft.prompt_id, f"⏳ Yuborilmoqda: {done} / {total}")

            res = await self.mon.broadcast(out, progress)
            approved = f" (tasdiqladi: {draft.by})" if draft.by else ""
            await self._edit(chat, draft.prompt_id, f"📣 {describe(draft.messages)} — yuborish tugadi{approved}.")
            result = self.result_text(res)
            await self.say(chat, result, reply_to=draft.prompt_id)
            for ask_chat, msg_id in draft.asks:
                await self._edit(ask_chat, msg_id, f"✅ Tasdiqlandi ({draft.by}).\n{result}")
        except Exception as exc:  # noqa: BLE001
            log.exception("Tarqatishda xato")
            await self._edit(chat, draft.prompt_id, "⚠️ Yuborishda xato bo'ldi.")
            await self.say(chat, f"⚠️ Yuborishda xato: {exc}\nTashkilotchiga xabar bering.")
            for ask_chat, msg_id in draft.asks:
                await self._edit(ask_chat, msg_id, f"⚠️ Yuborishda xato: {exc}")
        finally:
            draft.state = "done"
            self.drafts.pop(draft.id, None)
            self.busy = None

    @staticmethod
    def result_text(res: BroadcastResult) -> str:
        if res.test:
            return (f"🧪 TEST rejimi: ishtirokchilarga yuborilmadi. LIVE rejimda {res.total} kishiga ketardi.\n"
                    "Namunasi asosiy akkauntning «Saved Messages» (Избранное) chatiga yuborildi.")
        if res.total == 0:
            return "⚠️ Ishtirokchi topilmadi — hech kimga yuborilmadi."
        lines = [f"✅ Yuborildi: {res.ok} / {res.total} ishtirokchi."]
        if res.failed:
            lines.append(f"⚠️ Yetkazilmadi ({len(res.failed)}): " + ", ".join(res.failed))
        if res.left:
            lines.append(f"⛔️ Telegram vaqtincha cheklagani uchun to'xtatildi. Yuborilmay qolganlar "
                         f"({len(res.left)}): " + ", ".join(res.left))
        return "\n".join(lines)
