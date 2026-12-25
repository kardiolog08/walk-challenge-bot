"""Telegramga ulanmasdan ichki mantiqni sinash:  python challenge.py selftest

Haqiqiy Telegram o'rniga soxta (fake) mijoz ishlatiladi: hech kimga xabar ketmaydi,
haqiqiy baza va hisobot papkasiga tegilmaydi. Sinovlar config.toml dagi qiymatlarga bog'liq
bo'lmasligi uchun o'zining o'zgarmas sozlamalari bilan ishlaydi (config.toml faqat o'qib tekshiriladi).
"""
from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import re
import tempfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from telethon import functions, types

from . import names, service, tg
from .ai import PhotoChecker
from .classify import classify_message
from .config import DEFAULT_TEXTS, TASKS, load_config
from .status import ack_text, compute_status, reminder_text, report_text, status_table, write_excel
from .store import Store

PLACEHOLDERS = {"ism", "qolgan", "qolgan_qisqa", "qabul", "muddat", "jarima", "kitob"}


class Fail(AssertionError):
    pass


def check(cond, what: str) -> None:
    if not cond:
        raise Fail(what)
    print(f"  ✓ {what}")


# ---------------- soxta Telegram obyektlari ----------------
def msg(mid, date, text="", media=None, out=False):
    return types.Message(id=mid, peer_id=types.PeerUser(1), date=date, message=text, media=media, out=out)


def photo(mid, w, h):
    return types.MessageMediaPhoto(photo=types.Photo(
        id=mid, access_hash=0, file_reference=b"", date=None,
        sizes=[types.PhotoSize(type="y", w=w, h=h, size=200_000)], dc_id=2))


def doc(mid, mime, attrs):
    return types.MessageMediaDocument(document=types.Document(
        id=mid, access_hash=0, file_reference=b"", date=None, mime_type=mime,
        size=1_000_000, dc_id=2, attributes=attrs))


def video(mid, round_=False):
    return doc(mid, "video/mp4", [types.DocumentAttributeVideo(duration=30, w=720, h=1280, round_message=round_)])


def voice(mid):
    return doc(mid, "audio/ogg", [types.DocumentAttributeAudio(duration=60, voice=True)])


class FakeClient:
    """Telethon TelegramClient o'rnini bosuvchi: yuborilgan xabarlarni yozib boradi."""

    def __init__(self, users, history):
        self.users = {u.id: u for u in users}
        self.history = history  # user_id (yoki bot username) -> [Message]
        self.sent = []          # (kimga, matn/izoh, fayl)
        self.sent_kw = []       # har bir yuborishning qo'shimcha parametrlari

    async def __call__(self, request):
        if isinstance(request, functions.messages.GetDialogFiltersRequest):
            peers = [types.InputPeerUser(uid, 0) for uid in self.users] + [types.InputPeerChat(77)]
            return types.messages.DialogFilters(filters=[
                types.DialogFilterDefault(),
                types.DialogFilter(id=2, title=types.TextWithEntities("Ish", []), pinned_peers=[],
                                   include_peers=[], exclude_peers=[]),
                types.DialogFilter(id=3, title=types.TextWithEntities("Challenge 🏃", []), pinned_peers=[],
                                   include_peers=peers, exclude_peers=[]),
            ])
        if isinstance(request, functions.users.GetUsersRequest):
            return [self.users[u.user_id] for u in request.id if u.user_id in self.users]
        raise NotImplementedError(type(request).__name__)

    async def iter_messages(self, peer, offset_date=None, limit=None, search=None):
        key = peer if isinstance(peer, str) else peer.id
        n = 0
        for m in sorted(self.history.get(key, []), key=lambda m: m.date, reverse=True):
            if search and search.lower() not in (m.message or "").lower():
                continue
            if offset_date is None or m.date < offset_date:
                yield m
                n += 1
                if limit and n >= limit:
                    return

    async def send_message(self, peer, text, file=None, **kw):
        self.sent.append((peer, text, file))
        self.sent_kw.append(kw)
        return object()

    async def send_file(self, peer, file, caption=None, **kw):
        self.sent.append((peer, caption, file))
        self.sent_kw.append(kw)
        return [object()] if isinstance(file, list) else object()

    async def get_input_entity(self, peer):
        return peer

    async def get_messages(self, peer, ids=None, **kw):
        key = peer if isinstance(peer, str) else peer.id
        if ids is None and kw.get("search"):
            q = kw["search"].lower()
            return [m for m in self.history.get(key, []) if q in (getattr(m, "message", "") or "").lower()]
        return next((m for m in self.history.get(key, []) if m.id == ids), None)

    async def forward_messages(self, entity, messages, from_peer=None, **kw):
        self.sent.append((entity, f"FWD {list(messages)}", None))
        self.sent_kw.append(kw)
        return [object()]

    async def download_media(self, msg, file=None):
        return b"\xff\xd8\xff"


class FakeBot:
    """Boshqaruv boti mijozi o'rnini bosuvchi: yuborgan, tahrirlagan va o'tkazgan xabarlarini yozib boradi."""

    def __init__(self, user_client, username="challenge_test_bot"):
        self.user_client = user_client
        self.me = types.User(id=4242, first_name="Challenge bot", username=username, bot=True)
        self.sent = []      # (chat, matn, tugmalar, fayl)
        self.edits = []     # (chat, xabar id, matn)
        self.forwards = []  # (kimga, nechta)
        self.handlers = []
        self._ids = itertools.count(5000)

    def _msg(self, text):
        return types.Message(id=next(self._ids), peer_id=types.PeerUser(self.me.id),
                             date=datetime.now(timezone.utc), message=text)

    async def get_me(self):
        return self.me

    def add_event_handler(self, callback, event):
        self.handlers.append((callback, event))

    async def __call__(self, request):
        return True

    async def send_message(self, chat, text, buttons=None, file=None, **kw):
        self.sent.append((chat, text, buttons, file))
        return self._msg(text)

    async def send_file(self, chat, file, caption="", **kw):
        self.sent.append((chat, caption, None, file))
        return self._msg(caption)

    async def edit_message(self, chat, msg_id, text, **kw):
        self.edits.append((chat, msg_id, text))

    async def forward_messages(self, entity, messages):
        """O'tkazilgan xabar tashkilotchi akkauntida bot bilan chatda paydo bo'ladi (fayl ID o'zgarmaydi)."""
        out = []
        for m in messages:
            copy = types.Message(id=next(self._ids), peer_id=types.PeerUser(self.me.id),
                                 date=datetime.now(timezone.utc), message=m.message, media=m.media)
            self.user_client.history.setdefault(self.me.username, []).append(copy)
            out.append(copy)
        self.forwards.append((entity, len(messages)))
        return out


class FakeEvent:
    """Botdagi hodisa (yangi xabar, albom yoki tugma bosish) o'rnini bosuvchi."""

    def __init__(self, sender, message=None, messages=None, data=None):
        self.sender = sender
        self.message = message
        self.messages = messages
        self.data = data
        self.chat_id = sender.id
        self.is_private = True
        self.answers = []
        self.edited = []

    async def get_sender(self):
        return self.sender

    async def answer(self, text=None, alert=False):
        self.answers.append(text)

    async def edit(self, text, **kw):
        self.edited.append(text)


def bmsg(mid, sender_id, text="", media=None, grouped=None, entities=None):
    """Botga kelgan xabar."""
    return types.Message(id=mid, peer_id=types.PeerUser(sender_id), date=datetime.now(timezone.utc),
                         message=text, media=media, entities=entities, grouped_id=grouped)


def set_now(cfg, dt):
    cfg.now = lambda: dt


# ---------------- sinovlar ----------------
def test_config():
    print("1) Sozlamalar")
    real = load_config()
    check(real.mode in ("test", "live"), f"config.toml o'qildi (rejim: {real.mode})")
    check(real.reminders == sorted(real.reminders), "eslatma vaqtlari tartiblangan")
    check(all(k in real.texts for k in ("eslatma", "ogohlantirish", "qabul", "hammasi")), "texts.toml matnlari bor")
    unknown = {k: sorted(set(re.findall(r"\{(\w+)\}", v)) - PLACEHOLDERS) for k, v in real.texts.items()}
    unknown = {k: v for k, v in unknown.items() if v}
    check(not unknown, "texts.toml dagi {...} so'zlari tanish" + (f" — noma'lum: {unknown}" if unknown else ""))
    today = real.today()
    print(f"     bugun ({today:%d.%m.%Y}) talab qilinadi: {', '.join(real.required_for(today))}")

    # Qolgan sinovlar config.toml ga bog'liq bo'lmasin — o'zgarmas sinov sozlamalari
    cfg = dataclasses.replace(
        real, mode="test", folder="Challenge", exclude=[], reminders=[time(20, 0), time(22, 0)], deadline=time(23, 59),
        report_time=time(23, 59), required=list(TASKS), task_from={t: None for t in TASKS}, min_steps=0,
        voice_counts_as_book=False, book_text_min_chars=0, fine_amount=50.0, fine_currency="$",
        fine_per="day", auto_ack=True, report_to="me", challenge_start=None, attach_excel=True,
        texts=dict(DEFAULT_TEXTS), bot_admins=[], morning_report=None, approve=True, bot_approvers=[],
    )
    tomorrow = today + timedelta(days=1)
    later = dataclasses.replace(cfg, task_from={"video": None, "qadam": None, "kitob": tomorrow})
    check(later.required_for(today) == ["video", "qadam"] and later.required_for(tomorrow) == list(TASKS),
          "kitob_from: kitob belgilangan sanadan boshlab talab qilinadi")
    return cfg


