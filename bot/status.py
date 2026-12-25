"""Kunlik holatni hisoblash, xabar matnlari va kardiolog uchun hisobot."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from .config import TASK_LABEL, TASK_PLAIN, TASK_SHORT, Config

WEEKDAYS = ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"]


@dataclass
class DayStatus:
    user_id: int
    name: str
    first_name: str
    username: str | None
    required: list[str]
    done: dict[str, str] = field(default_factory=dict)  # vazifa -> "aniq" | "taxminiy"
    steps: int | None = None
    low_steps: bool = False
    messages: int = 0
    book: bool = False  # bugun kitob (audio/video/izoh) yuborganmi — talab qilinmasa ham kuzatiladi

    @property
    def missing(self) -> list[str]:
        return [t for t in self.required if t not in self.done]

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def nothing(self) -> bool:
        return not self.done


def compute_status(cfg: Config, day: date, participant, subs) -> DayStatus:
    required = cfg.required_for(day)
    st = DayStatus(
        user_id=participant["user_id"],
        name=participant["name"],
        first_name=participant["first_name"] or "",
        username=participant["username"],
        required=required,
        messages=len(subs),
    )
    unknown_photos = []
    for s in subs:
        task = s["task"]
        if task == "kitob":
            st.book = True
        if task in required:
            st.done.setdefault(task, "aniq")
            if task == "qadam" and s["steps"]:
                st.steps = max(st.steps or 0, s["steps"])
        elif s["kind"] == "photo" and task is None and s["method"] == "pending":
            unknown_photos.append(s)

    # Turi aniqlanmagan rasm (AI o'chiq, izohsiz) faqat qadam vazifasini taxminan yopadi.
    # Kitob uchun aniq belgi kerak: izohdagi so'z yoki AI tekshiruvi.
    if unknown_photos and "qadam" in required and "qadam" not in st.done:
        st.done["qadam"] = "taxminiy"

    if (cfg.min_steps and st.done.get("qadam") == "aniq" and st.steps is not None
            and st.steps < cfg.min_steps):
        del st.done["qadam"]
        st.low_steps = True
    return st


# ---------------- matnlar ----------------
def _pick(template: str, st: DayStatus, cfg: Config, key: str) -> str:
    """Matnda bir nechta variant bo'lsa («---» qatori bilan ajratilgan), har kuni va har odamga boshqasini tanlaydi."""
    variants = [v.strip() for v in re.split(r"(?m)^\s*---\s*$", template) if v.strip()]
    if len(variants) <= 1:
        return template
    # Har kuni har bir odamga navbatdagi variant: kecha bilan bugun hech qachon bir xil bo'lmaydi
    shift = sum(f"{st.user_id}|{key}".encode())
    return variants[(cfg.today().toordinal() + shift) % len(variants)]


# Doktor so'rovi: ba'zi odamlardan kitob so'ralmaydi (ro'yxat — bot/people.py).
BOOK_NO_ASK: tuple = ()  # bot/people.py (shifrlangan private.enc)
# vaqtincha: shu sanagacha (shu kun kirmaydi) kitob so'ralmaydi
BOOK_NO_ASK_UNTIL: dict = {}  # names -> "YYYY-MM-DD" (shu kungacha), bot/people.py
BOOK_NO_ASK_IDS: set[int] = set()  # «Избранное»dan qo'shilganlar (bot/assistant.py, meta `no_book:<id>`)


def book_line(cfg: Config, st: DayStatus) -> str:
    """Kitob tinglaganlarni rag'batlantirish, tinglamaganlarni mehr bilan undash (texts.toml: kitob_bor / kitob_yoq)."""
    key = "kitob_bor" if st.book else "kitob_yoq"
    who = f"{st.name} {st.first_name}".lower()
    today = cfg.now().date().isoformat()
    temp = any(today < until and any(n in who for n in names) for names, until in BOOK_NO_ASK_UNTIL.items())
    if not st.book and (temp or st.user_id in BOOK_NO_ASK_IDS or any(n in who for n in BOOK_NO_ASK)):
        return ""  # doktor so'rovi: bu odamdan kitob so'ralmaydi
    tpl = cfg.texts.get(key, "")
    return _render(_pick(tpl, st, cfg, key), ism=greeting_name(st)) if tpl else ""


def _render(template: str, **values) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), template).strip()


def _bullets(st: DayStatus, cfg: Config) -> str:
    lines = []
    for t in st.missing:
        label = P_LABEL[t]
        if t == "qadam" and st.low_steps and st.steps:
            label += f" — бугун {fmt_int(st.steps)}, керак {fmt_int(cfg.min_steps)}"
        lines.append(f"• {label}")
    return "\n".join(lines)


def inline(tasks: list[str]) -> str:
    return ", ".join(TASK_SHORT[t] for t in tasks)


# Ishtirokchilarga boradigan xabarlarda — doktor yozadigan kirill yozuvida
P_LABEL = {"video": "🎥 Юрган видео", "qadam": "👣 Шагомер расми", "kitob": "📖 Китоб"}


def p_inline(tasks: list[str]) -> str:
    return ", ".join(P_LABEL[t] for t in tasks)


