"""Oylik solishtirish (doktor 2026-12-26): Novamed'ga yuborilgan xulosalar (to'lab kelgan bemorlar) va
«Qabul kardiolog» zapislari — kim keldi, kim kelmadi. Kod kardiolog08/mashhur-ai-agency challenge/recall.py dan
ko'chirilgan (u repo Actions daqiqalari tugagani uchun ishlamaydi). Natija faqat doktorning «Избранное»siga.
"""
from __future__ import annotations

import difflib
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Tashkent")
QABUL = {"source": "Qabul kardiolog"}

_TR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ғ": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z",
    "и": "i", "й": "y", "к": "k", "қ": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ў": "u", "ф": "f", "х": "x", "ҳ": "x", "ц": "s", "ч": "ch", "ш": "sh",
    "щ": "sh", "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}
_NOT_NAME_RAW = {
    "бца", "bca", "норма", "norma", "эхокг", "exokg", "ekg", "экг", "дкмп", "узи", "uzi", "вен", "н/к", "конс",
    "кайта", "курик", "qayta", "korik", "ko'rik", "yil", "йил", "г", "docx", "doc", "pdf", "холтер", "smad",
    "смад", "заключение", "xulosa", "хулоса", "ва", "va", "bonu", "бону", "agent", "агент",
}


def latin(text: str) -> str:
    text = text.lower().replace("’", "'").replace("ʻ", "'").replace("`", "'")
    out = "".join(_TR.get(ch, ch) for ch in text)
    out = out.replace("o'", "u").replace("g'", "g").replace("h", "x").replace("q", "k").replace("'", "")
    out = re.sub(r"yev\b", "ev", out)
    return re.sub(r"[^a-z ]+", " ", out)


_NOT_NAME = {latin(x).strip() for x in _NOT_NAME_RAW}


def name_words(text: str) -> list[str]:
    text = re.sub(r"\.(docx?|pdf|xlsx?)$", "", text.strip(), flags=re.I)
    words = []
    for raw in re.split(r"[\s_,;()+·|]+", text):
        bare = raw.strip(".-:").lower()
        if not bare or any(ch.isdigit() for ch in bare):
            continue
        w = latin(bare).replace(" ", "")
        if w and w not in _NOT_NAME:
            words.append(w)
    return words


def patient_key(text: str) -> tuple[str, str] | None:
    """(familiya, ism bosh harfi) — fayl va kalendar nomlari «Familiya Ism» tartibida."""
    w = name_words(text)
    if not w or len(w[0]) < 3:
        return None
    return w[0], (w[1][:1] if len(w) > 1 else "")


def _skeleton(word: str) -> str:
    return word[:1] + re.sub(r"[aeiouy]", "", word[1:])


def same_patient(a, b) -> bool:
    (sa, ia), (sb, ib) = a, b
    if ia and ib and ia != ib:
        return False
    if sa == sb or (len(sa) >= 5 and _skeleton(sa) == _skeleton(sb)):
        return True
    return difflib.SequenceMatcher(None, sa, sb).ratio() >= 0.84


def birth_year(text: str) -> str:
    m = re.search(r"\b(19[2-9]\d|20[0-2]\d)\b", text)
    return m.group(1) if m else ""


def display(text: str) -> str:
    text = re.sub(r"\.(docx?|pdf)$", "", text.strip(), flags=re.I)
    words = [w for w in re.split(r"\s+", text) if w and (w.lower().strip(".") not in _NOT_NAME_RAW)]
    return " ".join(words).strip()


def phone_of(text: str) -> str:
    for run in re.findall(r"\+?\d[\d \-()]{6,}\d", text):
        digits = re.sub(r"\D", "", run)
        if re.match(r"(19|20)\d\d", digits) and len(digits) > 9 and not digits.startswith("998"):
            digits = digits[4:]
        if len(digits) >= 9:
            return "+998" + digits[-9:]
    return ""