def test_classify(cfg, now):
    print("2) Xabarlarni ajratish")
    c = lambda m, n=0, voice_book=False: classify_message(m, voice_book, n)  # noqa: E731
    check(c(msg(1, now, media=video(1))).task == "video", "video -> video")
    check(c(msg(2, now, media=video(2, round_=True))).task == "video", "dumaloq video -> video")
    gif = doc(3, "video/mp4", [types.DocumentAttributeVideo(duration=3, w=320, h=240),
                               types.DocumentAttributeAnimated()])
    check(c(msg(3, now, media=gif)).ignored, "gif hisobga olinmaydi")
    it = c(msg(4, now, media=photo(4, 1080, 2340)))
    check(it.kind == "photo" and it.task is None and it.tall and it.method == "pending",
          "izohsiz skrinshot -> turi aniqlanmagan rasm (bo'yi baland)")
    check(c(msg(5, now, "Bugun 25 bet o‘qidim", media=photo(5, 1200, 1600))).task == "kitob",
          "izohi «25 bet o‘qidim» rasm -> kitob")
    check(c(msg(6, now, "12 000 qadam", media=photo(6, 1080, 2400))).task == "qadam", "izohi «qadam» rasm -> qadam")
    check(c(msg(7, now, "5 km yurdim, kitobdan 10 bet", media=photo(7, 1200, 1600))).task is None,
          "izohda ikkala so'z bo'lsa -> aniqlanmagan")
    check(c(msg(8, now, media=voice(8))).task is None,
          "ovozli xabar -> vazifa emas (sukut bo'yicha: ovozli xabar suhbat uchun ham ishlatiladi)")
    check(c(msg(8, now, media=voice(8)), voice_book=True).task == "kitob",
          "voice_counts_as_book = true bo'lsa ovozli xabar -> kitob")
    check(c(msg(9, now, "Assalomu alaykum, ertaga ham video kerakmi?")).task is None, "savol -> vazifa emas")
    long_text = "Bugun ertalab uyg'onib, nonushtadan keyin ancha vaqt tinch o'tirib fikrladim. " * 3
    check(c(msg(10, now, long_text)).task is None, "kitob so'zisiz uzun matn -> vazifa emas (sukut bo'yicha)")
    check(c(msg(10, now, long_text), 150).task == "kitob", "book_text_min_chars=150 bo'lsa -> kitob")
    check(c(msg(11, now, "Kitobning 3-bobini o'qib chiqdim")).task == "kitob", "«kitob ... o'qib» matni -> kitob")
    check(c(msg(12, now, "Bugun 12 000 qadam yurdim")).task is None, "skrinshotsiz «qadam» matni -> isbot emas")
    # Kirill yozuvi va audiokitob («Савдогарлар устози»)
    check(c(msg(13, now, "Китобдан 20 бет ўқидим")).task == "kitob", "«Китобдан 20 бет ўқидим» -> kitob")
    check(c(msg(14, now, "Савдогарлар устози, 3-қисмни тингладим")).task == "kitob",
          "«Савдогарлар устози, 3-қисмни тингладим» -> kitob")
    check(c(msg(15, now, "10 500 қадам", media=photo(15, 1080, 2400))).task == "qadam",
          "izohi «10 500 қадам» rasm -> qadam")
    check(c(msg(16, now, "Шагомер", media=photo(16, 1080, 2400))).task == "qadam", "izohi «Шагомер» rasm -> qadam")
    check(c(msg(17, now, "Раҳмат, тушунарли 👍")).task is None, "oddiy suhbat («Раҳмат, тушунарли») -> vazifa emas")
    sticker = doc(18, "image/webp", [types.DocumentAttributeSticker(alt="😀", stickerset=types.InputStickerSetEmpty()),
                                     types.DocumentAttributeImageSize(w=512, h=512)])
    check(c(msg(18, now, media=sticker)).ignored, "stiker hisobga olinmaydi")
    png = doc(19, "image/png", [types.DocumentAttributeImageSize(w=1080, h=2400),
                                types.DocumentAttributeFilename(file_name="Screenshot.png")])
    it = c(msg(19, now, media=png))
    check(it.kind == "photo" and it.tall and it.image_mime == "image/png", "fayl qilib yuborilgan skrinshot -> rasm")


def test_status(cfg, day):
    print("3) Kunlik holat va matnlar")
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "t.db")
        people = [(101, "Ali Valiyev", "Ali", "ali"), (102, "Bobur Karimov", "Bobur", None),
                  (103, "Dilnoza Rahimova", "Dilnoza", "dilnoza"), (104, "Gulnora Sobirova", "Gulnora", None)]
        for uid, name, first, un in people:
            store.upsert_participant(uid, name, first, un, None)
        d, ts = day.isoformat(), "2026-01-01T10:00:00+00:00"
        store.save_submission(101, 1, d, ts, "video", "video", "media", None, False, "")
        store.save_submission(101, 2, d, ts, "photo", None, "pending", None, True, "")
        store.save_submission(101, 3, d, ts, "photo", None, "pending", None, False, "")
        store.save_submission(102, 1, d, ts, "video", "video", "media", None, False, "")
        store.save_submission(104, 1, d, ts, "video", "video", "media", None, False, "")
        store.save_submission(104, 2, d, ts, "photo", "qadam", "ai", 12340, True, "Samsung Health")
        store.save_submission(104, 3, d, ts, "text", "kitob", "text", None, False, "")
        store.save_submission(104, 4, d, ts, "photo", None, "ai", None, False, "selfi")  # AI: boshqa

        sts = [compute_status(cfg, day, p, store.submissions(d, p["user_id"])) for p in store.participants()]
        by = {s.user_id: s for s in sts}
        check(by[101].done == {"video": "aniq", "qadam": "taxminiy"} and by[101].missing == ["kitob"],
              "Ali: video + 2 ta izohsiz rasm -> qadam taxminiy, kitob yo'q (kitob uchun aniq belgi kerak)")
        check(by[102].missing == ["qadam", "kitob"], "Bobur: faqat video -> qadam, kitob yetishmaydi")
        check(by[103].nothing, "Dilnoza: hech narsa")
        check(by[104].complete and by[104].steps == 12340, "Gulnora: hammasi, 12 340 qadam")

        low = compute_status(dataclasses.replace(cfg, min_steps=15000), day, store.participant(104),
                             store.submissions(d, 104))
        check(not low.complete and low.low_steps, "min_steps=15000 bo'lsa 12 340 qadam yetarli emas")

        r1 = reminder_text(cfg, by[102], 1, 2)
        r2 = reminder_text(cfg, by[102], 2, 2)
        check("Bobur" in r1 and "👣 Шагомер" in r1 and "📖 Китоб" in r1 and "🎥" not in r1, "1-eslatma matni")
        check(cfg.money(cfg.fine_for(len(by[102].missing))) in r2, "2-eslatma (jarima bilan)")
        anon = dataclasses.replace(by[102], first_name="")
        check("ҳурматли иштирокчи" in reminder_text(cfg, anon, 1, 2), "ismi noma'lum bo'lsa -> «ҳурматли иштирокчи»")
        a = ack_text(cfg, by[102]); check(("Qabul qilindi" in a or "қабул" in a.lower()) and "✅" in a, "qisman javob")
        b = ack_text(cfg, by[104]); check("✅" in b and ("barcha vazifalar" in b or "ҳамма" in b.lower() or "ҳаммаси" in b.lower() or "Жуда яхши" in b), "to'liq javob")
        per_task = reminder_text(dataclasses.replace(cfg, fine_per="task", fine_amount=50, fine_currency="$"),
                                 by[102], 2, 2)
        check("$100" in per_task, "fine.per=\"task\": 2 ta vazifa yetishmasa $100")

        store.set_fine(d, 102, 50, "qadam,kitob", "live")
        store.set_fine("2026-01-01", 102, 50, "kitob", "live")
        rep = report_text(cfg, day, sts, store.fine_totals("live"))
        check("👥 Ishtirokchilar: 4" in rep and "✅ To'liq bajardi: 1 (25%)" in rep and "🟡 Qisman bajardi: 2" in rep,
              "hisobot: umumiy sonlar")
        check("Ali Valiyev — yo'q: 📖 Kitob" in rep and "Bobur Karimov — yo'q: 👣 Qadam, 📖 Kitob" in rep
              and "jami jarima: $100" in rep, "hisobot: qisman bajarganlar va jami jarima")
        check("Dilnoza Rahimova" in rep and "Gulnora Sobirova — 12 340" in rep, "hisobot: hech narsa / eng ko'p qadam")
        table = status_table(cfg, day, sts)
        check("YOQ" in table and "ha?" in table, "terminal jadvali")
        xlsx = write_excel(Path(tmp) / "h.xlsx", cfg, day, sts, store.fine_totals("live"))
        check(xlsx.exists() and xlsx.stat().st_size > 3000, "Excel jadval yaratildi")
        print("\n--- 1-eslatma namunasi ---\n" + r1 + "\n\n--- Hisobot namunasi ---\n" + rep + "\n")
        store.close()


