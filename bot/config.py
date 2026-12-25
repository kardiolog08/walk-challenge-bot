"""Sozlamalar (config.toml, texts.toml), maxfiy ma'lumotlar va fayl yo'llari."""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = ROOT / "config.toml"
TEXTS_PATH = ROOT / "texts.toml"
SECRETS_PATH = DATA_DIR / "secrets.json"
SESSION_PATH = DATA_DIR / "telegram"  # Telethon ".session" qo'shimchasini o'zi qo'shadi
BOT_SESSION_PATH = DATA_DIR / "controlbot"  # kardiolog uchun boshqaruv botining sessiyasi
DB_PATH = DATA_DIR / "challenge.db"
LOG_DIR = DATA_DIR / "logs"
REPORT_DIR = DATA_DIR / "reports"

TASKS = ("video", "qadam", "kitob")
TASK_LABEL = {"video": "🎥 Video", "qadam": "👣 Qadam (shagomer)", "kitob": "📖 Kitob"}
TASK_SHORT = {"video": "🎥 Video", "qadam": "👣 Qadam", "kitob": "📖 Kitob"}
TASK_PLAIN = {"video": "Video", "qadam": "Qadam", "kitob": "Kitob"}

DEFAULT_TEXTS = {
    "eslatma": (
        "Assalomu alaykum, {ism}! 🙂\n"
        "Bugungi challenge vazifalaridan hali quyidagilar kelmadi:\n"
        "{qolgan}\n\n"
        "Iltimos, soat {muddat} gacha yuborib qo'ying. "
        "Vazifa topshirilmasa, {jarima} jarima (shtraf) yoziladi."
    ),
    "ogohlantirish": (
        "⚠️ {ism}, ogohlantirish!\n"
        "Bugungi vazifalardan hali yuborilmagan:\n"
        "{qolgan}\n\n"
        "Soat {muddat} gacha yubormasangiz, challenge qoidasiga ko'ra "
        "{jarima} jarima (shtraf) yoziladi."
    ),
    "qabul": "✅ Rahmat, {ism}! Qabul qilindi: {qabul}\n⏳ Bugun yana kerak: {qolgan_qisqa}",
    "hammasi": "✅ Rahmat, {ism}! Bugungi barcha vazifalar qabul qilindi: {qabul} 💪",
}


class ConfigError(Exception):
    """Sozlamalarda xato bo'lsa."""


def _hhmm(value, field: str) -> time:
    try:
        h, m = str(value).strip().split(":")
        return time(int(h), int(m))
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(
            f"{field}: vaqt 'SS:DD' ko'rinishida bo'lishi kerak, masalan \"20:00\" (yozilgan: {value!r})"
        ) from exc


