"""Jarima haqida xabar (doktor 2026-12-13): kecha vazifani topshirmagan VA eslatmaga javob bermaganlarga
ertalab, kelishuvga ko'ra jarima va karta raqami. Javob bergan (sababini aytgan) odamga yozilmaydi.

Har kim uchun kuniga bir marta (action `live:fine_notice`). Karta raqami git'da emas, `data/secrets.json`
`fine_card` da. Gemini chatdan uzrli sabab ko'rsa (kasal va h.k.) — yubormaydi, doktorga xabar beradi.
"""
from __future__ import annotations

import logging
from datetime import time, timedelta

from . import humanize
from .config import load_secrets
from .pause import _match
from .status import P_LABEL, compute_status, greeting_name

log = logging.getLogger("fines")

START, END = time(8, 0), time(21, 0)
ACTION = "live:fine_notice"
SUM_PER_USD = 12000  # doktor: 50$ = 600 000 сўм

DEFAULT = """Ассалому алайкум, {ism}. Кеча ({sana}) {qolgan} келмади, эслатганимда ҳам жавоб бўлмади.
Бошидан келишганимиздек, бу нарса сизнинг соғлиғингиз учун — соғлиғингиз жойида бўлса ҳам юрмаяпсиз 🙁
Илтимос, {jarima} жаримани шу картага ташлаб, чекини юбориб қўйинг:
{karta}
Бугун яна давом этамиз, тўхтамаймиз! ❤️"""


# Doktor 2026-12-20: «asosiy maqsad straf olish emas — yurg'izish». Psixologdek yondashish.
# 1) Bu odamlarga jarima umuman yozilmaydi, toki muntazam yura boshlamaguncha (oxirgi 7 kun hammasi bajarilgan) —
#    o'rniga hol-ahvol + «kutyapman, natijaga birga erishamiz» (har 2 kunda).
COACH_ONLY: tuple = ()  # bot/people.py (shifrlangan private.enc)
# 2) Boshqalar: 1–2 kun yurmay qolsa — avval hol-ahvol (jarimasiz). Jarima faqat ketma-ket 3+ kun, eslatmaga ham
#    javob bermagan va chatda (ovozli xabarlar mazmuni ham) uzrli sabab yo'q bo'lsa.
FINE_AFTER_DAYS = 3
REGULAR_DAYS = 7
CARE_ACTION = "live:care"

CARE = """Ассалому алайкум, {ism}! Яхшимисиз, соғлиғингиз жойидами? 🙂
Кеча сиздан хабар бўлмади — бирор нарса бўлмадими, деб ўйлаб қолдим.
Сизни кутяпман. Бугун 15–20 дақиқа бўлса ҳам юриб келсак, жуда зўр бўлади ❤️"""

COACH = """Ассалому алайкум, {ism}! Қалайсиз, кайфиятлар яхшими? 🙂
Сизни ўйлаб турдим. Бошлаш энг қийини, лекин биринчи қадамни қўйсангиз, қолгани осон бўлади.
Бугун кичкина бўлса ҳам — 10–15 дақиқа юриб, видеосини юборинг. Сизни кутяпман, бирга натижага эришамиз 💪❤️"""

CARE_PURPOSE = ("психолог сифатида ёз: аввал ҳол-аҳвол сўра, самимий ғамхўрлик кўрсат, айбдор қилма ва уялтирма; "
                "унинг ўзига ишонтир, илгари қилган ютуғи бўлса эслат; кичкина, аниқ, осон қадам таклиф қил (бугун "
                "10–20 дақиқа); умумий мақсадни эслат — соғлиқ, бирга натижага эришамиз, сизни кутяпман. "
                "ЖАРИМА ҲАҚИДА УМУМАН ЁЗМА. Ёзишмада (овозли хабарлар мазмуни ҳам) касал бўлгани, босими ошгани "
                "ёки бошқа узрли сабаб айтилган бўлса — юришни сўрама, тузалиб кетишини тила, «ўзингизни яхши ҳис "
                "қилганингизда давом этамиз» де.")


def miss_streak(store, uid: int, last) -> int:
    n = 0
    while n < 30 and store.db.execute("SELECT 1 FROM fines WHERE day=? AND user_id=? AND mode='live'",
                                      ((last - timedelta(days=n)).isoformat(), uid)).fetchone():
        n += 1
    return n


def walks_regularly(store, uid: int, last) -> bool:
    for n in range(REGULAR_DAYS):
        d = (last - timedelta(days=n)).isoformat()
        if store.db.execute("SELECT 1 FROM fines WHERE day=? AND user_id=? AND mode='live'", (d, uid)).fetchone() \
                or not store.submissions(d, uid):
            return False
    return True