def test_names():
    print("4) Kontakt nomidagi shaxsiy izohlar yashiriladi")
    cases = {
        "Каримов Жасур Челлендж (туламайди)": "Каримов Жасур",
        "Тошматова Мадина 1985 Челлендж": "Тошматова Мадина",
        "Sardor Chellenj (200 so’m)": "Sardor",
        "Ботир ака Челоендж": "Ботир ака",
        "Нилуфар опа Челлендж (@nilufar_test)": "Нилуфар опа",
        "Азиза 100$ тулов": "Азиза",
        "Ali Valiyev": "Ali Valiyev",
    }
    for raw, want in cases.items():
        got = tg.clean_name(raw)
        check(got == want, f"«{raw}» -> «{want}»" + ("" if got == want else f" (chiqdi: «{got}»)"))
    only_notes = types.User(id=7, first_name="Челлендж", last_name="(100$)", username="zarina_t")
    check(tg.display_name(only_notes) == "@zarina_t", "nomda faqat izoh bo'lsa -> @username")
    check(tg.display_name(types.User(id=8, first_name="Челлендж")) == "Ishtirokchi 8",
          "username ham bo'lmasa -> «Ishtirokchi 8» (telefon raqami chiqmaydi)")

    print("4b) Murojaat: ism + aka/opa")
    forms = {
        "Каримов Жасур": ("Жасур ака", True),          # familiya -ov -> erkak, kirill -> «ака»
        "Тошматова Мадина": ("Мадина опа", True),       # familiya -ova -> ayol
        "Sardor Rahimov": ("Sardor aka", True),         # lotin -> «aka»
        "Ботир ака": ("Ботир ака", True),               # nomda yozilgan aka
        "Нилуфар опа": ("Нилуфар опа", True),
        "Юсупов Анвар ака": ("Анвар ака", True),
        "NODIRA Qosimova": ("Nodira opa", True),        # KATTA harf -> «Nodira»
        "Zarina Ibragimova": ("Zarina opa", True),      # aralash: lotin ism + familiya
        "Shahzoda Karimova": ("Shahzoda opa", True),    # «-zoda» bilan tugagan ism yo'qolmaydi
        "Malika Anvar qizi": ("Malika opa", True),      # «Anvar qizi» — otasining ismi
        "Feruza": ("Feruza opa", True),                 # faqat ism, -a bilan tugaydi
        "Oydinoy": ("Oydinoy opa", True),
        "Abdulla": ("Abdulla aka", True),               # -a bilan tugasa ham erkak ismi
        "Ulug'bek": ("Ulug'bek aka", True),
        "Laziz Anvar": ("Laziz aka", False),            # qaysi so'z ism — aniq emas -> ❓ bilan so'raladi
        "": ("hurmatli ishtirokchi", False),
    }
    for raw, want in forms.items():
        got = names.address(raw)
        check(got == want, f"«{raw}» -> «{want[0]}»" + ("" if want[1] else " ❓")
              + ("" if got == want else f" (chiqdi: {got})"))


def test_split():
    print("5) Uzun xabarni bo'lish")
    text = "\n".join(f"{i}. " + "x" * 80 for i in range(200))
    parts = tg.split_text(text)
    check(len(parts) > 1 and all(len(p) <= tg.MAX_TEXT for p in parts), f"{len(parts)} bo'lakka bo'lindi, har biri ≤ 3900")
    check("\n".join(parts) == text, "matn yo'qolmadi")


def test_ai():
    print("6) AI tekshiruv (soxta javob bilan)")
    chk = PhotoChecker(True, "claude-opus-5-5")
    print(f"     hozirgi holat: {chk.status_text()}")

    class Block:
        type = "text"
        text = json.dumps({"category": "qadam", "steps": 12340, "note": "Samsung Health, 12 340 qadam"})

    class Resp:
        stop_reason = "end_turn"
        content = [Block()]

    class Messages:
        kwargs = None

        async def create(self, **kw):
            Messages.kwargs = kw
            return Resp()

    class FakeAnthropic:
        beta = type("B", (), {"messages": Messages()})()
        messages = Messages()

    chk.enabled, chk.client = True, FakeAnthropic()
    res = asyncio.run(chk.check(b"\xff\xd8\xff\xe0", "image/jpeg", "bugun"))
    check(res is not None and res.category == "qadam" and res.steps == 12340, "javob to'g'ri o'qildi")
    kw = Messages.kwargs
    check(kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default"
          and kw["output_config"]["format"]["type"] == "json_schema", "so'rov parametrlari to'g'ri")
    check(asyncio.run(chk.check(b"x" * 10, "image/heic", "")) is None, "qo'llab-quvvatlanmaydigan format o'tkazib yuboriladi")


