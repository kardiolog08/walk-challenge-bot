"""Oylik ko'rsatkichlar (doktor 2026-12-19).

- Har oyning 1-kuni ertalab har bir ishtirokchidan 3 ta ko'rsatkich so'raladi: ertalabki tinch holatdagi bosim,
  vazn, o'tgan oydagi o'rtacha kunlik qadam. Xabar oxirida ruxsat haqidagi gap va 103 haqida ogohlantirish.
- Javoblar har tekshiruvda chatdan o'qiladi (Gemini, bo'lmasa oddiy qoidalar) va `metrics` jadvaliga yoziladi:
  ism, sana, bosim, vazn, qadam. Hammasi kelgach ishtirokchiga qisqa «rahmat».
- Bosim ≥180/110 yoki ko'krak og'rig'i / nafas qisishi / hushdan ketish yozilsa — «Rahmat» o'rniga bemorning o'ziga
  darhol «Бу шошилинч ҳолат бўлиши мумкин. Ҳозир 103 га қўнғироқ қилинг.», keyin doktorga «Избранное»ga.
- Har oyning 3-kuni (09:00 dan) doktorga umumiy xulosa + Excel jadval (barcha oylar).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, datetime, time
from pathlib import Path

from .config import REPORT_DIR
from .status import compute_status, greeting_name
from .voice import api_key

log = logging.getLogger("monthly")

ASK_FROM, ASK_TO = time(7, 30), time(20, 0)
SUMMARY_DAY, SUMMARY_FROM = 3, time(9, 0)
COLLECT_DAYS = 10  # oyning 10-kunigacha javoblar o'qiladi
HIGH = (180, 110)  # shoshilinch: doktorga darhol
RAISED = (140, 90)  # xulosada belgilanadi

ASK_TEXT = """Ассалому алайкум, {ism}! 🙂 Янги ой муборак!
Ой бошида 3 та кўрсаткичингизни юбориб қўйинг:
1️⃣ Қон босими — эрталаб, тинч ҳолатда (масалан: 125/80)
2️⃣ Вазн (кг)
3️⃣ Ўтган ойдаги ўртача кунлик қадам сони

Натижангизни бошқаларни илҳомлантириш учун ишлатишдан олдин рухсатингизни сўраймиз.
❗️ Кўкракда оғриқ ёки жуда юқори босим бўлса — дарҳол 103 га қўнғироқ қилинг."""

# Doktor 2026-12-19: qizil belgi bo'lsa «Rahmat» o'rniga bemorning o'ziga darhol shu xabar, keyin doktorga.
from .redflag import FLAGS, URGENT_TEXT, escalate  # noqa: E402  (umumiy: kundalik xabarlar bilan bitta)

THANKS = "Раҳмат, {ism}! Кўрсаткичларингиз қабул қилинди ❤️ Давом этамиз, тўхтамаймиз 💪"

PROMPT = """Иштирокчи шифокорга ой бошида 3 та кўрсаткични юборди. Матндан ажрат.
Матн: «{text}»
Фақат JSON: {{"sys": int|null, "dia": int|null, "weight": number|null, "steps": int|null,
  "chest_pain": bool, "dyspnea": bool, "syncope": bool}}