def _date(value, field: str) -> date | None:
    value = str(value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ConfigError(
            f"{field}: sana 'YYYY-MM-DD' ko'rinishida bo'lishi kerak (yozilgan: {value!r})"
        ) from exc


@dataclass
class Config:
    mode: str
    folder: str
    exclude: list[str]
    tz: ZoneInfo
    reminders: list[time]
    deadline: time
    report_time: time
    required: list[str]
    task_from: dict[str, date | None]
    min_steps: int
    voice_counts_as_book: bool
    book_text_min_chars: int
    fine_amount: float
    fine_currency: str
    fine_per: str
    auto_ack: bool
    ack_delay: int
    report_to: str
    challenge_start: date | None
    attach_excel: bool
    ai_enabled: bool
    ai_model: str
    send_delay: tuple[float, float]
    texts: dict[str, str]
    bot_admins: list[str]
    morning_report: time | None
    approve: bool = True  # ishtirokchiga boradigan eslatma va javoblar doktor tasdiqlagandan keyingina
    bot_approvers: list[str] = field(default_factory=list)  # bo'sh — istalgan bot admini tasdiqlay oladi
    onboard_live: bool = False  # [onboard] live — yangi ishtirokchilarga darslik (bot/onboard.py)
    gift_live: bool = False  # [gift] live — sovg'alar: PDF kundalik, doktor ovozi (bot/gift.py)

    @property
    def live(self) -> bool:
        return self.mode == "live"

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()

    def local_date(self, dt_utc: datetime) -> date:
        return dt_utc.astimezone(self.tz).date()

    def day_bounds_utc(self, day: date) -> tuple[datetime, datetime]:
        start = datetime.combine(day, time(0, 0), self.tz)
        end = datetime.combine(day + timedelta(days=1), time(0, 0), self.tz)
        return start.astimezone(timezone.utc), end.astimezone(timezone.utc)

    def required_for(self, day: date) -> list[str]:
        out = []
        for task in self.required:
            start = self.task_from.get(task)
            if start is None or day >= start:
                out.append(task)
        return out

    def fine_for(self, missing_count: int) -> float:
        if missing_count <= 0:
            return 0.0
        return self.fine_amount * (missing_count if self.fine_per == "task" else 1)

    def money(self, amount: float) -> str:
        num = int(amount) if float(amount).is_integer() else round(amount, 2)
        if self.fine_currency in ("$", "€", "£"):
            return f"{self.fine_currency}{num}"
        return f"{num} {self.fine_currency}"

    def fine_text(self) -> str:
        return self.money(self.fine_amount)


def load_config() -> Config:
    if not CONFIG_PATH.exists():
        raise ConfigError(f"{CONFIG_PATH.name} topilmadi ({CONFIG_PATH})")
    try:
        with open(CONFIG_PATH, "rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"config.toml faylida yozuv xatosi: {exc}") from exc

    texts = dict(DEFAULT_TEXTS)
    if TEXTS_PATH.exists():
        try:
            with open(TEXTS_PATH, "rb") as fh:
                user_texts = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"texts.toml faylida yozuv xatosi: {exc}") from exc
        texts.update({k: str(v).strip() for k, v in user_texts.items() if str(v).strip()})

    tg = raw.get("telegram", {})
    sch = raw.get("schedule", {})
    tasks = raw.get("tasks", {})
    fine = raw.get("fine", {})
    replies = raw.get("replies", {})
    report = raw.get("report", {})
    ai = raw.get("ai", {})
    limits = raw.get("limits", {})
    bot = raw.get("bot", {})

    mode = str(raw.get("mode", "test")).strip().lower()
    if mode not in ("test", "live"):
        raise ConfigError('mode faqat "test" yoki "live" bo\'lishi mumkin')

    required = [str(t).strip().lower() for t in tasks.get("required", list(TASKS))]
    unknown = [t for t in required if t not in TASKS]
    if unknown:
        raise ConfigError(f"tasks.required: noma'lum vazifa {unknown}. Mumkin bo'lganlari: {list(TASKS)}")
    if not required:
        raise ConfigError("tasks.required bo'sh bo'lmasligi kerak")

    try:
        tz = ZoneInfo(str(sch.get("timezone", "Asia/Tashkent")))
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"schedule.timezone noto'g'ri: {sch.get('timezone')!r}") from exc

    reminders = sorted(_hhmm(v, "schedule.reminders") for v in sch.get("reminders", ["20:00", "22:00"]))
    report_time = _hhmm(sch.get("report_time", "23:59"), "schedule.report_time")
    late = [r.strftime("%H:%M") for r in reminders if r >= report_time]
    if late:
        raise ConfigError(
            f"Eslatma vaqtlari {late} hisobot vaqtidan ({report_time:%H:%M}) oldin bo'lishi kerak"
        )

    delay = limits.get("send_delay_seconds", [4, 9])
    try:
        lo, hi = float(delay[0]), float(delay[1])
    except Exception as exc:  # noqa: BLE001
        raise ConfigError("limits.send_delay_seconds ikki sondan iborat bo'lishi kerak, masalan [4, 9]") from exc

    fine_per = str(fine.get("per", "day")).strip().lower()
    if fine_per not in ("day", "task"):
        raise ConfigError('fine.per faqat "day" yoki "task" bo\'lishi mumkin')

    morning = str(bot.get("morning_report", "08:00") or "").strip()
    morning_report = _hhmm(morning, "bot.morning_report") if morning else None
    if morning_report is not None and morning_report >= report_time:
        raise ConfigError("bot.morning_report kechki hisobot vaqtidan (schedule.report_time) oldin bo'lishi kerak")

    return Config(
        mode=mode,
        folder=str(tg.get("folder", "Challenge")).strip(),
        exclude=[str(x).strip() for x in tg.get("exclude", []) if str(x).strip()],
        tz=tz,
        reminders=reminders,
        deadline=_hhmm(sch.get("deadline", "23:59"), "schedule.deadline"),
        report_time=report_time,
        required=required,
        task_from={t: _date(tasks.get(f"{t}_from", ""), f"tasks.{t}_from") for t in TASKS},
        min_steps=int(tasks.get("min_steps", 0) or 0),
        voice_counts_as_book=bool(tasks.get("voice_counts_as_book", True)),
        book_text_min_chars=max(0, int(tasks.get("book_text_min_chars", 0) or 0)),
        fine_amount=float(fine.get("amount", 50)),
        fine_currency=str(fine.get("currency", "$")),
        fine_per=fine_per,
        auto_ack=bool(replies.get("auto_ack", True)),
        ack_delay=max(10, int(replies.get("ack_delay_seconds", 90))),
        report_to=str(report.get("send_to", "me")).strip() or "me",
        challenge_start=_date(report.get("challenge_start", ""), "report.challenge_start"),
        attach_excel=bool(report.get("attach_excel", True)),
        ai_enabled=bool(ai.get("enabled", True)),
        ai_model=str(ai.get("model", "claude-opus-5-5")).strip(),
        send_delay=(min(lo, hi), max(lo, hi)),
        texts=texts,
        bot_admins=[str(x).strip() for x in bot.get("admins", []) if str(x).strip()],
        morning_report=morning_report,
        approve=bool(bot.get("approve", True)),
        bot_approvers=[str(x).strip() for x in bot.get("approvers", []) if str(x).strip()],
        onboard_live=bool(raw.get("onboard", {}).get("live", False)),
        gift_live=bool(raw.get("gift", {}).get("live", False)),
    )


def load_secrets() -> dict:
    if not SECRETS_PATH.exists():
        return {}
    try:
        return json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_secrets(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SECRETS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