def test_scheduler(cfg):
    print("7) Jadval: eslatma, javob, hisobot (soxta Telegram bilan)")
    tz = cfg.tz
    day = datetime.now(tz).date()
    at = lambda hh, mm, d=day: datetime.combine(d, time(hh, mm), tz)  # noqa: E731
    utc = lambda dt: dt.astimezone(timezone.utc)  # noqa: E731

    users = [
        types.User(id=101, first_name="Ali", last_name="Valiyev", username="ali"),
        types.User(id=102, first_name="Bobur", last_name="Karimov"),
        # Kontakt nomida shaxsiy izoh — ishtirokchiga ham, hisobotga ham chiqmasligi kerak
        types.User(id=103, first_name="Dilnoza", last_name="Rahimova Челлендж (100$ тулов)"),
        types.User(id=999, first_name="Men", is_self=True),
        types.User(id=555, first_name="Bot", bot=True),
        types.User(id=104, first_name="Kardiolog", username="doktor"),
    ]
    history = {
        101: [msg(1, utc(at(9, 0)), media=video(1)), msg(2, utc(at(9, 1)), "qadam", media=photo(2, 1080, 2340)),
              msg(3, utc(at(9, 2)), "kitob 20 bet", media=photo(3, 1200, 1600)),
              msg(4, utc(at(23, 30, day - timedelta(days=1))), media=video(4))],  # kechagi — hisobga olinmaydi
        102: [msg(1, utc(at(10, 0)), media=video(5)), msg(2, utc(at(10, 5)), "Salom", out=True)],
        103: [],
    }
    old_dir, old_pause = service.REPORT_DIR, service.SYNC_PAUSE

    async def scenario(tmp: Path):
        store = Store(tmp / "s.db")
        try:
            await steps(store)
        finally:
            store.close()

    async def steps(store: Store):
        c = dataclasses.replace(cfg, mode="test", reminders=[time(20, 0), time(22, 0)], report_time=time(23, 59),
                                send_delay=(0, 0), ack_delay=0, report_to="@doktor", exclude=[], attach_excel=True)
        client = FakeClient(users, history)
        mon = service.Monitor(c, client, store, PhotoChecker(False, "x"))
        dkey = day.isoformat()
        found = await mon.refresh_participants()
        mon.initialized = True
        check(sorted(u.id for u in found) == [101, 102, 103], "papkadan 3 ishtirokchi (o'zingiz, bot, kardiolog chiqarildi)")
        p103 = store.participant(103)
        check(p103["name"] == "Dilnoza Rahimova" and p103["first_name"] == "Dilnoza opa",
              "kontakt nomidagi izoh («Челлендж (100$ тулов)») bazaga yozilmadi, murojaat: «Dilnoza opa»")
        store.meta_set("first_day:test", dkey)

        set_now(c, at(19, 0))
        await mon.tick()
        check(client.sent == [], "19:00 — hech narsa yuborilmadi")

        set_now(c, at(20, 1))
        await mon.tick()
        check(len(client.sent) == 1 and client.sent[0][0] == "me",
              "20:01 — TEST: Saved Messages ga bitta umumiy ro'yxat (har kishiga alohida emas)")
        digest = client.sent[0][1]
        check("Bobur Karimov" in digest and "Dilnoza Rahimova" in digest and "Ali Valiyev" not in digest,
              "ro'yxatda faqat qarzdorlar")
        check("Assalomu alaykum" in digest, "ro'yxatda namuna eslatma matni bor")
        await mon.tick()
        check(len(client.sent) == 1, "qayta tekshiruvda takror yuborilmadi")

        set_now(c, at(22, 5))
        await mon.tick()
        check(len(client.sent) == 2 and "ogohlantirish" in client.sent[-1][1].lower(),
              "22:05 — ogohlantirish ro'yxati (jarima bilan)")

        # Bobur qolgan vazifalarni yuboradi. TEST rejimida javob yuborilmaydi — faqat qayd qilinadi
        new_msgs = [msg(10, utc(at(22, 10)), "12500 qadam", media=photo(10, 1080, 2400)),
                    msg(11, utc(at(22, 11)), "Савдогарлар устози, 3-қисмни тингладим")]
        for m in new_msgs:
            item = await mon.ingest(users[1], m)
            check(item is not None and item.task in ("qadam", "kitob"), f"Bobur: {item.task} qayd qilindi")
            mon.schedule_ack(users[1], day)
        await asyncio.sleep(0.2)
        check(len(client.sent) == 2, "TEST: Boburga javob yuborilmadi (ishtirokchilarga hech narsa ketmaydi)")
        sample = store.meta_get(f"test_ack_sample:{dkey}") or ""
        check(store.count_actions(dkey, "test:ack") == 1 and sample.startswith("Bobur Karimov|")
              and "barcha vazifalar" in sample, "javob namunasi kechki hisobot uchun saqlandi")

        set_now(c, at(23, 59))
        await mon.tick()
        report_msgs = client.sent[2:]
        check(report_msgs and all(p == "me" for p, _, _ in report_msgs) and "TEST rejimi" in report_msgs[0][1],
              "23:59 — hisobot (TEST: kardiologga emas, sizga)")
        check(any(f for _, _, f in report_msgs), "hisobotga Excel qo'shildi")
        rep = report_msgs[0][1]
        check("❌ Hech narsa yubormadi: 1" in rep and "✅ To'liq bajardi: 2" in rep, "hisobot raqamlari to'g'ri")
        check("1 kishiga avtomatik «qabul qilindi»" in rep and "barcha vazifalar" in rep,
              "hisobotda TEST javoblari soni va namunasi")
        check(not any("тулов" in t or "100$" in t for _, t, _ in client.sent),
              "kontakt izohi hech bir xabarga chiqmadi")
        n = len(client.sent)
        set_now(c, at(0, 1, day + timedelta(days=1)))
        await mon.tick()
        check(len(client.sent) == n, "ertasi kuni kechagi hisobot takrorlanmadi")

        # LIVE rejim, tasdiqlash o'chiq (approve = false): eslatma va javob ishtirokchining o'ziga, hisobot kardiologga
        c.mode, c.approve = "live", False
        store.meta_set("first_day:live", dkey)
        set_now(c, at(22, 30))
        await mon.tick()
        live = client.sent[n:]
        check({getattr(p, "id", p) for p, _, _ in live} == {103},
              "LIVE 22:30 — 1-eslatma o'tkazildi, ogohlantirish faqat Dilnozaning o'ziga")
        warn = live[0][1]
        check(warn.startswith("⚠️ Dilnoza opa,") and "тулов" not in warn and "Челлендж" not in warn,
              "ogohlantirishda «Dilnoza opa» deb murojaat, kontakt izohi yo'q")

        n = len(client.sent)
        await mon.ingest(users[2], msg(20, utc(at(22, 40)), media=video(20)))
        mon.schedule_ack(users[2], day)
        await asyncio.sleep(0.2)
        check(len(client.sent) == n + 1 and getattr(client.sent[-1][0], "id", None) == 103
              and "Rahmat, Dilnoza opa! Qabul qilindi: 🎥 Юрган видео" in client.sent[-1][1],
              "LIVE: Dilnozaga «Rahmat, Dilnoza opa! Qabul qilindi» javobi ketdi")

        n = len(client.sent)
        set_now(c, at(23, 59))
        await mon.tick()
        check(client.sent[n][0] == "@doktor", "LIVE hisobot kardiologga (@doktor) ketdi")
        check(store.fine_totals("live").get(103, (0,))[0] == 50, "Dilnozaga $50 jarima yozildi")

        # Kompyuter o'chiq bo'lgan kun: hisobot ertasiga kechikib boradi
        n = len(client.sent)
        store.meta_set("first_day:live", (day - timedelta(days=5)).isoformat())
        set_now(c, at(9, 0, day + timedelta(days=2)))
        await mon.tick()
        late = [t for _, t, _ in client.sent[n:] if "KUNLIK HISOBOT" in t]
        check(len(late) == 1 and "kechikib" in late[0], "o'tkazib yuborilgan kun hisoboti kechikib yuborildi")

        # LIVE + tasdiqlash yoqilgan, lekin boshqaruv boti ulanmagan: ishtirokchilarga HECH NARSA ketmaydi
        c.approve = True
        d2 = day + timedelta(days=2)
        n = len(client.sent)
        set_now(c, at(20, 5, d2))
        await mon.tick()
        out = client.sent[n:]
        check(out and all(p == "me" for p, _, _ in out) and "tasdiqlab bo'lmadi" in out[-1][1],
              "LIVE + tasdiqlash, bot yo'q: eslatma yuborilmadi, faqat sizga ogohlantirish")
        n = len(client.sent)
        await mon.ingest(users[1], msg(30, utc(at(20, 10, d2)), media=video(30)))
        mon.schedule_ack(users[1], d2)
        await asyncio.sleep(0.2)
        check(len(client.sent) == n, "LIVE: doktor ruxsat bermaguncha «qabul qilindi» javobi ketmaydi")
        store.meta_set("acks_policy", "on")
        await mon.ingest(users[1], msg(31, utc(at(20, 12, d2)), "12000 qadam", media=photo(31, 1080, 2400)))
        mon.schedule_ack(users[1], d2)
        await asyncio.sleep(0.2)
        check(len(client.sent) == n + 1 and getattr(client.sent[-1][0], "id", None) == 102
              and client.sent[-1][1].startswith("✅ Rahmat, Bobur aka!"),
              "doktor ruxsat bergach javob ketdi: «Rahmat, Bobur aka!»")

    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            service.REPORT_DIR, service.SYNC_PAUSE = Path(tmp) / "reports", 0
            asyncio.run(scenario(Path(tmp)))
    finally:
        service.REPORT_DIR, service.SYNC_PAUSE = old_dir, old_pause


