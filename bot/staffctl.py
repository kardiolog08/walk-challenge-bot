"""Xodimlar nazorati (doktor 2026-12-26): chek-list, reglament va vazifalarni bot o'zi beradi, bajarilishini
kuzatadi, doktorga faqat OYDA BIR MARTA hisobot beradi.

Ism, matn va PDF'lar `staff.enc` ichida ("control" bo'limi); odamlarning Telegram id'lari staffdocs yuborganda
meta `staff:<key>` ga yozilgan. Logga faqat sonlar chiqadi.

staff.json → "control":
  start: "YYYY-MM-DD", holidays: [...], workdays: [0..4],
  people: [{"key": "elmira2", "ism": "...", "checklist": "...", "ask": "..."}],
  remind: "... {ism} ...", reglament: {"to": [keys], "pdf": "...", "text": "..."},
  weekly: {"key": "...", "weekday": 4, "text": "..."}, monthly_ask: [{"key": "...", "text": "..."}]
"""
from __future__ import annotations

import asyncio
import io
import hashlib
import json
import re
import logging
from datetime import date, datetime, timedelta

from . import tg

log = logging.getLogger("staffctl")
MIN_DAYS = 20  # hisobot davri bundan qisqa bo'lsa, keyingi oyga qo'shiladi


def _uid(store, key: str):
    raw = store.meta_get(f"staff:{key}")
    return json.loads(raw)["uid"] if raw else None


def _workday(c: dict, d: date) -> bool:
    return d.weekday() in c.get("workdays", [0, 1, 2, 3, 4]) and d.isoformat() not in c.get("holidays", [])


async def _send(client, uid, text, file=None, name=None):
    if file is not None:
        doc = io.BytesIO(file)
        doc.name = name
        return await tg.send_file(client, uid, doc, caption=text, force_document=True)
    return await tg.send(client, uid, text)


async def _replies(client, uid, after_id: int) -> list[str]:
    out = []
    async for m in client.iter_messages(uid, min_id=after_id, limit=30):
        if not m.out:
            out.append((m.message or "[файл/овоз]").strip())
    return list(reversed(out))


async def run(client, store, cfg: dict, files: dict, now: datetime) -> str:
    c = cfg.get("control")
    if not c:
        return "nazorat: sozlanmagan"
    today = now.date()
    ann = await announce(client, store, c, now)
    if today < date.fromisoformat(c["start"]):
        return "nazorat: hali boshlanmagan" + (f"; {ann}" if ann else "")
    done = [ann] if ann else []
    # 1) reglament — bir marta
    reg = c.get("reglament") or {}
    if 9 <= now.hour < 20:
        for key in reg.get("to", []):
            uid, mk = _uid(store, key), f"ctl:reg:{key}"
            if uid and not store.meta_get(mk):
                ism = next((p["ism"] for p in c["people"] if p["key"] == key), c.get("names", {}).get(key, ""))
                if await _send(client, uid, reg["text"].format(ism=ism), files.get(reg["pdf"]), reg["pdf"]):
                    store.meta_set(mk, today.isoformat())
                    done.append("reglament")
    # 2) kunlik chek-list, kechki hisobot so'rovi, eslatma, javoblarni yig'ish
    if _workday(c, today):
        for p in c["people"]:
            uid = _uid(store, p["key"])
            if not uid:
                continue
            base = f"ctl:{today.isoformat()}:{p['key']}"
            if 8 <= now.hour < 13 and not store.meta_get(base + ":am"):
                m = await _send(client, uid, p["checklist"].format(ism=p["ism"]))
                if m:
                    store.meta_set(base + ":am", str(m.id))
                    done.append("chek-list")
            if 16 <= now.hour < 21 and not store.meta_get(base + ":pm"):
                m = await _send(client, uid, p["ask"].format(ism=p["ism"]))
                if m:
                    store.meta_set(base + ":pm", str(m.id))
                    done.append("so'rov")
            pm = store.meta_get(base + ":pm")
            if pm and now.hour >= 19 and not store.meta_get(base + ":rep") and not store.meta_get(base + ":rem"):
                if not await _replies(client, uid, int(pm)) and 19 <= now.hour < 21:
                    if await _send(client, uid, c["remind"].format(ism=p["ism"])):
                        store.meta_set(base + ":rem", "1")
                        done.append("eslatma")
    # javoblarni yig'ish: oxirgi 3 kunning so'rovlari
    for back in range(0, 4):
        d = today - timedelta(days=back)
        for p in c["people"]:
            uid, base = _uid(store, p["key"]), f"ctl:{d.isoformat()}:{p['key']}"
            pm = store.meta_get(base + ":pm")
            if uid and pm and not store.meta_get(base + ":rep"):
                rep = await _replies(client, uid, int(pm))
                if rep:
                    store.meta_set(base + ":rep", json.dumps(rep, ensure_ascii=False))
                    done.append("javob")
    # 3) haftalik (Elmira) va oylik (Lazizbek) so'rovlar
    w = c.get("weekly")
    if w and today.weekday() == w.get("weekday", 4) and _workday(c, today) and 16 <= now.hour < 21:
        uid, mk = _uid(store, w["key"]), f"ctl:week:{today.isoformat()}"
        if uid and not store.meta_get(mk):
            m = await _send(client, uid, w["text"])
            if m:
                store.meta_set(mk, str(m.id))
                done.append("haftalik")
    if 9 <= now.hour < 21:
        r = await approved_send(client, store, today)
        if r:
            done.append(r)
    if today.day == 3 and 9 <= now.hour < 20:
        r = await monthly_report(client, store, c, today)
        if r:
            done.append(r)
        r = await reconcile_month(client, store, c, today)
        if r:
            done.append(r)
    if today.day == 1 and 9 <= now.hour < 20:
        for a in c.get("monthly_ask", []):
            uid, mk = _uid(store, a["key"]), f"ctl:mon:{today:%Y-%m}:{a['key']}"
            if uid and not store.meta_get(mk):
                m = await _send(client, uid, a["text"])
                if m:
                    store.meta_set(mk, str(m.id))
                    done.append("oylik so'rov")
    return f"nazorat: {len(done)} ta amal" + (f" ({', '.join(sorted(set(done)))})" if done else "")