def fmt_int(n: int | None) -> str:
    return f"{n:,}".replace(",", " ") if n is not None else "—"


def greeting_name(st: DayStatus) -> str:
    """Murojaat: «Баходир ака», «Dilnoza opa» (bazadagi first_name — names.address natijasi)."""
    return st.first_name or "ҳурматли иштирокчи"


def reminder_text(cfg: Config, st: DayStatus, level: int, total_levels: int) -> str:
    key = "ogohlantirish" if level >= total_levels else "eslatma"
    return _render(
        _pick(cfg.texts[key], st, cfg, key),
        ism=greeting_name(st),
        qolgan=_bullets(st, cfg),
        qolgan_qisqa=p_inline(st.missing),
        muddat=cfg.deadline.strftime("%H:%M"),
        jarima=cfg.money(cfg.fine_for(len(st.missing))),
        kitob=book_line(cfg, st),
    )


def ack_text(cfg: Config, st: DayStatus) -> str:
    done = [t for t in st.required if t in st.done]
    if st.book and "kitob" not in done:
        done.append("kitob")
    values = dict(
        ism=greeting_name(st),
        qabul=p_inline(done),
        qolgan=_bullets(st, cfg),
        qolgan_qisqa=p_inline(st.missing),
        muddat=cfg.deadline.strftime("%H:%M"),
        jarima=cfg.money(cfg.fine_for(len(st.missing))),
        kitob=book_line(cfg, st),
    )
    key = "hammasi" if st.complete else "qabul"
    return _render(_pick(cfg.texts[key], st, cfg, key), **values)


def _pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "0%"


def report_text(cfg: Config, day: date, statuses: list[DayStatus],
                totals: dict[int, tuple[float, int]], late: bool = False, note: str = "") -> str:
    n = len(statuses)
    required = cfg.required_for(day)
    full = [s for s in statuses if s.complete]
    partial = [s for s in statuses if not s.complete and not s.nothing]
    nothing = [s for s in statuses if s.nothing and not s.complete]

    lines = ["📊 CHALLENGE — KUNLIK HISOBOT"]
    head = f"📅 {day:%d.%m.%Y}, {WEEKDAYS[day.weekday()]}"
    if cfg.challenge_start and day >= cfg.challenge_start:
        head += f" · {(day - cfg.challenge_start).days + 1}-kun"
    lines.append(head)
    if late:
        lines.append("(kompyuter o'chiq bo'lgani uchun kechikib yuborildi)")
    if note:
        lines.append(note)
    lines += [
        "",
        f"👥 Ishtirokchilar: {n}",
        f"✅ To'liq bajardi: {len(full)} ({_pct(len(full), n)})",
        f"🟡 Qisman bajardi: {len(partial)}",
        f"❌ Hech narsa yubormadi: {len(nothing)}",
        "",
        "Vazifalar bo'yicha:",
    ]
    for t in required:
        count = sum(1 for s in statuses if t in s.done)
        extra = ""
        if t == "qadam":
            vals = [s.steps for s in statuses if s.steps]
            if vals:
                extra = f" · o'rtacha {fmt_int(sum(vals) // len(vals))} qadam"
        lines.append(f"{TASK_SHORT[t]} — {count}/{n}{extra}")

    def fine_suffix(s: DayStatus) -> str:
        total = totals.get(s.user_id)
        today_fine = cfg.fine_for(len(s.missing))
        if total and total[0] > today_fine:
            return f" (jami jarima: {cfg.money(total[0])})"
        return ""

    if partial:
        lines += ["", "🟡 Qisman bajarganlar:"]
        for i, s in enumerate(partial, 1):
            low = " (qadam kam)" if s.low_steps else ""
            lines.append(f"{i}. {s.name} — yo'q: {inline(s.missing)}{low}{fine_suffix(s)}")
    if nothing:
        lines += ["", "❌ Hech narsa yubormaganlar:"]
        for i, s in enumerate(nothing, 1):
            lines.append(f"{i}. {s.name}{fine_suffix(s)}")

    fined = partial + nothing
    if fined:
        total_today = sum(cfg.fine_for(len(s.missing)) for s in fined)
        lines += ["", f"💸 Bugungi jarima: {len(fined)} kishi, jami {cfg.money(total_today)}"]

    top = sorted((s for s in statuses if s.steps), key=lambda s: -s.steps)[:3]
    if top:
        lines += ["", "🏆 Eng ko'p qadam: " + "; ".join(f"{s.name} — {fmt_int(s.steps)}" for s in top)]

    approx = [s for s in statuses if "taxminiy" in s.done.values()]
    if approx:
        lines += ["", f"ℹ️ {len(approx)} kishida rasm turi avtomatik aniqlanmadi — taxminiy hisoblandi."]
    return "\n".join(lines)