def test_panel(cfg):
    print("8) Boshqaruv boti: hammaga yuborish va hisobotlar (soxta Telegram bilan)")
    from .panel import ControlBot

    tz = cfg.tz
    day = datetime.now(tz).date()
    at = lambda hh, mm, d=day: datetime.combine(d, time(hh, mm), tz)  # noqa: E731
    utc = lambda dt: dt.astimezone(timezone.utc)  # noqa: E731
    owner = types.User(id=999, first_name="Tashkilotchi", is_self=True)
    kard = types.User(id=104, first_name="Kardiolog", username="Kardiolog_Dr")
    stranger = types.User(id=777, first_name="Begona", username="begona")
    users = [types.User(id=101, first_name="Ali", last_name="Valiyev", username="ali"),
             types.User(id=102, first_name="Bobur", last_name="Karimov"),
             types.User(id=103, first_name="Dilnoza", last_name="Rahimova"), owner, kard]
    history = {
        101: [msg(1, utc(at(7, 0)), media=video(1)), msg(2, utc(at(7, 5)), "qadam", media=photo(2, 1080, 2340)),
              msg(3, utc(at(7, 6)), "kitob 20 bet", media=photo(3, 1200, 1600))],
        102: [msg(4, utc(at(8, 0)), media=video(4))],
        103: [],
    }
    old_dir, old_pause = service.REPORT_DIR, service.SYNC_PAUSE

    async def wait_idle(panel):
        for _ in range(500):
            if panel.busy is None and not panel.tasks:
                return
            await asyncio.sleep(0.01)
        raise Fail("tarqatish tugamadi")

    async def press(panel, sender, action="ok"):
        draft = panel.drafts[max(panel.drafts)]
        ev = FakeEvent(sender, data=f"bc:{action}:{draft.id}:{draft.nonce}".encode())
        await panel.on_callback(ev)
        return ev, draft

    async def press_rm(panel, sender, dkey, level, action="ok", nonce=None):
        """Eslatma rejasidagi «✅ Ha» / «❌ Yo'q» tugmasi."""
        nonce = nonce or panel.load_request(dkey, level)["nonce"]
        ev = FakeEvent(sender, data=f"rm:{action}:{dkey}:{level}:{nonce}".encode())
        await panel.on_callback(ev)
        return ev

    async def scenario(tmp: Path):
        store = Store(tmp / "p.db")
        try:
            await steps(store)
        finally:
            store.close()

    async def steps(store: Store):
        c = dataclasses.replace(cfg, mode="test", send_delay=(0, 0), report_to="me",
                                bot_admins=["@kardiolog_dr"], morning_report=time(8, 0))
        client = FakeClient(users, history)
        mon = service.Monitor(c, client, store, PhotoChecker(False, "x"))
        found = await mon.refresh_participants()
        mon.initialized = True
        check(sorted(u.id for u in found) == [101, 102, 103], "kardiolog (bot admini) ishtirokchilar ro'yxatiga kirmadi")
        set_now(c, at(12, 0))
        await mon.sync_day(day)
        bot = FakeBot(client)
        panel = ControlBot(c, mon, bot, owner_id=999)
        await panel.setup()
        mon.panel = panel

        await panel.on_message(FakeEvent(stranger, message=bmsg(1, 777, "Hammaga salom!")))
        check(bot.sent[-1][0] == 777 and "faqat" in bot.sent[-1][1] and not panel.drafts,
              "begona odam botdan foydalana olmaydi")

        await panel.on_message(FakeEvent(kard, message=bmsg(2, 104, "/start")))
        check("Hamma ishtirokchiga" in bot.sent[-1][1] and "TEST" in bot.sent[-1][1],
              "/start — yo'riqnoma (TEST belgisi bilan)")
        check(store.meta_get("bot_admin:kardiolog_dr") == "104", "kardiologning raqamli ID si eslab qolindi")

        await panel.on_message(FakeEvent(kard, message=bmsg(3, 104, "/holat")))
        h = bot.sent[-1][1]
        check("1 / 3" in h and "Bobur Karimov — 👣 Qadam, 📖 Kitob" in h and "Ali Valiyev" not in h,
              "/holat — kim hali topshirmagani")

        # TEST rejimi: matn -> «Yuborilsinmi?» -> Ha -> faqat Saved Messages ga namuna
        n0 = len(client.sent)
        bold = [types.MessageEntityBold(offset=0, length=6)]
        await panel.on_message(FakeEvent(kard, message=bmsg(4, 104, "Ertaga soat 7:00 da zoom bo'ladi", entities=bold)))
        check(len(panel.drafts) == 1 and bot.sent[-1][2] and "Yuborilsinmi?" in bot.sent[-1][1],
              "kardiolog xabari -> «Yuborilsinmi?» tugmalari")
        await press(panel, kard)
        await wait_idle(panel)
        sent = client.sent[n0:]
        check(sent and all(p == "me" for p, _, _ in sent), "TEST: ishtirokchilarga hech narsa ketmadi, faqat Saved Messages ga")
        check(sent[-1][1] == "Ertaga soat 7:00 da zoom bo'ladi" and client.sent_kw[-1].get("formatting_entities") == bold,
              "TEST: namunada kardiolog matni va formati o'zgarmagan")
        check("TEST" in bot.sent[-1][1] and "3 kishiga" in bot.sent[-1][1], "botda TEST natijasi ko'rsatildi")

        # LIVE: rasm + izoh -> 3 ishtirokchining har biriga
        c.mode = "live"
        n0 = len(client.sent)
        await panel.on_message(FakeEvent(kard, message=bmsg(5, 104, "Bugungi mashq", media=photo(50, 1280, 720))))
        _, draft = await press(panel, kard)
        again = FakeEvent(kard, data=f"bc:ok:{draft.id}:{draft.nonce}".encode())
        await panel.on_callback(again)
        await wait_idle(panel)
        sent = client.sent[n0:]
        check(sorted(getattr(p, "id", p) for p, _, _ in sent) == [101, 102, 103],
              "LIVE: rasm 3 ishtirokchining har biriga ketdi (kardiologning o'ziga emas)")
        check(all(t == "Bugungi mashq" and isinstance(f, types.MessageMediaPhoto) and f.photo.id == 50
                  for _, t, f in sent), "rasm va izoh o'zgarmadi")
        check(bot.forwards and bot.forwards[-1][0] == 999, "rasm avval tashkilotchi chatiga o'tkazildi")
        check("3 / 3" in bot.sent[-1][1], "botda natija: 3 / 3")
        check(again.answers and "allaqachon" in again.answers[-1], "tugmani ikkinchi marta bosish takror yubormaydi")

        # Albom
        n0 = len(client.sent)
        album = [bmsg(6, 104, "1-kun mashqlari", media=photo(60, 800, 600), grouped=9),
                 bmsg(7, 104, "", media=photo(61, 800, 600), grouped=9)]
        await panel.on_message(FakeEvent(kard, message=album[0]))
        check(not panel.drafts, "albom bo'laklari alohida-alohida so'ralmaydi")
        await panel.on_album(FakeEvent(kard, messages=album))
        await press(panel, kard)
        await wait_idle(panel)
        sent = client.sent[n0:]
        check(len(sent) == 3 and all(isinstance(f, list) and [m.photo.id for m in f] == [60, 61] for _, _, f in sent),
              "albom (2 ta rasm) har biriga bitta albom bo'lib ketdi")

        # Asosiy akkauntning o'zi yuborgan rasm qayta o'tkazilmaydi — u allaqachon bot bilan chatida bor
        n0, nf = len(client.sent), len(bot.forwards)
        own = bmsg(20, 999, "Ertangi reja", media=photo(80, 800, 600))
        client.history.setdefault(bot.me.username, []).append(own)
        await panel.on_message(FakeEvent(owner, message=own))
        await press(panel, owner)
        await wait_idle(panel)
        sent = client.sent[n0:]
        check(len(bot.forwards) == nf and sorted(getattr(p, "id", p) for p, _, _ in sent) == [101, 102, 103]
              and all(isinstance(f, types.MessageMediaPhoto) and f.photo.id == 80 for _, _, f in sent),
              "asosiy akkaunt yuborgan rasm qayta o'tkazilmasdan har biriga ketdi")

        # Bekor qilish, eski tugma, boshqa admin
        n0 = len(client.sent)
        await panel.on_message(FakeEvent(kard, message=bmsg(8, 104, "Xato yozdim")))
        ev, _ = await press(panel, kard, "no")
        check(len(client.sent) == n0 and ev.edited and "Bekor" in ev.edited[-1] and not panel.drafts,
              "«Bekor qilish» — hech kimga yuborilmadi")
        await panel.on_message(FakeEvent(kard, message=bmsg(9, 104, "Yangi xabar")))
        d = panel.drafts[max(panel.drafts)]
        stale = FakeEvent(kard, data=f"bc:ok:{d.id}:00000000".encode())
        await panel.on_callback(stale)
        await panel.on_callback(FakeEvent(owner, data=f"bc:ok:{d.id}:{d.nonce}".encode()))
        check(d.state == "new" and len(client.sent) == n0 and "eskirgan" in stale.answers[-1],
              "eski tugma ham, boshqa odam ham bu xabarni yubora olmaydi")
        panel.cancel_drafts(104)

        sticker = doc(70, "image/webp", [types.DocumentAttributeSticker(alt="😀", stickerset=types.InputStickerSetEmpty()),
                                         types.DocumentAttributeImageSize(w=512, h=512)])
        await panel.on_message(FakeEvent(kard, message=bmsg(10, 104, media=sticker)))
        check(not panel.drafts and "tarqatib bo'lmaydi" in bot.sent[-1][1], "stiker tarqatilmaydi")

        # LIVE kunlik hisobot bot orqali (kardiolog va tashkilotchi botda Start bosgan)
        await panel.on_message(FakeEvent(owner, message=bmsg(11, 999, "/start")))
        nb, nu = len(bot.sent), len(client.sent)
        set_now(c, at(23, 59))
        await mon.send_report(day)
        rep = bot.sent[nb:]
        check({ch for ch, *_ in rep} == {104, 999} and any("KUNLIK HISOBOT" in (t or "") for _, t, _, _ in rep),
              "LIVE: kunlik hisobot bot orqali kardiolog va tashkilotchiga ketdi")
        check(any(f for *_, f in rep) and len(client.sent) == nu, "hisobotga Excel qo'shildi, ishtirokchilarga hech narsa ketmadi")

        nb = len(bot.sent)
        await panel.on_message(FakeEvent(kard, message=bmsg(12, 104, "/hisobot")))
        check(any("oraliq" in (t or "") for _, t, _, _ in bot.sent[nb:]), "/hisobot — oraliq hisobot keldi")

        # Ertalabki hisobot ertasi kuni 08:05 da, bir marta
        store.meta_set("first_day:live", day.isoformat())
        store.set_action(day.isoformat(), "live:report", 0, "yuborildi")
        nb = len(bot.sent)
        set_now(c, at(8, 5, day + timedelta(days=1)))
        await mon.tick()
        morning = [(ch, t) for ch, t, _, _ in bot.sent[nb:] if "ERTALABKI" in (t or "")]
        check(len(morning) == 2 and {ch for ch, _ in morning} == {104, 999} and "Dilnoza Rahimova" in morning[0][1],
              "08:05 — ertalabki hisobot (kechagi yakun) ikkala adminga ketdi")
        nb = len(bot.sent)
        await mon.tick()
        check(not any("ERTALABKI" in (t or "") for _, t, _, _ in bot.sent[nb:]), "ertalabki hisobot takrorlanmadi")

        # Avtomatik javoblar: har bir tasdiqlovchidan bir marta ruxsat so'raladi
        asks = [(ch, b) for ch, t, b, _ in bot.sent if "AVTOMATIK JAVOBLAR" in (t or "")]
        check(len(asks) == 2 and {ch for ch, _ in asks} == {104, 999} and all(b for _, b in asks),
              "avtomatik javoblar uchun ruxsat bir marta so'raldi (tugmalar bilan)")
        ev = FakeEvent(stranger, data=b"ak:on")
        await panel.on_callback(ev)
        check(store.meta_get("acks_policy") is None and "faqat doktor" in ev.answers[-1],
              "begona odam javoblarni yoqa olmaydi")
        ev = FakeEvent(kard, data=b"ak:on")
        await panel.on_callback(ev)
        check(store.meta_get("acks_policy") == "on" and "yoqildi" in ev.edited[-1], "doktor ruxsat berdi — javoblar yoqildi")

        # Murojaat shakllari: /ismlar, /ism
        await panel.on_message(FakeEvent(kard, message=bmsg(21, 104, "/ismlar")))
        t = bot.sent[-1][1]
        check("Ali Valiyev → Ali aka" in t and "Dilnoza Rahimova → Dilnoza opa" in t, "/ismlar — «Ali aka», «Dilnoza opa»")
        await panel.on_message(FakeEvent(kard, message=bmsg(22, 104, "/ism 2 Bobur domla")))
        check(store.participant(102)["first_name"] == "Bobur domla" and "«Bobur domla»" in bot.sent[-1][1],
              "/ism 2 Bobur domla — murojaat o'zgardi")
        await mon.refresh_participants()
        check(store.participant(102)["first_name"] == "Bobur domla", "o'zgartirilgan murojaat papka yangilanganda saqlanadi")
        await panel.on_message(FakeEvent(kard, message=bmsg(23, 104, "/ism 2 -")))
        check(store.participant(102)["first_name"] == "Bobur aka", "/ism 2 - — avtomatik «Bobur aka» ga qaytdi")
        await panel.on_message(FakeEvent(kard, message=bmsg(24, 104, "/ism 9 X")))
        check("Masalan" in bot.sent[-1][1], "/ism noto'g'ri raqam bilan — yo'riqnoma")

        # Eslatma: avval botda reja, faqat «✅ Ha» dan keyin yuboriladi (LIVE)
        d1 = day + timedelta(days=1)
        k1 = d1.isoformat()
        n0, nb = len(client.sent), len(bot.sent)
        set_now(c, at(20, 1, d1))
        await mon.tick()
        plans = [(ch, t) for ch, t, _, _ in bot.sent[nb:] if "ESLATMA REJASI" in (t or "")]
        questions = [b for _, t, b, _ in bot.sent[nb:] if (t or "").startswith("❓")]
        check(len(client.sent) == n0, "20:01 — ishtirokchilarga hali hech narsa ketmadi")
        check({ch for ch, _ in plans} == {104, 999} and "Assalomu alaykum, Ali aka!" in plans[0][1]
              and "Dilnoza Rahimova" in plans[0][1], "eslatma rejasi (namuna matn + kimlarga) doktorga ko'rsatildi")
        check(len(questions) == 2 and all(questions), "«Yuboraymi?» savoli tugmalar bilan")
        ev = await press_rm(panel, stranger, k1, 1)
        check("faqat doktor" in ev.answers[-1] and panel.load_request(k1, 1)["state"] == "asked",
              "begona odam eslatmani tasdiqlay olmaydi")
        ev = await press_rm(panel, kard, k1, 1, nonce="00000000")
        check("eskirgan" in ev.answers[-1] and len(client.sent) == n0, "eski tugma ishlamaydi")
        await press_rm(panel, kard, k1, 1)
        await wait_idle(panel)
        sent = client.sent[n0:]
        check(sorted(getattr(p, "id", p) for p, _, _ in sent) == [101, 102, 103], "doktor «✅ Ha» bosgach eslatma 3 kishiga ketdi")
        check({t.split("\n")[0] for _, t, _ in sent} == {"Assalomu alaykum, Ali aka! 🙂", "Assalomu alaykum, Bobur aka! 🙂",
                                                          "Assalomu alaykum, Dilnoza opa! 🙂"},
              "har biriga o'z murojaati bilan: «Ali aka», «Bobur aka», «Dilnoza opa»")
        check(any("yuborildi: 3 kishiga" in t for _, _, t in bot.edits), "botda natija: 3 kishiga yuborildi")
        ev = await press_rm(panel, owner, k1, 1)
        check("allaqachon" in ev.answers[-1] and len(client.sent) == n0 + 3, "tugmani qayta bosish takror yubormaydi")
        nb = len(bot.sent)
        set_now(c, at(20, 2, d1))
        await mon.tick()
        check(not any("ESLATMA REJASI" in (t or "") for _, t, _, _ in bot.sent[nb:]), "20:02 — qayta so'ralmadi")

        # Javob bo'lmasa — muddati o'tadi, hech kimga yuborilmaydi
        n0 = len(client.sent)
        set_now(c, at(22, 1, d1))
        await mon.tick()
        check(panel.load_request(k1, 2)["state"] == "asked" and len(client.sent) == n0,
              "22:01 — ogohlantirish rejasi so'raldi, hali hech narsa ketmadi")
        set_now(c, at(23, 59, d1))
        await mon.tick()
        ev = await press_rm(panel, kard, k1, 2)
        check(panel.load_request(k1, 2)["state"] == "expired" and "muddati o'tgan" in ev.answers[-1]
              and any("muddati o'tdi" in t for _, _, t in bot.edits)
              and not any(getattr(p, "id", None) in (101, 102, 103) for p, _, _ in client.sent[n0:]),
              "javobsiz qolgan ogohlantirish kun oxirida yopildi — hech kimga ketmadi")

        # Faqat doktor tasdiqlaydi ([bot] approvers): tashkilotchi faqat ko'radi; «❌ Yo'q» — hech kimga ketmaydi
        c.bot_approvers = ["@kardiolog_dr"]
        d2 = day + timedelta(days=2)
        k2 = d2.isoformat()
        n0, nb = len(client.sent), len(bot.sent)
        set_now(c, at(20, 1, d2))
        await mon.tick()
        qs = [ch for ch, t, b, _ in bot.sent[nb:] if (t or "").startswith("❓") and b]
        waiting = [ch for ch, t, _, _ in bot.sent[nb:] if "Doktor tasdig'i kutilmoqda" in (t or "")]
        check(qs == [104] and waiting == [999], "tasdiqlash tugmalari faqat doktorga, tashkilotchi faqat ko'radi")
        ev = await press_rm(panel, owner, k2, 1)
        check("faqat doktor" in ev.answers[-1], "tashkilotchi eslatmani tasdiqlay olmaydi")
        await press_rm(panel, kard, k2, 1, "no")
        check(panel.load_request(k2, 1)["state"] == "rejected" and len(client.sent) == n0
              and any("rad etdi" in t for _, _, t in bot.edits)
              and any(ch == 999 and "rad etdi" in (t or "") for ch, t, _, _ in bot.sent[nb:]),
              "doktor «❌ Yo'q» — hech kimga yuborilmadi, tashkilotchiga ham aytildi")
        c.bot_approvers = []

        # TEST rejimi + bot: eslatma tasdiqlansa ham ishtirokchilarga ketmaydi, hisobot botga keladi
        c.mode = "test"
        d3 = day + timedelta(days=3)
        k3 = d3.isoformat()
        n0, nb = len(client.sent), len(bot.sent)
        set_now(c, at(20, 1, d3))
        await mon.tick()
        check((panel.load_request(k3, 1) or {}).get("state") == "asked", "TEST: eslatma rejasi botda so'raldi")
        await press_rm(panel, kard, k3, 1)
        await wait_idle(panel)
        check(len(client.sent) == n0, "TEST: «Ha» bosilsa ham hech kimga (Saved Messages ga ham) yuborilmadi")
        check(any("🧪 TEST" in t and "3 kishiga ketardi" in t for _, _, t in bot.edits), "botda TEST natijasi ko'rsatildi")
        await mon.send_report(d3)
        reps = [(ch, t) for ch, t, _, _ in bot.sent[nb:] if "KUNLIK HISOBOT" in (t or "")]
        check({ch for ch, _ in reps} == {104, 999} and "ishtirokchilarga hech narsa yuborilmagan" in reps[0][1]
              and len(client.sent) == n0, "TEST: kunlik hisobot botga keldi (Saved Messages ga emas)")

        # Botga kirish so'rovi: begona odam /start yozadi -> tasdiqlovchilarga tugmalar; ruxsatsiz hech narsa qila olmaydi
        nb = len(bot.sent)
        await panel.on_message(FakeEvent(stranger, message=bmsg(30, 777, "/start")))
        reqs = [(ch, t, b) for ch, t, b, _ in bot.sent[nb:] if "BOTGA KIRISH SO'ROVI" in (t or "")]
        check({ch for ch, _, _ in reqs} == {104, 999} and all(b for *_, b in reqs)
              and "«Begona» (@begona, ID 777)" in reqs[0][1], "begona /start — tasdiqlovchilarga kirish so'rovi")
        check(bot.sent[-1][0] == 777 and "yuborildi" in bot.sent[-1][1] and not panel.is_admin(stranger),
              "so'rovchiga «so'rovingiz yuborildi» — hali admin emas")
        nb = len(bot.sent)
        await panel.on_message(FakeEvent(stranger, message=bmsg(31, 777, "Salom")))
        check(not any("BOTGA KIRISH" in (t or "") for _, t, _, _ in bot.sent[nb:]), "so'rov takror yuborilmadi")
        acc = panel.load_access(777)
        ev = FakeEvent(stranger, data=f"ac:a:777:{acc['nonce']}".encode())
        await panel.on_callback(ev)
        check("faqat doktor" in ev.answers[-1] and not panel.is_admin(stranger), "o'ziga o'zi ruxsat bera olmaydi")
        ev = FakeEvent(owner, data=b"ac:a:777:00000000")
        await panel.on_callback(ev)
        check("eskirgan" in ev.answers[-1] and not panel.is_admin(stranger), "eski tugma ishlamaydi")
        nb = len(bot.sent)
        await panel.on_callback(FakeEvent(owner, data=f"ac:a:777:{acc['nonce']}".encode()))
        check(panel.is_admin(stranger) and 777 in panel.report_chats() and 777 in panel.approver_ids(),
              "«👤 Admin» — ruxsat berildi (doktor belgilanmagan: u ham tasdiqlay oladi)")
        check(any(ch == 777 and "Sizga ruxsat berildi" in (t or "") for ch, t, _, _ in bot.sent[nb:])
              and any("Admin qilindi" in t for _, _, t in bot.edits), "yangi adminga xabar, so'rov xabarlari yangilandi")

        # Doktor qo'shiladi: endi faqat u tasdiqlaydi, avtomatik javoblar haqidagi qaror unga qaytadi
        doctor = types.User(id=555, first_name="Mashhura", last_name="Sirojiddinovna", username="mashhura_dr")
        nb = len(bot.sent)
        await panel.on_message(FakeEvent(doctor, message=bmsg(32, 555, "/start")))
        reqs = {ch for ch, t, _, _ in bot.sent[nb:] if "BOTGA KIRISH SO'ROVI" in (t or "")}
        check(reqs == {104, 999, 777}, "doktorning so'rovi barcha tasdiqlovchilarga bordi")
        acc = panel.load_access(555)
        nb = len(bot.sent)
        await panel.on_callback(FakeEvent(stranger, data=f"ac:d:555:{acc['nonce']}".encode()))
        check(panel.approver_ids() == {555} and panel.approver_chats() == [555] and panel.is_approver(doctor)
              and not panel.is_approver(kard) and not panel.is_approver(owner), "«👩‍⚕️ Doktor» — endi faqat u tasdiqlaydi")
        check(store.meta_get("acks_policy") is None
              and any(ch == 555 and "AVTOMATIK JAVOBLAR" in (t or "") and b for ch, t, b, _ in bot.sent[nb:]),
              "avtomatik javoblar qarori doktorga qaytdi — undan so'raldi")

        # Doktor bo'lmagan admin xabari: avval doktorga ko'rsatiladi, faqat u «✅ Ha» desa tarqatiladi
        n0, nb, nf = len(client.sent), len(bot.sent), len(bot.forwards)
        await panel.on_message(FakeEvent(kard, message=bmsg(33, 104, "Ertaga ertalab 6:00 da yugurish")))
        check("Doktorga" in bot.sent[-1][1] and bot.sent[-1][2], "admin xabari: «Doktorga yuborish» tugmasi")
        ev, draft = await press(panel, kard)
        asks = [(ch, b) for ch, t, b, _ in bot.sent[nb:] if "yubormoqchi" in (t or "")]
        check(draft.state == "asked" and [ch for ch, _ in asks] == [555] and all(b for _, b in asks)
              and bot.forwards[nf:] == [(555, 1)] and len(client.sent) == n0
              and "Doktor tasdig'i kutilmoqda" in ev.edited[-1],
              "xabar doktorga ko'rsatildi, hali hech kimga yuborilmadi")
        ev = FakeEvent(kard, data=f"bc:ok:{draft.id}:{draft.nonce}".encode())
        await panel.on_callback(ev)
        check("faqat doktor" in ev.answers[-1] and draft.state == "asked", "admin o'z xabarini o'zi tasdiqlay olmaydi")
        await panel.on_callback(FakeEvent(doctor, data=f"bc:ok:{draft.id}:{draft.nonce}".encode()))
        await wait_idle(panel)
        sent = client.sent[n0:]
        check(sent and all(p == "me" for p, _, _ in sent) and sent[-1][1] == "Ertaga ertalab 6:00 da yugurish",
              "doktor «✅ Ha» — tarqatildi (TEST: faqat namuna)")
        check(any(ch == 555 and "Tasdiqlandi (" in t for ch, _, t in bot.edits)
              and any(ch == 104 and "TEST" in (t or "") for ch, t, _, _ in bot.sent[nb:]),
              "natija doktorga ham, yozgan adminga ham ko'rsatildi")
        n0 = len(client.sent)
        await panel.on_message(FakeEvent(kard, message=bmsg(34, 104, "Noto'g'ri xabar")))
        _, draft = await press(panel, kard)
        await panel.on_callback(FakeEvent(doctor, data=f"bc:no:{draft.id}:{draft.nonce}".encode()))
        check(len(client.sent) == n0 and draft.id not in panel.drafts
              and any(ch == 104 and "rad etdi" in t for ch, _, t in bot.edits),
              "doktor «❌ Yo'q» — hech kimga yuborilmadi, yozgan adminga aytildi")
        await panel.on_message(FakeEvent(kard, message=bmsg(35, 104, "Yana bir xabar")))
        _, draft = await press(panel, kard)
        await panel.on_message(FakeEvent(kard, message=bmsg(36, 104, "/bekor")))
        check(draft.id not in panel.drafts and "1 ta" in bot.sent[-1][1] and len(client.sent) == n0
              and any(ch == 555 and "bekor qildi" in t for ch, _, t in bot.edits),
              "/bekor — doktorga yuborilgan xabar ham bekor bo'ldi")

        # /adminlar: ro'yxat; olib tashlash tugmalari faqat doktorda
        await panel.on_message(FakeEvent(doctor, message=bmsg(37, 555, "/adminlar")))
        t, b = bot.sent[-1][1], bot.sent[-1][2]
        check("👩‍⚕️ Doktor (tasdiqlovchi): Mashhura Sirojiddinovna" in t and "👤 Admin: Begona" in t
              and "@kardiolog_dr" in t and "faqat doktor tasdiqlaydi" in t and b, "/adminlar — ro'yxat va tugmalar")
        await panel.on_message(FakeEvent(kard, message=bmsg(38, 104, "/adminlar")))
        check(bot.sent[-1][2] is None, "doktor bo'lmagan admin ro'yxatni tugmasiz ko'radi")
        ev = FakeEvent(doctor, data=b"ac:x:777:-")
        await panel.on_callback(ev)
        check(not panel.is_admin(stranger) and 777 not in panel.report_chats() and ev.edited,
              "doktor adminni olib tashladi")

        # Rad etilgan odam 24 soat qayta so'ray olmaydi
        intruder = types.User(id=666, first_name="Notanish")
        await panel.on_message(FakeEvent(intruder, message=bmsg(39, 666, "/start")))
        acc = panel.load_access(666)
        check(acc and acc["state"] == "asked" and [ch for ch, _ in acc["msgs"]] == [555], "so'rov faqat doktorga bordi")
        await panel.on_callback(FakeEvent(doctor, data=f"ac:n:666:{acc['nonce']}".encode()))
        nb = len(bot.sent)
        await panel.on_message(FakeEvent(intruder, message=bmsg(40, 666, "/start")))
        check(not panel.is_admin(intruder) and panel.load_access(666)["state"] == "rejected" and "faqat" in bot.sent[-1][1]
              and not any("BOTGA KIRISH" in (t or "") for _, t, _, _ in bot.sent[nb:]),
              "rad etilgan odam qayta so'rov yubora olmadi")

        # Botda doktor/admin qilingan odam ishtirokchi hisoblanmaydi
        client.users[555] = doctor
        found = await mon.refresh_participants()
        check(555 not in {u.id for u in found} and len(found) == 3, "doktor ishtirokchilar ro'yxatiga kirmadi")

    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            service.REPORT_DIR, service.SYNC_PAUSE = Path(tmp) / "reports", 0
            asyncio.run(scenario(Path(tmp)))
    finally:
        service.REPORT_DIR, service.SYNC_PAUSE = old_dir, old_pause