def _summarize(text: str) -> str | None:
    """Gemini bilan qisqa raqamli xulosa (bo'lmasa None)."""
    try:
        from .humanize import _call
        from .voice import api_key
        key = api_key()
        if not key:
            return None
        prompt = ("Сен клиника раҳбарининг ёрдамчисисан. Қуйида ходимларнинг бир ойлик кунлик ҳисоботлари. "
                  "Ҳар бир ходим бўйича жами мурожаат, ёзилган, келган бемор сонини ва муаммоларни ҳисобла; "
                  "ҳафталик ва Лазизбек ҳисоботидан асосийларини ол. Ўзбек кирилл тилида, 15 қатордан ошмасин. "
                  'JSON: {"text": "..."}\n\n' + text[:60000])
        return _call(key, prompt).get("text")
    except Exception as exc:  # noqa: BLE001
        log.warning("xulosa: %s", type(exc).__name__)
        return None


async def monthly_report(client, store, c: dict, today: date) -> str | None:
    mk = f"ctl:report:{today:%Y-%m}"
    if store.meta_get(mk):
        return None
    start = date.fromisoformat(store.meta_get("ctl:report_from") or c["start"])
    end = today - timedelta(days=1)
    if (end - start).days + 1 < MIN_DAYS:
        store.meta_set(mk, "keyingi oyga qo'shildi")
        return None
    lines, raw = [], []
    for p in c["people"]:
        days = rep = rem = 0
        d = start
        while d <= end:
            base = f"ctl:{d.isoformat()}:{p['key']}"
            if store.meta_get(base + ":pm"):
                days += 1
                got = store.meta_get(base + ":rep")
                rep += bool(got)
                rem += bool(store.meta_get(base + ":rem"))
                if got:
                    raw.append(f"{p['ism']} {d:%d.%m}: " + " | ".join(json.loads(got)))
            d += timedelta(days=1)
        pct = round(100 * rep / days) if days else 0
        mark = "✅" if pct >= 90 else "⚠️" if pct >= 60 else "❌"
        lines.append(f"{mark} {p['ism']}: {rep}/{days} кун ҳисобот берди ({pct}%), {rem} марта эслатилди")
        if p.get("started"):
            st0 = date.fromisoformat(p["started"])
            months = (today.year - st0.year) * 12 + today.month - st0.month
            if months >= 33:
                lines.append(f"   🔄 {p['ism']} {months // 12} йил {months % 12} ойдан бери ишлаяпти — "
                             f"3 йилга яқин: 3–6 ойга ротация (бошқа ишга ўтказиш) режалаштиринг")
    weeks = 0
    for k, v in store.meta_items("ctl:week:"):
        d = date.fromisoformat(k.split(":")[2])
        if start <= d <= end:
            w = c.get("weekly") or {}
            uid = _uid(store, w.get("key", ""))
            rep = await _replies(client, uid, int(v)) if uid else []
            weeks += bool(rep)
            if rep:
                raw.append(f"Ҳафталик {d:%d.%m}: " + " | ".join(rep)[:3000])
    for a in c.get("monthly_ask", []):
        v = store.meta_get(f"ctl:mon:{today:%Y-%m}:{a['key']}")
        if a.get("reconcile"):
            continue
        uid = _uid(store, a["key"])
        if v and uid:
            rep = await _replies(client, uid, int(v))
            if rep:
                raw.append("Маркетолог: " + " | ".join(rep)[:3000])
    summary = await asyncio.to_thread(_summarize, "\n".join(raw)) if raw else None
    text = (f"📊 Ходимлар назорати — {start:%d.%m.%Y}–{end:%d.%m.%Y}\n\n"
            "Чек-лист ва регламент ҳар иш куни берилди. Кунлик ҳисобот:\n" + "\n".join(lines)
            + f"\nҲафталик ҳисобот (Элмира): {weeks} та"
            + (f"\n\n📝 Ҳисоботлардан хулоса:\n{summary}" if summary else ""))
    if await tg.send(client, "me", text):
        store.meta_set(mk, "sent")
        store.meta_set("ctl:report_from", today.isoformat())
        return "oylik hisobot"
    return None