async def _care(mon, user, p, yday, coach: bool) -> bool:
    store = mon.store
    if coach:  # har 2 kunda bir
        prev = store.meta_get(f"care_last:{user.id}")
        if prev and prev >= yday.isoformat():
            return False
    st = compute_status(mon.cfg, yday, p, [])
    ism = greeting_name(st)
    base = (COACH if coach else CARE).format(ism=ism)
    text, _ = await humanize.rewrite(mon.client, user, ism, base, CARE_PURPOSE)
    if text and await mon.deliver(user, st.name, text):
        store.meta_set(f"care_last:{user.id}", (yday + timedelta(days=1)).isoformat())
        return True
    return False


async def send_fine_notices(mon, now) -> str:
    cfg, store = mon.cfg, mon.store
    if not cfg.live:
        return "jarima: TEST rejimi"
    if not (START <= now.time() < END):
        return "jarima: vaqti emas (08:00–21:00)"
    card = str(load_secrets().get("fine_card", "")).strip()
    if not card:
        return "jarima: karta raqami kiritilmagan"
    yday = now.date() - timedelta(days=1)
    ykey = yday.isoformat()
    rows = store.db.execute("SELECT user_id, amount, missing FROM fines WHERE day=? AND mode='live'",
                            (ykey,)).fetchall()
    sent = skipped = cared = 0
    for row in rows:
        uid = row["user_id"]
        user = mon.users.get(uid)
        if user is None or store.action_done(ykey, ACTION, uid):
            continue
        p = store.participant(uid)
        who = f"{p['name']} {p['first_name'] or ''}".lower() if p else ""
        coach = _match(who, COACH_ONLY) and not walks_regularly(store, uid, yday)
        if coach or miss_streak(store, uid, yday) < FINE_AFTER_DAYS:
            ok = await _care(mon, user, p, yday, coach)
            store.set_action(ykey, ACTION, uid, ("murabbiy" if coach else "hol-ahvol") + (": yuborildi" if ok else ""))
            cared += ok
            continue
        r = store.db.execute("SELECT ts FROM actions WHERE day=? AND kind='live:remind1' AND user_id=?",
                             (ykey, uid)).fetchone()
        if r is None:
            store.set_action(ykey, ACTION, uid, "eslatma olmagan")
            continue  # eslatma bormagan bo'lsa «javob bermadi» deb bo'lmaydi
        answered = store.db.execute("SELECT 1 FROM submissions WHERE user_id=? AND ts>?",
                                    (uid, r["ts"])).fetchone()
        if answered:
            store.set_action(ykey, ACTION, uid, "javob bergan")
            continue
        label = cfg.money(row["amount"])
        if cfg.fine_currency == "$":
            label = f"{int(row['amount'] * SUM_PER_USD):,} сўм".replace(",", " ") + f" ({int(row['amount'])}$)"
        st = compute_status(cfg, yday, p, store.submissions(ykey, uid))
        ism = greeting_name(st)
        qolgan = ", ".join(P_LABEL.get(t, t) for t in row["missing"].split(",") if t) or "вазифа"
        tpl = cfg.texts.get("jarima_xabar")
        base = (tpl or DEFAULT).format(ism=ism, sana=f"{yday:%d.%m}", qolgan=qolgan,
                                       jarima=label, karta=card)
        text, why = await humanize.rewrite(mon.client, user, ism, base,
                                           "жарима: кеча вазифа келмади, эслатмага жавоб бермади — келишувга кўра "
                                           "жаримани картага ташлаб чекини юборишини сўра", fine=True,
                                           keep=(card, label.split(" (")[0]))
        if text is None:
            skipped += 1
            store.set_action(ykey, ACTION, uid, f"uzrli: {why}"[:200])
            await mon.client.send_message("me", f"ℹ️ {st.name} ga jarima xabari yuborilmadi — chatda uzrli sabab "
                                                f"ko'rindi: {why}\nO'zingiz hal qilasiz.")
            continue
        if await mon.deliver(user, st.name, text):
            store.set_action(ykey, ACTION, uid, "yuborildi")
            sent += 1
    log.info("Jarima xabari: %d ta yuborildi, %d ta uzrli, %d ta hol-ahvol", sent, skipped, cared)
    return f"jarima: {sent} ta yuborildi, {skipped} ta uzrli (doktorga), {cared} ta hol-ahvol/ruhlantirish"