def test_onboard(cfg):
    print("9) Savollar shabloni (olmaganlarga)")
    from . import onboard
    day = datetime(2026, 12, 23, 7, 0, tzinfo=timezone.utc)  # 12:00 Toshkent
    u1 = types.User(id=501, first_name="Янги", last_name="Одам")
    u2 = types.User(id=502, first_name="Эски", last_name="Одам")
    u3 = types.User(id=503, first_name="Жавоб", last_name="Берган")
    u4 = types.User(id=504, first_name="Бошқа", last_name="Гап")
    hist = {
        502: [msg(2, day, "Ассалому алайкум! ... саволларга жавоб беринг", out=True)],
        503: [msg(3, day, "1. Исм-фамилиянгиз? Али")],
        504: [msg(4, day, "саволларга жавоб беринг дедингиз")],  # ishtirokchining gapi — hisoblanmaydi
    }

    async def scenario(live):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "t.db")
            client = FakeClient([u1, u2, u3, u4], hist)
            c = dataclasses.replace(cfg, mode="live", onboard_live=live, send_delay=(0, 0))
            mon = service.Monitor(c, client, store, PhotoChecker(False, c.ai_model))
            for u in (u1, u2, u3, u4):
                store.upsert_participant(u.id, tg.display_name(u), u.first_name, None, None)
                mon.users[u.id] = u
            now = day.astimezone(c.tz)
            r1 = await onboard.run(mon, now)
            sent1 = list(client.sent)
            r2 = await onboard.run(mon, now)
            meta = {uid: store.meta_get(f"onboard:qa:{uid}") for uid in (501, 502, 503, 504)}
            store.close()
            return r1, sent1, r2, client.sent, meta, client.sent_kw

    r1, sent1, r2, sent, meta, kw = asyncio.run(scenario(False))
    check(len(sent1) == 1 and sent1[0][0] == "me", "sinov rejimi: faqat «Избранное»ga reja, ishtirokchiga hech narsa")
    plan = sent1[0][1]
    check("Янги" in plan and "Бошқа" in plan and "Эски" not in plan and "Жавоб" not in plan, "rejada faqat olmaganlar: " + r1)
    check(len(sent) == 1, "reja kuniga bir marta")

    r1, sent1, r2, sent, meta, kw = asyncio.run(scenario(True))
    to = sorted((getattr(p, "id", p), t) for p, t, _ in sent1)
    check(to == [(501, "FWD [28, 29]"), (504, "FWD [28, 29]")], f"jonli: faqat olmaganlarga shablon + audio — {to}")
    check(all(k.get("drop_author") for k in kw), "Переслать: yuboruvchi nomi yashirin")
    check(len(sent) == len(sent1) and r2 == "savollar shabloni: hammada bor", "ikkinchi marta hech kimga qayta ketmadi")
    check(meta[502] == "had" and meta[503] == "had" and meta[501].startswith("sent:"), "meta: had / sent")