def _numbers(text: str) -> dict:
    """Elmiraning oylik hisobotidan: qo'ng'iroqlar va sotuvlar soni."""
    try:
        from .humanize import _call
        from .voice import api_key
        key = api_key()
        if key:
            r = _call(key, "Матндан фақат рақамларни ол: жами қўнғироқлар сони (calls) ва сотувлар сони — қабулга "
                           "ёзилиб келиб тўлов қилган беморлар (sales). Йўқ бўлса null. "
                           'JSON: {"calls": int|null, "sales": int|null}\n\n' + text[:6000])
            return {"calls": r.get("calls"), "sales": r.get("sales")}
    except Exception as exc:  # noqa: BLE001
        log.warning("raqamlar: %s", type(exc).__name__)
    import re
    out = {"calls": None, "sales": None}
    for k, words in (("calls", r"қўнғироқ|кунгирок|qo.?ng.?iroq|звон"), ("sales", r"сотув|sotuv|продаж|келди|keldi")):
        m = re.search(rf"(?:{words})\D{{0,20}}(\d+)|(\d+)\D{{0,20}}(?:{words})", text, re.I)
        if m:
            out[k] = int(m.group(1) or m.group(2))
    return out


async def reconcile_month(client, store, c: dict, today: date) -> str | None:
    """Novamed xulosalari (to'lab kelganlar) + «Qabul kardiolog» zapislari ↔ Elmiraning oylik hisoboti."""
    rc = c.get("reconcile")
    mk = f"ctl:rec:{today:%Y-%m}"
    if not rc or store.meta_get(mk):
        return None
    from . import reconcile
    prev = today.replace(day=1) - timedelta(days=1)
    text, stats = await reconcile.monthly_report(client, prev.year, prev.month)
    vis = stats.get("visits", {}).get("visits", [])
    new = sum(1 for v in vis if v["kind"] == "new")
    paid = new + sum(1 for v in vis if v["kind"] == "paid_repeat")
    via = len(stats["came"])
    uid = _uid(store, rc["key"])
    v = store.meta_get(f"ctl:mon:{today:%Y-%m}:{rc['key']}")
    rep = await _replies(client, uid, int(v)) if (uid and v) else []
    nums = await asyncio.to_thread(_numbers, "\n".join(rep)) if rep else {"calls": None, "sales": None}
    if not rep:
        verdict = "❔ Элмира ойлик ҳисоботни ҳали юбормади"
    elif nums["sales"] is None:
        verdict = "❔ Элмиранинг ҳисоботидан сотув сонини ажрата олмадим — ўзингиз кўриб чиқинг"
    elif nums["sales"] == paid:
        verdict = "✅ Элмиранинг сотув сони клиника маълумоти билан тўғри келди"
    else:
        verdict = f"⚠️ Фарқ: Элмира {nums['sales']} та сотув деди, клиникада {paid} та бемор тўлов қилиб келган"
    head = (f"🧾 Солиштириш — {prev:%m.%Y}\n"
            f"Тўлов қилиб келган бемор (Новамед хулосалари): {paid} (янги {new}, пуллик қайта {paid - new})\n"
            f"Шулардан «Qabul kardiolog» записи орқали: {via}\n"
            f"Элмира ҳисоботи: қўнғироқ {nums['calls'] if nums['calls'] is not None else '—'}, "
            f"сотув {nums['sales'] if nums['sales'] is not None else '—'}\n{verdict}\n\n")
    kpi_lines = kpi_text(store, c, vis)
    if kpi_lines:
        head += kpi_lines + "\n\n"
    tell = ""
    if uid and rc.get("tell"):
        tell = rc["tell"].format(month=f"{prev:%m.%Y}", paid=paid, via=via,
                                 sales=nums["sales"] if nums["sales"] is not None else "—")
        head += ("Элмирага шу хабар юборилади (сиз тасдиқлагандан кейин):\n«" + tell + "»\n"
                 "Юбориш учун «Избранное»га «Тасдиқ» деб ёзинг. Ёзмасангиз, юборилмайди.\n\n")
    ok, last = True, None
    for part in tg.split_text(head + text):
        m = await tg.send(client, "me", part)
        ok = bool(m) and ok
        last = getattr(m, "id", last)
    if ok:
        store.meta_set(mk, "sent")
        if tell and last:
            store.meta_set("ctl:rec:pend", json.dumps({"uid": uid, "text": tell, "after": last,
                                                       "until": (today + timedelta(days=14)).isoformat()},
                                                      ensure_ascii=False))
        return "solishtirish"
    return None