_REL_DAY = {"bugun": 0, "бугун": 0, "сегодня": 0, "ertaga": 1, "эртага": 1, "завтра": 1,
            "indinga": 2, "индинга": 2, "послезавтра": 2}


def parse_booking(text: str, sent: date) -> list[dict]:
    """Yozuv matni → [{phone, date, time, name, text}]. Har telefon raqamli qator (yoki xabar) — bitta bemor."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    blocks = lines if sum(1 for ln in lines if phone_of(ln)) > 1 else [text]
    out = []
    for b in blocks:
        if not phone_of(b):
            continue
        rest, when, tm = b, None, ""
        m = re.search(r"\b(\d{1,2}):(\d{2})\b", rest) or re.search(r"\b(?:soat|соат)\s*(\d{1,2})\b", rest, re.I)
        if m:
            hh = int(m.group(1))
            mm = int(m.group(2)) if m.re.groups == 2 else 0
            if 7 <= hh <= 21 and mm < 60:
                tm = f"{hh:02d}:{mm:02d}"
            rest = rest[:m.start()] + " " + rest[m.end():]
        m = re.search(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b", rest)
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
            year = (int(y) + (2000 if len(y) == 2 else 0)) if y else sent.year
            try:
                when = date(year, mo, d)
                if not y and when < sent - timedelta(days=7):
                    when = date(year + 1, mo, d)
            except ValueError:
                when = None
            rest = rest[:m.start()] + " " + rest[m.end():]
        phone = phone_of(rest) or phone_of(b)
        rest = re.sub(r"\+?\d[\d \-()]{6,}\d", " ", rest)
        if not when:
            low = rest.lower()
            for w, k in _REL_DAY.items():
                if re.search(rf"\b{w}\b", low):
                    when = sent + timedelta(days=k)
                    rest = re.sub(rf"\b{w}\b", " ", rest, flags=re.I)
                    break
        name = re.sub(r"[\s,;:.\-–—()]+", " ", re.sub(r"\b(yil|йил|г\.?|soat|соат)\b", " ", rest, flags=re.I)).strip()
        out.append({"phone": phone, "date": when.isoformat() if when else "", "time": tm,
                    "name": name[:60], "text": b.strip()[:300]})
    return out



async def qabul_peers(client) -> list:
    """«Qabul kardiolog» — chat nomi yoki Telegram papkasi. Ikkalasi ham bo'lsa, chat."""
    from bot import tg
    want = latin(QABUL.get("source", "Qabul kardiolog")).replace(" ", "")
    async for d in client.iter_dialogs():
        if want and want in latin(d.name or "").replace(" ", ""):
            return [d.entity]
    try:
        folder = await tg.find_folder(client, QABUL.get("source", "Qabul kardiolog"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"«{QABUL.get('source')}» chati ham, papkasi ham topilmadi") from exc
    return [await client.get_entity(p) for p in list(folder.pinned_peers) + list(folder.include_peers)]



async def novamed_sources(client) -> list:
    from bot import tg
    want = ("новамед", "novamed", "нова мед", "nova med", "новомед", "novomed")
    out: dict[int, object] = {}
    async for d in client.iter_dialogs():
        if any(w in (d.name or "").lower() for w in want):
            out[d.id] = d.entity
    for f in await tg.list_folders(client):
        if any(w in tg.folder_title(f).lower() for w in want):
            for ip in list(getattr(f, "pinned_peers", []) or []) + list(getattr(f, "include_peers", []) or []):
                try:
                    ent = await client.get_entity(ip)
                    out.setdefault(ent.id, ent)
                except Exception:  # noqa: BLE001
                    pass
    return list(out.values())


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, end


def month_stats(files: list[tuple[date, str]], bookings: list[dict], start: date, end: date) -> dict:
    """files: (kun, fayl nomi) — doktor Novamed'ga yuborgan barcha xulosalar (oy ichida va undan oldin).
    Bemor bitta = oy ichida necha marta fayl yuborilsa ham bir marta (bir marta to'lagan).
    Yangi = shu oydan oldin xulosasi bo'lmagan; qayta = oldin ham kelgan.
    Zapis bilan solishtirish: zapisdagi ism oy ichidagi bemorga mos kelsa — «keldi»."""
    prior: list[tuple[str, str]] = []
    month: list[dict] = []
    for day, name in sorted(files):
        key = patient_key(name)
        if not key:
            continue
        if day < start:
            prior.append(key)
            continue
        if day >= end:
            continue
        hit = next((m for m in month if same_patient(tuple(m["key"]), key)), None)
        if hit:
            hit["files"] += 1
            continue
        month.append({"name": display(name), "key": key, "first": day, "files": 1})
    for m in month:
        m["new"] = not any(same_patient(m["key"], k) for k in prior)
    booked_came, booked_missed = [], []
    for b in bookings:
        bkey = patient_key(b.get("name", "")) if b.get("name") else None
        when = date.fromisoformat(b["date"]) if b.get("date") else None
        if when and not (start <= when < end):
            continue
        m = next((m for m in month if bkey and same_patient(tuple(m["key"]), bkey)), None)
        if m:
            m["booked"] = True
            if all(x is not m for x in booked_came):
                booked_came.append(m)
        elif when and when < datetime.now(TZ).date():
            booked_missed.append(b)
    return {"patients": month, "came": booked_came, "missed": booked_missed}


def month_text(stats: dict, start: date, end: date, partial: bool = False) -> str:
    months = ["", "yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr",
              "noyabr", "dekabr"]
    pts = sorted(stats["patients"], key=lambda m: m["first"])
    new = [m for m in pts if m["new"]]
    old = [m for m in pts if not m["new"]]
    title = f"{months[start.month]} {start.year}" + (f" (1–{(end - timedelta(days=1)).day})" if partial else "")
    lines = [f"📊 Oylik hisobot — {title}", "",
             f"Jami bemor: {len(pts)} (bir bemor oy ichida bir marta hisoblandi)",
             f"• Yangi bemor: {len(new)}", f"• Qayta kelgan: {len(old)}",
             f"Zapis orqali kelgan: {len(stats['came'])} · Zapis qilib kelmagan: {len(stats['missed'])}", ""]

    def row(i, m):
        extra = []
        if m["files"] > 1:
            extra.append(f"{m['files']} ta xulosa")
        if m.get("booked"):
            extra.append("zapis")
        return f"{i}. {m['name']} — {m['first']:%d.%m}" + (f" ({', '.join(extra)})" if extra else "")
    if new:
        lines += ["🆕 Yangi bemorlar:"] + [row(i, m) for i, m in enumerate(new, 1)] + [""]
    if old:
        lines += ["🔁 Qayta kelganlar:"] + [row(i, m) for i, m in enumerate(old, 1)] + [""]
    if stats["missed"]:
        lines += ["❌ Zapis qilib kelmaganlar (Novamed'da xulosasi yo'q):"]
        lines += [f"• {b.get('name') or '(ism yo‘q)'} · {b['phone']} · {date.fromisoformat(b['date']):%d.%m}"
                  for b in stats["missed"]]
    return "\n".join(lines).rstrip()


async def monthly_report(client, year: int, month: int, partial: bool = False):
    from telethon.tl.types import InputMessagesFilterDocument
    start, end = _month_bounds(year, month)
    if partial:
        end = min(end, datetime.now(TZ).date() + timedelta(days=1))
    hist_from = start - timedelta(days=730)  # yangi/qayta uchun 2 yillik tarix
    files: list[tuple[date, str]] = []
    for ent in await novamed_sources(client):
        async for msg in client.iter_messages(ent, filter=InputMessagesFilterDocument,
                                              offset_date=datetime.combine(end, datetime.min.time(), TZ)):
            day = msg.date.astimezone(TZ).date()
            if day < hist_from:
                break
            if msg.out and msg.file and msg.file.name and re.search(r"\.(docx?|pdf)$", msg.file.name, re.I):
                files.append((day, msg.file.name))
    bookings: list[dict] = []
    if QABUL.get("source"):
        try:
            since = datetime.combine(start - timedelta(days=31), datetime.min.time(), TZ)
            bots: dict[int, bool] = {}
            for peer in await qabul_peers(client):
                async for msg in client.iter_messages(peer, offset_date=datetime.combine(end, datetime.min.time(), TZ)):
                    if msg.date < since:
                        break
                    if msg.text:
                        site = bool(_SITE.search(msg.text))
                        if not site and msg.sender_id:
                            if msg.sender_id not in bots:
                                snd = await msg.get_sender()
                                bots[msg.sender_id] = bool(getattr(snd, "bot", False))
                            site = bots[msg.sender_id]
                        for b in parse_booking(msg.text, msg.date.astimezone(TZ).date()):
                            b["site"] = site
                            b["by"] = None if site else msg.sender_id
                            bookings.append(b)
        except Exception as exc:  # noqa: BLE001
            print(f"⚠️ oylik: zapislar o'qilmadi ({type(exc).__name__})")
    bookings = merge_bookings(bookings)
    stats = month_stats(files, bookings, start, end)
    vs = visit_stats(files, bookings, start, end)
    stats["visits"] = vs
    return visit_text(vs, start) + "\n\n" + month_text(stats, start, end, partial), stats


FREE_DAYS = 14   # doktor: qayta ko'rik 10 kun – 2 haftagacha bepul, undan keyin pullik
_SITE = re.compile(r"сайт|sayt|site|mashhurkardiolog\.uz|заявка|форма|forma", re.I)


def visit_stats(files: list[tuple[date, str]], bookings: list[dict], start: date, end: date) -> dict:
    """Har bir tashrif (bemor + kun) alohida: yangi (oldin xulosasi yo'q) — pullik; qayta, oldingi tashrifdan
    ≤ FREE_DAYS kun — bepul; qayta, > FREE_DAYS — pullik. Saytdan kelgan zapislar alohida."""
    people: list[dict] = []
    for day, name in sorted(files):
        key = patient_key(name)
        if not key or day >= end:
            continue
        p = next((x for x in people if same_patient(tuple(x["key"]), key)), None)
        if not p:
            p = {"key": key, "name": display(name), "days": []}
            people.append(p)
        if day not in p["days"]:
            p["days"].append(day)
    visits = []
    for p in people:
        days = sorted(p["days"])
        for i, d in enumerate(days):
            if not (start <= d < end):
                continue
            if i == 0:
                kind = "new"
            elif (d - days[i - 1]).days <= FREE_DAYS:
                kind = "free"
            else:
                kind = "paid_repeat"
            visits.append({"p": p, "day": d, "kind": kind})
    site, site_came = [], []
    booked = set()
    for b in bookings:
        when = date.fromisoformat(b["date"]) if b.get("date") else None
        if when and not (start <= when < end):
            continue
        bkey = patient_key(b.get("name", "")) if b.get("name") else None
        hit = next((v for v in visits if bkey and same_patient(tuple(v["p"]["key"]), bkey)), None)
        if hit:
            booked.add(id(hit["p"]))
            if b.get("by") and not hit["p"].get("by"):
                hit["p"]["by"] = b["by"]
            hit["p"]["btext"] = (hit["p"].get("btext", "") + " " + b.get("text", ""))[:1000]
        if b.get("site") or _SITE.search(b.get("text", "")):
            site.append(b)
            if hit:
                site_came.append(hit)
    for v in visits:
        v["booked"] = id(v["p"]) in booked
        # administrator «бепул назорат» deb belgilagan tashrif (masalan, Ramazon sovg'asi) — bepul
        if v["kind"] == "paid_repeat" and re.search(r"бепул|bepul|бесплат", v["p"].get("btext", ""), re.I):
            v["kind"] = "free"
    total = sum(1 for b in bookings if not b.get("date") or start <= date.fromisoformat(b["date"]) < end)
    return {"visits": visits, "site": site, "site_came": site_came, "booked_total": total}


def visit_text(vs: dict, start: date) -> str:
    v = vs["visits"]
    new = [x for x in v if x["kind"] == "new"]
    rep = [x for x in v if x["kind"] == "paid_repeat"]
    free = [x for x in v if x["kind"] == "free"]
    paid = len(new) + len(rep)
    pct = (lambda a, b: f"{round(100 * a / b)}%" if b else "—")
    rep_booked = sum(1 for x in rep if x["booked"])
    return "\n".join([
        f"💳 Тўлов қилиб келганлар — {paid} та (100%)",
        f"  • Биринчи марта келган янги беморлар: {len(new)} ({pct(len(new), paid)})",
        f"  • Қайта кўрикка пул тўлаб келганлар: {len(rep)} ({pct(len(rep), paid)})"
        f" — шулардан ёзилиб келгани {rep_booked}",
        f"🆓 Бепул қайта кўрик (≤{FREE_DAYS} кун ичида): {len(free)}",
        f"📝 Жами ёзилганлар (бир рақам — бир бемор): {vs.get('booked_total', 0)}",
        f"🌐 Сайтдан ёзилганлар: {len(vs['site'])}, шулардан келди: {len(vs['site_came'])}"
        + (f" ({pct(len(vs['site_came']), len(vs['site']))})" if vs["site"] else ""),
    ])


def merge_bookings(bookings: list[dict]) -> list[dict]:
    """Bir telefon raqami = bitta zapis: saytdan kelgan ariza va administrator yozuvi birlashtiriladi.
    «site» — shu raqam saytdan kelgan bo'lsa (sayt botining xabari yoki «сайт/заявка» so'zi)."""
    out: dict[str, dict] = {}
    rest = []
    for b in bookings:
        ph = re.sub(r"\D", "", b.get("phone", ""))[-9:]
        if len(ph) < 9:
            rest.append(b)
            continue
        m = out.get(ph)
        if not m:
            out[ph] = dict(b)
            continue
        m["site"] = m.get("site") or b.get("site")
        m["by"] = m.get("by") or b.get("by")
        if not m.get("name") or (b.get("name") and len(b["name"]) > len(m["name"]) and not m.get("site")):
            m["name"] = b.get("name") or m.get("name")
        if b.get("date") and (not m.get("date") or b["date"] > m["date"]):
            m["date"] = b["date"]  # oxirgi aniq sana — administrator qo'ygan qabul kuni
        m["text"] = (m.get("text", "") + "\n" + b.get("text", ""))[:600]
    return list(out.values()) + rest


# --- Doktor 2026-12-30: oy bo'yicha pul to'lagan bemorlar ism-familiya ro'yxati (faqat «Избранное»ga) ---
_MONTHS = {"январ": 1, "yanvar": 1, "феврал": 2, "fevral": 2, "март": 3, "mart": 3, "апрел": 4, "aprel": 4,
           "май": 5, "may": 5, "июн": 6, "iyun": 6, "июл": 7, "iyul": 7, "август": 8, "avgust": 8,
           "сентябр": 9, "sentyabr": 9, "октябр": 10, "oktyabr": 10, "ноябр": 11, "noyabr": 11,
           "декабр": 12, "dekabr": 12}
_DAYMARK = re.compile(r"^\s*(\d{1,2})[\s\-.]*(" + "|".join(_MONTHS) + r")[a-zа-яёўқғҳ']*\s*$", re.I)
_DOCNAME = re.compile(r"\.(docx?|pdf)$", re.I)


def _day_marker(text: str, year: int) -> date | None:
    m = _DAYMARK.match(text or "")
    if not m:
        return None
    mon = next(v for k, v in _MONTHS.items() if m.group(2).lower().startswith(k))
    try:
        return date(year, mon, int(m.group(1)))
    except ValueError:
        return None


def _docx_fio(data: bytes) -> str:
    import io
    import zipfile
    try:
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return ""
    text = re.sub(r"<w:p[ >].*?</w:p>", lambda m: re.sub(r"<[^>]+>", "", m.group(0)) + "\n", xml, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    m = re.search(r"(?:Ф\.?\s*И\.?\s*О\.?|F\.?\s*I\.?\s*O\.?|Бемор|Пациент|Ф\.И\.Ш)[^\n:]*[:\-–]?\s*([^\n]{3,80})", text, re.I)
    return m.group(1).strip() if m else ""


async def month_list(client, year: int, month: int, diag_only: bool = False):
    """Novamed chatlari, «Избранное» va «N декабр» nomli chat/papkalardagi doktorning Word xulosalari.
    Kun = fayldan oldin yozilgan «18 декабр» belgisi, bo'lmasa xabar kuni. Yangi / pullik qayta / bepul (≤14 kun)."""
    import io
    import zipfile
    start, end = _month_bounds(year, month)
    hist_from = start - timedelta(days=730)
    peers = {getattr(e, "id", 0): e for e in await novamed_sources(client)}
    me = await client.get_me()
    peers.setdefault(me.id, me)
    async for d in client.iter_dialogs():
        if _day_marker(d.name or "", year) or re.search(r"декабр|dekabr|xulosa|хулоса|заключ", d.name or "", re.I):
            peers.setdefault(d.id, d.entity)
    files: list[tuple[date, str]] = []
    src: dict = {}
    unnamed = 0
    seen = set()
    for ent in peers.values():
        mark: date | None = None
        msgs = []
        async for msg in client.iter_messages(ent, offset_date=datetime.combine(end + timedelta(days=3), datetime.min.time(), TZ)):
            if msg.date.astimezone(TZ).date() < hist_from:
                break
            msgs.append(msg)
        for msg in reversed(msgs):  # eskidan yangiga: «18 декабр» belgisi keyingi fayllarga tegishli
            sent = msg.date.astimezone(TZ).date()
            dm = _day_marker(msg.text or "", sent.year)
            if dm:
                mark = dm
                continue
            if mark and (sent - mark).days > 7:
                mark = None
            if not (msg.file and msg.file.name):
                continue
            if not msg.out and getattr(ent, "id", None) != me.id:
                continue
            day = mark or sent
            fname = msg.file.name
            names: list[str] = []
            if getattr(ent, "id", None) == me.id and re.search(r"\.pdf$|лавозим|регламент|kundalik|кундалик", fname, re.I):
                continue  # «Избранное»da botning o'z PDF'lari bor — faqat Word
            if _DOCNAME.search(fname):
                names = [fname]
                if not patient_key(fname) and re.search(r"\.docx$", fname, re.I) and start <= day < end:
                    names = [_docx_fio(await client.download_media(msg, file=bytes)) or ""]
            elif re.search(r"\.zip$", fname, re.I) and start - timedelta(days=1) <= day < end:
                try:
                    z = zipfile.ZipFile(io.BytesIO(await client.download_media(msg, file=bytes)))
                    for info in z.infolist():
                        base = info.filename.rsplit("/", 1)[-1]
                        if not _DOCNAME.search(base):
                            continue
                        folder = info.filename.rsplit("/", 2)[-2] if "/" in info.filename else ""
                        zday = _day_marker(folder, year) or day
                        n = base if patient_key(base) else (_docx_fio(z.read(info)) if base.lower().endswith(".docx") else "")
                        k = (zday, n)
                        if n and k not in seen:
                            seen.add(k)
                            files.append((zday, n))
                            if base.lower().endswith(".docx"):
                                src[k] = z.read(info)
                        elif not n and start <= zday < end:
                            unnamed += 1
                except Exception:  # noqa: BLE001
                    unnamed += 1
                continue
            for n in names:
                if not n or not patient_key(n):
                    if start <= day < end:
                        unnamed += 1
                    continue
                if (day, n) in seen:
                    continue
                seen.add((day, n))
                files.append((day, n))
                if re.search(r"\.docx$", fname, re.I):
                    src[(day, n)] = msg
    # bir xulosa bir necha chatga (Novamed, «Избранное», papka) turli kunlarda yuborilgan bo'lishi mumkin:
    # bir bemorning 3 kun ichidagi fayllari — bitta tashrif
    files.sort()
    keep: list[tuple[date, str]] = []
    for day, n in files:
        k = patient_key(n)
        if any(same_patient(patient_key(n2), k) and 0 <= (day - d2).days <= 3 for d2, n2 in keep[-400:]):
            continue
        keep.append((day, n))
    diag = {"raw": len(files), "kept": len(keep)}
    files = keep
    vs = visit_stats(files, [], start, end)
    gaps = {}
    for p in {id(x["p"]): x["p"] for x in vs["visits"]}.values():
        ds = sorted(p["days"])
        for a, b in zip(ds, ds[1:]):
            if start <= b < end:
                g = (b - a).days
                gaps[g if g <= 14 else (15 if g <= 60 else 61)] = gaps.get(g if g <= 14 else (15 if g <= 60 else 61), 0) + 1
    diag["gaps"] = dict(sorted(gaps.items()))
    v = sorted(vs["visits"], key=lambda x: (x["day"], x["p"]["name"]))
    groups = {k: [x for x in v if x["kind"] == k] for k in ("new", "paid_repeat", "free")}
    oy = ["", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь",
          "Октябрь", "Ноябрь", "Декабрь"][month]
    paid = len(groups["new"]) + len(groups["paid_repeat"])
    paid_v = sorted(groups["new"] + groups["paid_repeat"], key=lambda x: (x["day"], x["p"]["name"]))
    nofull = 0
    for x in paid_v:
        k = next(((d, n) for d, n in files if d == x["day"] and same_patient(patient_key(n), tuple(x["p"]["key"]))), None)
        fio, yr = "", ""
        ref = src.get(k) if k else None
        if ref is not None:
            data = ref if isinstance(ref, bytes) else await client.download_media(ref, file=bytes)
            fio, yr = _docx_fio_year(data or b"")
            diag["ref"] = diag.get("ref", 0) + 1
            if diag_only and diag.get("shown", 0) < 3:
                diag["shown"] = diag.get("shown", 0) + 1
                print("DOCX-LABELS", _labels(data or b""))
        fn = k[1] if k else x["p"]["name"]
        x["full"] = fio or _clean_name(fn)
        x["year"] = yr or birth_year(fio) or birth_year(fn)
        if not fio or not x["year"]:
            nofull += 1
    lines = [f"📋 {oy} {year} — Новамед хулосалари бўйича — тўлов қилганлар, тўлиқ исм ва туғилган йили билан", "",
             f"💰 Тўлов қилган беморлар: {paid}",
             f"   🆕 Биринчи марта келган: {len(groups['new'])}",
             f"   🔁 Пуллик қайта кўрик (14 кундан кейин): {len(groups['paid_repeat'])}",
             ]
    if unnamed:
        lines.append(f"⚠️ Исми аниқланмаган файл: {unnamed}")
    for k, title in (("new", "🆕 БИРИНЧИ МАРТА КЕЛГАНЛАР"), ("paid_repeat", "🔁 ПУЛЛИК ҚАЙТА КЎРИК")):
        g = sorted(groups[k], key=lambda x: (x["day"], x["full"]))
        if g:
            lines += ["", f"{title} ({len(g)}):"]
            lines += [f"{i}. {x['full']}" + (f", {x['year']} й.т." if x["year"] else "") + f" — {x['day']:%d.%m}"
                      for i, x in enumerate(g, 1)]
    lines += ["", f"Жами тўлов қилганлар: {paid}. Бепул қайта кўриклар ({len(groups['free'])}) рўйхатга қўшилмади."]
    counts = {"paid": paid, "new": len(groups["new"]), "rep": len(groups["paid_repeat"]),
              "free": len(groups["free"]), "unnamed": unnamed, "nofull": nofull, "peers": len(peers), "files": len(files), **diag}
    return "\n".join(lines), counts


def _docx_fio_year(data: bytes) -> tuple[str, str]:
    import io
    import zipfile
    try:
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return "", ""
    text = re.sub(r"<w:p[ >].*?</w:p>", lambda m: re.sub(r"<[^>]+>", "", m.group(0)) + "\n", xml, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text).replace("&quot;", '"').replace("&amp;", "&")
    fio, yr = "", ""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    # Doktor shabloni (jadval): «Ф.И.О» katagi, keyingi katakda ism; alohida katakda tug'ilgan yil (4 raqam)
    for i, ln in enumerate(lines[:20]):
        if not fio and re.fullmatch(r"[ФF]\.?\s*[ИI]\.?\s*[ОШOSH]\.?:?", ln, re.I) and i + 1 < len(lines):
            fio = _clean_name(lines[i + 1])
        if not yr and re.fullmatch(r"(19[2-9]\d|20[0-2]\d)(\s*(й|г|y)\.?.*)?", ln, re.I):
            yr = ln[:4]
    if fio:
        return fio, yr
    m = re.search(r"(?:Ф\.?\s*И\.?\s*[ОШ]\.?|F\.?\s*I\.?\s*[OSH]\.?|Бемор|Пациент|Больной)[^\n:]{0,25}[:\-–]\s*([^\n]{3,90})", text, re.I)
    if m:
        fio = m.group(1).strip()
    y = re.search(r"(?:год\s*рожд|г\.\s*р|туғ|tug|ёши|возраст|йил)[^\n\d]{0,25}(19[2-9]\d|20[0-2]\d)", text, re.I)
    if y and not yr:
        yr = y.group(1)
    elif fio and not yr:
        yr = birth_year(fio)
    if fio:
        fio = re.split(r"[,;]|\s(?:19|20)\d\d|\s\d", fio)[0]
        fio = _clean_name(fio)
    return fio, yr


def _clean_name(text: str) -> str:
    text = re.sub(r"\.(docx?|pdf)$", "", text.strip(), flags=re.I)
    words = []
    for w in re.split(r"[\s_,;()+·|]+", text):
        b = w.strip(".-:")
        if not b or any(ch.isdigit() for ch in b) or b.lower() in _NOT_NAME_RAW or latin(b).strip() in _NOT_NAME:
            continue
        words.append(b[:1].upper() + b[1:].lower() if b.isupper() or b.islower() else b)
        if len(words) == 3:
            break
    return " ".join(words)


def _labels(data: bytes) -> list:
    """Faqat diagnostika: har qatorning «yorliq» qismi (':' gacha, raqam va so'zlar niqoblangan holda).
    Bemor ismi logga chiqmasligi uchun ':' dan keyingi hamma narsa — faqat turi (harf/raqam soni)."""
    import io
    import zipfile
    try:
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8", "ignore")
    except Exception as exc:  # noqa: BLE001
        return [type(exc).__name__]
    text = re.sub(r"<w:p[ >].*?</w:p>", lambda m: re.sub(r"<[^>]+>", "", m.group(0)) + "\n", xml, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    out = []
    for line in [x.strip() for x in text.splitlines() if x.strip()][:10]:
        head, sep, tail = line.partition(":")
        if not sep:
            head, tail = "", line
        shape = re.sub(r"[^\W\d_]+", "A", tail)
        shape = re.sub(r"\d", "9", shape)
        out.append((head[:25] if len(head) <= 25 and not re.search(r"\d", head) else "?", shape[:40]))
    return out