sys/dia — эрталабки қон босими (масалан 130/85 → 130, 85); weight — кг; steps — ўртача кунлик қадам;
chest_pain — кўкракда ёки юрак соҳасида оғриқ ҳақида ёзган бўлса true;
dyspnea — нафас қисиши, ҳаво етишмаслиги ҳақида ёзган бўлса true;
syncope — ҳушдан кетиш (кетиб қолиш), кўз тиниб йиқилиш ҳақида ёзган бўлса true.
Сонлар йўқ бўлса null."""

SCHEMA = """CREATE TABLE IF NOT EXISTS metrics (
    user_id INTEGER NOT NULL, month TEXT NOT NULL, name TEXT, day TEXT,
    sys INTEGER, dia INTEGER, weight REAL, steps INTEGER, raw TEXT,
    PRIMARY KEY (user_id, month))"""


def _month(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _prev_month(m: str) -> str:
    y, mo = int(m[:4]), int(m[5:])
    return f"{y - 1}-12" if mo == 1 else f"{y:04d}-{mo - 1:02d}"


def parse_simple(text: str) -> dict:
    t = text.replace(",", ".")
    out: dict = {"sys": None, "dia": None, "weight": None, "steps": None,
                 "chest_pain": False, "dyspnea": False, "syncope": False}
    m = re.search(r"(?<!\d)(\d{2,3})\s*[/\\]\s*(\d{2,3})(?!\d)", t)
    if m and 70 <= int(m[1]) <= 260 and 40 <= int(m[2]) <= 160:
        out["sys"], out["dia"] = int(m[1]), int(m[2])
    m = re.search(r"(\d{2,3}(?:\.\d)?)\s*(?:кг|kg|килограмм)", t, re.IGNORECASE)
    if m and 30 <= float(m[1]) <= 250:
        out["weight"] = float(m[1])
    nums = [int(x.replace(" ", "").replace(".", "")) for x in re.findall(r"(?<!\d)\d{1,2}[ .]?\d{3}(?!\d)", t)]
    nums = [n for n in nums if 500 <= n <= 60000]
    if nums:
        out["steps"] = max(nums)
    out["chest_pain"] = bool(re.search(r"кўкра|кукра|кокра|ko'krak|kokrak|грудн", t, re.IGNORECASE))
    out["dyspnea"] = bool(re.search(r"нафас|nafas|одышк|задыха|ҳаво етиш|havo yetish", t, re.IGNORECASE))
    out["syncope"] = bool(re.search(r"ҳушдан|хушдан|hushdan|обморо|сознани|кетиб қол|ketib qol", t, re.IGNORECASE))
    return out


def _ask_ai(key: str, text: str) -> dict:
    from .humanize import _call
    return _call(key, PROMPT.format(text=text[:1500]))


async def parse(text: str) -> dict:
    key = api_key()
    if key:
        try:
            res = await asyncio.to_thread(_ask_ai, key, text)
            if isinstance(res, dict):
                return res
        except Exception as exc:  # noqa: BLE001
            log.warning("Gemini ko'rsatkichni ajrata olmadi, oddiy qoida: %s", exc)
    return parse_simple(text)


def _num(v, cast):
    try:
        return cast(v) if v not in (None, "", "null") else None
    except (TypeError, ValueError):
        return None


async def ask_all(mon, now: datetime) -> str:
    today = now.date()
    if today.day != 1 or not (ASK_FROM <= now.time() < ASK_TO):
        return "oylik so'rov: bugun emas"
    month, sent = _month(today), 0
    kind = f"live:monthly_ask:{month}"
    for p in mon.store.participants(active_only=True):
        uid = p["user_id"]
        user = mon.users.get(uid)
        if user is None or mon.store.action_done(today.isoformat(), kind, uid):
            continue
        ism = greeting_name(compute_status(mon.cfg, today, p, []))
        if await mon.deliver(user, p["name"], ASK_TEXT.format(ism=ism)):
            mon.store.set_action(today.isoformat(), kind, uid, now.isoformat())
            sent += 1
    return f"oylik so'rov: {sent} kishiga yuborildi"


async def collect(mon, now: datetime) -> str:
    today = now.date()
    if today.day > COLLECT_DAYS:
        return "oylik javoblar: yig'ish tugagan"
    store, month = mon.store, _month(today)
    store.db.execute(SCHEMA)
    first = today.replace(day=1).isoformat()
    asked = store.db.execute("SELECT user_id, ts FROM actions WHERE day=? AND kind=?",
                             (first, f"live:monthly_ask:{month}")).fetchall()
    got = 0
    for row in asked:
        uid = row["user_id"]
        user = mon.users.get(uid)
        p = store.participant(uid)
        if user is None or p is None:
            continue
        cur = store.db.execute("SELECT * FROM metrics WHERE user_id=? AND month=?", (uid, month)).fetchone()
        if cur and all(cur[k] is not None for k in ("sys", "weight", "steps")):
            continue
        since = datetime.fromisoformat(row["ts"]) if "T" in str(row["ts"]) else None
        msgs = await mon.client.get_messages(user, limit=30)
        texts = [m.message for m in reversed(msgs)
                 if not m.out and (m.message or "").strip() and (since is None or m.date >= since)]
        if not texts:
            continue
        raw = "\n".join(texts)
        if cur and cur["raw"] == raw:
            continue  # yangi gap yo'q
        res = await parse(raw)
        vals = {"sys": _num(res.get("sys"), int), "dia": _num(res.get("dia"), int),
                "weight": _num(res.get("weight"), float), "steps": _num(res.get("steps"), int)}
        if cur:
            for k in vals:
                if vals[k] is None:
                    vals[k] = cur[k]
        store.db.execute(
            "INSERT OR REPLACE INTO metrics(user_id, month, name, day, sys, dia, weight, steps, raw) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (uid, month, p["name"], today.isoformat(), vals["sys"], vals["dia"], vals["weight"], vals["steps"], raw))
        store.db.commit()
        got += 1
        flags = [label for k, label in FLAGS.items() if res.get(k) is True]
        high = vals["sys"] is not None and vals["dia"] is not None and (vals["sys"] >= HIGH[0] or vals["dia"] >= HIGH[1])
        urgent = bool(flags) or high or bool(store.meta_get(f"metrics_alert:{month}:{uid}"))
        if urgent and not store.meta_get(f"metrics_alert:{month}:{uid}"):
            # 1) bemorning o'ziga darhol (pauzada bo'lsa ham), 2) keyin doktorga; bugun kundalik tekshiruv
            # allaqachon yozgan bo'lsa, qayta yozilmaydi
            store.meta_set(f"metrics_alert:{month}:{uid}", "1")
            bp = f"{vals['sys']}/{vals['dia']}" if vals["sys"] else "—"
            await escalate(mon, user, p["name"], ([f"bosim {bp}"] if high else []) + flags, raw,
                           "oylik javob", today)
        if not urgent and all(vals[k] is not None for k in ("sys", "weight", "steps")) \
                and not store.meta_get(f"metrics_thanks:{month}:{uid}"):
            ism = greeting_name(compute_status(mon.cfg, today, p, []))
            if await mon.deliver(user, p["name"], THANKS.format(ism=ism)):
                store.meta_set(f"metrics_thanks:{month}:{uid}", "1")
        await asyncio.sleep(2)
    return f"oylik javoblar: {got} ta yangilandi"


def write_excel(store, path: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Ko'rsatkichlar"
    ws.append(["Ism", "Oy", "Sana", "Bosim (yuqori)", "Bosim (pastki)", "Vazn, kg", "O'rtacha qadam/kun"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    red = PatternFill("solid", fgColor="FFC7CE")
    for r in store.db.execute("SELECT * FROM metrics ORDER BY name, month"):
        ws.append([r["name"], r["month"], r["day"], r["sys"], r["dia"], r["weight"], r["steps"]])
        if r["sys"] and r["dia"] and (r["sys"] >= RAISED[0] or r["dia"] >= RAISED[1]):
            ws.cell(ws.max_row, 4).fill = red
            ws.cell(ws.max_row, 5).fill = red
    for col, w in zip("ABCDEFG", (28, 9, 12, 14, 14, 10, 18)):
        ws.column_dimensions[col].width = w
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def summary_text(store, month: str, participants: list) -> str:
    rows = {r["user_id"]: r for r in store.db.execute("SELECT * FROM metrics WHERE month=?", (month,))}
    prev = {r["user_id"]: r for r in store.db.execute("SELECT * FROM metrics WHERE month=?", (_prev_month(month),))}
    names = {p["user_id"]: p["name"] for p in participants}
    lines = [f"📊 Oylik ko'rsatkichlar — {month}", f"Javob berdi: {len(rows)} / {len(names)}"]
    bps = [(r["sys"], r["dia"]) for r in rows.values() if r["sys"] and r["dia"]]
    ws = [r["weight"] for r in rows.values() if r["weight"]]
    st = [r["steps"] for r in rows.values() if r["steps"]]
    if bps:
        lines.append(f"O'rtacha bosim: {round(sum(b[0] for b in bps) / len(bps))}/{round(sum(b[1] for b in bps) / len(bps))}")
    if ws:
        lines.append(f"O'rtacha vazn: {sum(ws) / len(ws):.1f} kg")
    if st:
        lines.append(f"O'rtacha qadam: {round(sum(st) / len(st)):,} / kun".replace(",", " "))
    high = [f"• {r['name']}: {r['sys']}/{r['dia']}" for r in rows.values()
            if r["sys"] and r["dia"] and (r["sys"] >= RAISED[0] or r["dia"] >= RAISED[1])]
    if high:
        lines += ["", f"⚠️ Bosim ≥{RAISED[0]}/{RAISED[1]}:", *high]
    diff = []
    for uid, r in rows.items():
        pr = prev.get(uid)
        if not pr:
            continue
        parts = []
        if r["weight"] and pr["weight"]:
            parts.append(f"vazn {r['weight'] - pr['weight']:+.1f} kg")
        if r["sys"] and pr["sys"]:
            parts.append(f"bosim {pr['sys']}/{pr['dia']}→{r['sys']}/{r['dia']}")
        if r["steps"] and pr["steps"]:
            parts.append(f"qadam {r['steps'] - pr['steps']:+,}".replace(",", " "))
        if parts:
            diff.append(f"• {r['name']}: " + ", ".join(parts))
    if diff:
        lines += ["", "O'tgan oyga nisbatan:", *diff]
    lines += ["", "Har bir ishtirokchi:"]
    for uid, r in sorted(rows.items(), key=lambda x: x[1]["name"] or ""):
        bp = f"{r['sys']}/{r['dia']}" if r["sys"] else "—"
        w = f"{r['weight']:g} kg" if r["weight"] else "—"
        s = f"{r['steps']:,}".replace(",", " ") if r["steps"] else "—"
        lines.append(f"• {r['name']}: {bp}, {w}, {s} qadam")
    missing = [n for uid, n in names.items() if uid not in rows]
    if missing:
        lines += ["", f"Javob bermaganlar ({len(missing)}): " + ", ".join(missing)]
    lines += ["", "Natijalarni boshqalarga ko'rsatishdan oldin har biridan ruxsat so'raladi."]
    return "\n".join(lines)


async def send_summary(mon, now: datetime) -> str:
    today = now.date()
    if today.day < SUMMARY_DAY or today.day > COLLECT_DAYS or (today.day == SUMMARY_DAY and now.time() < SUMMARY_FROM):
        return "oylik xulosa: vaqti emas"
    store, month = mon.store, _month(today)
    key = f"metrics_summary:{month}"
    if store.meta_get(key):
        return "oylik xulosa: yuborilgan"
    first = today.replace(day=1).isoformat()
    if not store.db.execute("SELECT 1 FROM actions WHERE day=? AND kind=?",
                            (first, f"live:monthly_ask:{month}")).fetchone():
        return "oylik xulosa: bu oy so'rov yuborilmagan"
    store.db.execute(SCHEMA)
    text = summary_text(store, month, store.participants(active_only=True))
    excel = write_excel(store, REPORT_DIR / f"korsatkichlar_{month}.xlsx")
    await mon.send_to_reports(text, excel)
    store.meta_set(key, now.isoformat(timespec="seconds"))
    return "oylik xulosa: ✅ yuborildi"