_OK = re.compile(r"^\s*(тасдиқ|тасдик|tasdiq|tasdik|ҳа|ha|да|юбор|yubor)\b", re.I)


async def approved_send(client, store, today: date) -> str | None:
    """Doktor «Тасдиқ» deb yozgandan keyingina solishtirish raqamlari Elmiraga ketadi."""
    raw = store.meta_get("ctl:rec:pend")
    if not raw:
        return None
    p = json.loads(raw)
    if today.isoformat() > p["until"]:
        store.meta_set("ctl:rec:pend", "")
        return "solishtirish: tasdiqlanmadi"
    async for m in client.iter_messages("me", min_id=p["after"], limit=50):
        if _OK.match(m.message or ""):
            if await _send(client, p["uid"], p["text"]):
                store.meta_set("ctl:rec:pend", "")
                await tg.send(client, "me", "✅ Солиштириш рақамлари Элмирага юборилди.")
                return "solishtirish: Elmiraga"
            return None
    return None


def kpi_pay(n: int, tiers: list, price: int) -> int:
    """Pog'onali KPI: har bir pog'ona faqat o'z oralig'idagi bemorlarga (oshgan bemorlarga yuqori foiz)."""
    pay, lo = 0, 0
    for upto, pct in tiers:
        hi = n if upto is None else min(n, upto)
        if hi > lo:
            pay += (hi - lo) * price * pct // 100
        if upto is None or n <= upto:
            break
        lo = upto
    return pay


def kpi_text(store, c: dict, vis: list) -> str:
    """Kim yozgan (zapis yuborgan xodim yoki «… ёзди» belgisi) pul to'lagan bemorlar soni va bonus. Faqat doktorga."""
    k = c.get("kpi")
    if not k:
        return ""
    paid = [v for v in vis if v["kind"] in ("new", "paid_repeat")]
    by_uid = {u: key for key in k["people"] if (u := _uid(store, key))}
    names = {p["key"]: p["ism"] for p in c["people"]}
    cnt = {key: 0 for key in k["people"]}
    unknown = 0
    for v in paid:
        p = v["p"]
        key = by_uid.get(p.get("by")) if p.get("by") else None
        if not key:
            from .reconcile import latin
            low = " " + latin(p.get("btext", "")) + " "
            key = next((kk for kk in k["people"]
                        if names.get(kk) and f" {latin(names[kk]).strip()} " in low), None)
        if key:
            cnt[key] += 1
        else:
            unknown += 1
    out = ["💰 KPI (фақат сизга):"]
    for key, tiers in k["people"].items():
        n = cnt[key]
        pay = kpi_pay(n, tiers, k["price"])
        lo, parts = 0, []
        for up, pct in tiers:
            parts.append(f"{lo + 1}+: {pct}%" if up is None else f"{lo + 1}–{up}: {pct}%")
            lo = up or lo
        head = k.get("head") or {}
        extra = ""
        if head.get("key") == key:
            m = sum(cnt.get(x, 0) for x in head.get("from", []))
            hb = m * k["price"] * head.get("pct", 1) // 100
            pay += hb
            extra = f" + жамоа раҳбари {head.get('pct', 1)}%: {m} та → {hb:,}".replace(",", " ")
        for need, amount in k.get("milestone", {}).get(key, []):
            if n >= need:
                pay += amount
                extra += f" + {need} та режа бонуси {amount:,}".replace(",", " ")
        ok_ = k.get("oklad", {}).get(key, 0)
        out.append(f"• {names.get(key, key)}: {n} та тўлаган бемор{extra} → бонус {pay:,} сўм".replace(",", " ")
                   + f" ({'; '.join(parts)})"
                   + (f"; оклад билан {pay + ok_:,} сўм".replace(",", " ") if ok_ else ""))
    out.append(f"Ким ёзгани аниқланмаган тўлаган беморлар: {unknown}")
    t = k.get("team")
    if t:
        total = len(paid)
        ok = total >= t["plan"]
        out.append(f"👥 Жамоавий KPI: {total} / {t['plan']} тўлаган бемор — "
                   + ("✅ режа бажарилди, ҳамма бонус олади: "
                      + "; ".join(f"{names.get(kk, kk)} {v:,}".replace(",", " ") for kk, v in t["bonus"].items())
                      if ok else "❌ режа бажарилмади, жамоавий бонус йўқ"))
    return "\n".join(out)