def test_gift(cfg):
    print("10) Sovg'alar: PDF kundalik va doktor ovozi")
    from . import diary, gift
    pdf = diary.make_pdf("Баходир ака")
    check(pdf.startswith(b"%PDF") and len(pdf) > 5000, f"PDF kundalik yasaldi ({len(pdf) // 1024} KB)")
    now = datetime(2026, 12, 23, 7, 0, tzinfo=timezone.utc)  # 12:00 Toshkent
    old = (now - timedelta(days=10)).isoformat()
    mid = (now - timedelta(days=4)).isoformat()
    new = now.isoformat()
    u1, u2, u3 = (types.User(id=601, first_name="Эски"), types.User(id=602, first_name="Ўрта"),
                  types.User(id=603, first_name="Янги"))
    vmsg = msg(900, now - timedelta(minutes=1), media=voice(900), out=True)
    reply = msg(901, now, "Совға")
    reply.reply_to = types.MessageReplyHeader(reply_to_msg_id=900)
    hist = {"me": [vmsg, reply]}

    async def scenario(live, days_shift=0):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "t.db")
            client = FakeClient([u1, u2, u3], hist)
            c = dataclasses.replace(cfg, mode="live", gift_live=live, send_delay=(0, 0))
            mon = service.Monitor(c, client, store, PhotoChecker(False, c.ai_model))
            for u, fs in ((u1, old), (u2, mid), (u3, new)):
                store.upsert_participant(u.id, u.first_name, u.first_name, None, None)
                store.db.execute("UPDATE participants SET first_seen=? WHERE user_id=?", (fs, u.id))
                mon.users[u.id] = u
            store.db.commit()
            t = now.astimezone(c.tz)
            r1 = await gift.run(mon, t)
            s1 = list(client.sent)
            r2 = await gift.run(mon, t)
            s2 = client.sent[len(s1):]
            r3 = await gift.run(mon, t + timedelta(days=1))
            s3 = client.sent[len(s1) + len(s2):]
            store.close()
            return r1, s1, s2, s3

    r1, s1, s2, s3 = asyncio.run(scenario(False))
    check(not s1 and "o'chiq" in r1, "live = false: hech kimga hech narsa")
    r1, s1, s2, s3 = asyncio.run(scenario(True))
    pdfs = sorted(getattr(p, "id", p) for p, cap, f in s1 if f is not None and getattr(f, "name", "").endswith(".pdf"))
    check(pdfs == [601, 602], f"kundalik 3-kundan oshganlarga (yangi qo'shilgan hali olmaydi) — {pdfs}")
    check(any(p == "me" and "Совға овози қабул" in (t or "") for p, t, _ in s1), "«Совға» javobi topildi, doktorga tasdiq")
    check(not [x for x in s2 if x[0] != "me"], "o'sha kuni qayta hech narsa ketmadi")
    fw = sorted(getattr(p, "id", p) for p, t, _ in s3 if str(t).startswith("FWD"))
    check(fw == [601], f"ertasi kuni ovoz faqat 7-kundan oshganga — {fw}")


def run_selftest() -> int:
    try:
        cfg = test_config()
        now = datetime.now(timezone.utc)
        test_classify(cfg, now)
        test_status(cfg, cfg.today())
        test_names()
        test_split()
        test_ai()
        test_scheduler(cfg)
        test_panel(cfg)
        test_onboard(cfg)
        test_gift(cfg)
    except Fail as exc:
        print(f"\n❌ SINOV O'TMADI: {exc}")
        return 1
    print("\n✅ Barcha ichki sinovlar o'tdi.")
    return 0