def status_brief(cfg: Config, day: date, statuses: list[DayStatus], when: datetime) -> str:
    """Bot uchun qisqa holat: kim hali to'liq topshirmagan."""
    required = cfg.required_for(day)
    full = [s for s in statuses if s.complete]
    owe = [s for s in statuses if not s.complete]
    lines = [
        f"📋 Bugungi holat — {when:%d.%m.%Y %H:%M}",
        f"Vazifalar: {inline(required)} · muddat {cfg.deadline:%H:%M}",
        f"✅ To'liq topshirganlar: {len(full)} / {len(statuses)}",
    ]
    if owe:
        lines += ["", f"⏳ Hali to'liq topshirmaganlar ({len(owe)}):"]
        lines += [f"{i}. {s.name} — {inline(s.missing)}" for i, s in enumerate(owe, 1)]
    elif statuses:
        lines += ["", "🎉 Hamma bugungi vazifalarni topshirdi!"]
    return "\n".join(lines)


def morning_text(cfg: Config, yday: date, statuses: list[DayStatus], today_required: list[str],
                 with_commands: bool = False) -> str:
    """Ertalabki qisqa hisobot: kechagi kun yakuni va bugungi vazifalar."""
    n = len(statuses)
    full = sum(1 for s in statuses if s.complete)
    partial = sum(1 for s in statuses if not s.complete and not s.nothing)
    nothing = sum(1 for s in statuses if s.nothing and not s.complete)
    fined = [s for s in statuses if s.missing]
    lines = [
        "🌅 ERTALABKI HISOBOT",
        f"📅 Kecha — {yday:%d.%m.%Y}, {WEEKDAYS[yday.weekday()]}:",
        f"👥 {n} ishtirokchi · ✅ {full} to'liq ({_pct(full, n)}) · 🟡 {partial} qisman · ❌ {nothing} hech narsa",
    ]
    if fined:
        total = sum(cfg.fine_for(len(s.missing)) for s in fined)
        lines.append(f"💸 Jarima: {len(fined)} kishi, jami {cfg.money(total)}")
        lines += ["", "Kecha to'liq topshirmaganlar:"]
        lines += [f"{i}. {s.name} — yo'q: {inline(s.missing)}" for i, s in enumerate(fined, 1)]
    lines += ["", f"📌 Bugun kerak: {inline(today_required)} · muddat {cfg.deadline:%H:%M}"]
    if with_commands:
        lines.append("Batafsil: /kecha · Bugungi holat: /holat")
    return "\n".join(lines)


def status_table(cfg: Config, day: date, statuses: list[DayStatus]) -> str:
    """Terminal uchun qisqa jadval."""
    required = cfg.required_for(day)
    head = f"{'#':>3}  {'Ism':<28} " + " ".join(f"{TASK_PLAIN[t]:<9}" for t in required) + "  Qadam soni"
    rows = [head, "-" * len(head)]
    for i, s in enumerate(statuses, 1):
        cells = []
        for t in required:
            mark = s.done.get(t)
            cells.append(f"{('ha' if mark == 'aniq' else 'ha?' if mark else 'YOQ'):<9}")
        rows.append(f"{i:>3}  {s.name[:28]:<28} " + " ".join(cells) + f"  {fmt_int(s.steps)}")
    full = sum(1 for s in statuses if s.complete)
    rows.append("-" * len(head))
    rows.append(f"Jami: {len(statuses)} | to'liq: {full} | qarzdor: {len(statuses) - full}"
                "   (ha? = rasm turi taxminiy aniqlangan)")
    return "\n".join(rows)


def write_excel(path: Path, cfg: Config, day: date, statuses: list[DayStatus],
                totals: dict[int, tuple[float, int]]) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    required = cfg.required_for(day)
    wb = Workbook()
    ws = wb.active
    ws.title = day.strftime("%d.%m.%Y")
    title = f"Challenge hisoboti — {day:%d.%m.%Y}, {WEEKDAYS[day.weekday()]}"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([])
    header = ["№", "Ism", "Username", *[TASK_PLAIN[t] for t in required], "Qadam soni", "Holat",
              "Bugungi jarima", "Jami jarima"]
    ws.append(header)
    for cell in ws[3]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    green = PatternFill("solid", fgColor="C6EFCE")
    yellow = PatternFill("solid", fgColor="FFEB9C")
    red = PatternFill("solid", fgColor="FFC7CE")
    first_task_col = 4
    for i, s in enumerate(statuses, 1):
        marks = []
        for t in required:
            m = s.done.get(t)
            marks.append("✅" if m == "aniq" else "✅ (taxminiy)" if m else "❌")
        holat = "To'liq" if s.complete else ("Hech narsa" if s.nothing else "Qisman")
        today_fine = cfg.fine_for(len(s.missing))
        total = totals.get(s.user_id, (0.0, 0))[0]
        ws.append([i, s.name, f"@{s.username}" if s.username else "", *marks,
                   s.steps if s.steps else "", holat,
                   cfg.money(today_fine) if today_fine else "", cfg.money(total) if total else ""])
        row = ws.max_row
        for j, t in enumerate(required):
            ws.cell(row=row, column=first_task_col + j).fill = green if t in s.done else red
        ws.cell(row=row, column=first_task_col + len(required) + 1).fill = (
            green if s.complete else red if s.nothing else yellow)

    widths = [5, 28, 18, *[14] * len(required), 12, 12, 14, 12]
    for idx, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.freeze_panes = "C4"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