async def announce(client, store, c: dict, now: datetime) -> str:
    """Xodimga e'lon: avval doktorga «Избранное»ga ko'rsatiladi; doktor «<Ism>га юбор» deb yozgandan keyingina
    xodimga ketadi. Meta `ann:<id>` = {"me": preview id, "sent": xodimga ketgan id}."""
    out = []
    for a in c.get("announce", []):
        mk = f"ann:{a['id']}"
        st = json.loads(store.meta_get(mk) or "{}")
        if st.get("sent"):
            uid = _uid(store, a["key"])
            h = hashlib.md5(a["text"].encode()).hexdigest()[:12]
            if a.get("edit") and uid and st.get("h", a.get("h0")) != h:
                try:
                    await client.edit_message(uid, st["sent"], a["text"])
                    st["h"] = h
                    store.meta_set(mk, json.dumps(st))
                    await tg.send(client, "me", f"✏️ {a['ism']}га юборилган хабар таҳрирланди.")
                    out.append("e'lon: tahrir")
                except Exception as exc:  # noqa: BLE001
                    log.warning("tahrir: %s", type(exc).__name__)
            if a.get("ask_reply") and uid and not st.get("replied"):
                rep = await _replies(client, uid, st["sent"])
                if rep:
                    st["replied"] = True
                    store.meta_set(mk, json.dumps(st))
                    await tg.send(client, "me", f"💬 {a['ism']} жавоб берди:\n" + "\n".join(rep)[:3500])
                    out.append("e'lon: javob")
            continue
        uid = _uid(store, a["key"])
        if a.get("not_before") and now.date().isoformat() < a["not_before"]:
            continue
        if a.get("approved") and uid and 9 <= now.hour < 21:
            # doktor Claude chatida «jo'nat» dedi — «Избранное»dagi tasdiqni kutmaymiz
            sm = await _send(client, uid, a["text"])
            if sm:
                st["sent"] = sm.id
                store.meta_set(mk, json.dumps(st))
                await tg.send(client, "me", f"✅ Хабар {a['ism']}га юборилди.")
                out.append("e'lon: xodimga yuborildi")
            continue
        if not st.get("me"):
            if not (9 <= now.hour < 21):
                continue
            note = (f"👀 {a['ism']}га юбориладиган хабар (ҳали ЮБОРИЛМАДИ). Тўғри бўлса, «Избранное»га "
                    f"«{a['ism']}га юбор» деб ёзинг:\n\n")
            m = await tg.send(client, "me", note + a["text"])
            if m:
                store.meta_set(mk, json.dumps({"me": m.id}))
                out.append("e'lon: doktorga ko'rsatildi")
            continue
        if not uid:
            continue
        names = "|".join(re.escape(x[:4]) for x in (a["ism"], a.get("lat", "")) if x)
        want = re.compile(rf"^\s*({names})\w*\s+(юбор|yubor)", re.I)
        async for m in client.iter_messages("me", min_id=st["me"], limit=50):
            if want.match(m.message or ""):
                sm = await _send(client, uid, a["text"])
                if sm:
                    st["sent"] = sm.id
                    store.meta_set(mk, json.dumps(st))
                    await tg.send(client, "me", f"✅ Хабар {a['ism']}га юборилди.")
                    out.append("e'lon: xodimga yuborildi")
                break
    return ", ".join(out)
