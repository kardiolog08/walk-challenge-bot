"""Ovozli xabar va dumaloq videolarni Gemini (bepul) bilan tinglab, doktor nomidan qisqa javob.

Doktor 2026-12-11: «har bitta audiosiga javob berib tur», «nima bepul bo'lsa». Kalit doktorning Google
akkauntidan (aistudio.google.com), GitHub issue orqali kiritiladi va keshda `gemini/key.json` da turadi.

Xavfsizlik: AI tibbiy maslahat bermaydi. Sog'liq haqida savol yoki shikoyat bo'lsa ishtirokchiga hech narsa
yozilmaydi — matni doktorning «Избранное»siga boradi, u o'zi javob beradi.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

log = logging.getLogger("voice")

KEY_FILE = Path(__file__).resolve().parents[2] / "gemini" / "key.json"
MODELS = ["gemini-flash-latest", "gemini-flash-lite-latest"]  # 2.5-flash yangi kalitlarga yopilgan (2026-12)
MAX_PER_PASS = 12
MAX_BYTES = 18 * 1024 * 1024
PAUSE = 7  # bepul daraja: daqiqasiga ~10 so'rov
ACTION = "live:voice"

PROMPT = """Сен кардиолог шифокор Машҳура Сирожиддиновнанинг ёрдамчисисан. У беморлар ва танишлари учун
«юриш челленжи» ўтказяпти: ҳар куни юриш видеоси, шагомер расми ва «Савдогарлар устози» аудиокитобини тинглаш.
Иштирокчи: {ism}. Қуйидаги ovozli xabar / dumaloq videoни тингла (ўзбекча кирилл/лотин ёки русча бўлиши мумкин).

Фақат JSON қайтар:
{{"category": "book" | "health" | "walk" | "chat" | "empty",
  "transcript": "нима деганининг қисқа мазмуни, 1-3 гап",
  "reply": "докторнинг жавоби ёки бўш",
  "red_flag": bool, "sys": int|null, "dia": int|null, "chest_pain": bool, "dyspnea": bool, "syncope": bool}}

category:
- book — китоб (Савдогарлар устози) ҳақида гапирди, мазмунини айтиб берди;
- health — соғлиғи, дори, босим, юрак, оғриқ, таҳлил ҳақида савол ёки шикоят (ҳатто бир оғиз бўлса ҳам);
- walk — юриш видеоси, гапсиз ёки фақат «юрдим», «бугунги юриш» каби;
- chat — салом, раҳмат, ҳазил, оддий гап;
- empty — эшитиб бўлмади ёки гап йўқ.

reply қоидалари:
- докторнинг ўзи ёзгандек, ўзбек кириллицасида, 1-2 қисқа гап, илиқ, {ism} деб мурожаат;
- оҳанг: ишончли шифокор катта одамга гапиргандек — илиқ, ҳурматли, лекин ялинмасдан, узр сўрамасдан, ортиқча тушунтирмасдан; битта аниқ иш сўра ва қисқа «нима учун»ини айт; бошқа шифокорлар ҳақида гапирма, уларни таққослама ёки танқид қилма;
- book: мазмунидан битта аниқ нарсани айтиб мақта («Жуда зўр», «Қойил», «давом этамиз, тўхтамаймиз»);
- chat: қисқа илиқ жавоб;
- walk, empty, health: reply бўш бўлсин;
- ҳеч қачон тиббий маслаҳат, ташхис, дори номи ёзма; жарима ҳақида ёзма.

red_flag = true фақат: гапирувчининг ўзида ҳозир/яқинда кўкракда ёки юракда оғриқ, нафас қисиши, ҳушдан кетиш,
ёки айтган қон босими юқориси ≥180 ёки пасти ≥110 (sys/dia — айтган бўлса). «нафас машқи», эски касаллик ҳақида
ҳикоя — red_flag эмас.
"""


def api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    try:
        return json.loads(KEY_FILE.read_text(encoding="utf-8")).get("key", "").strip()
    except Exception:  # noqa: BLE001
        pass
    from .config import load_secrets  # Claude doktorning Google loyihasida yaratgan kalit (shifrlab kiritilgan)
    return str(load_secrets().get("gemini_key", "")).strip()


class RateLimited(Exception):
    pass


class KeyProblem(Exception):
    pass


class Transient(Exception):
    """Gemini vaqtincha band (5xx) — keyingi tekshiruvda qayta uriniladi."""


def _ask(key: str, model: str, mime: str, data: bytes, ism: str) -> dict:
    body = {
        "contents": [{"parts": [
            {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}},
            {"text": PROMPT.format(ism=ism)},
        ]}],
        "generationConfig": {"response_mime_type": "application/json", "temperature": 0.4},
    }
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            out = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited() from exc
        detail = exc.read()[:300].decode("utf-8", "replace")
        if exc.code in (401, 403) or "API key" in detail or "API_KEY" in detail:
            raise KeyProblem(detail) from exc
        if exc.code >= 500:
            raise Transient(f"Gemini HTTP {exc.code}") from exc
        raise RuntimeError(f"Gemini HTTP {exc.code}: {detail}") from exc
    text = out["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text)


def ask(key: str, mime: str, data: bytes, ism: str) -> dict:
    last = None
    for model in MODELS:
        try:
            return _ask(key, model, mime, data, ism)
        except (RateLimited, KeyProblem):
            raise
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("Gemini (%s) xato: %s", model, exc)
    if isinstance(last, Transient):
        raise last
    raise RuntimeError(str(last))


def _mime(msg) -> str | None:
    if msg.video_note is not None:
        return "video/mp4"
    if msg.voice is not None:
        return getattr(msg.file, "mime_type", None) or "audio/ogg"
    if msg.audio is not None:
        return getattr(msg.file, "mime_type", None) or "audio/mpeg"
    return None


async def answer_voices(mon, day: date) -> str:
    """Bugungi ovozli xabar va dumaloq videolarni tinglab, javob beradi. Natija qatorini qaytaradi."""
    from .status import compute_status, greeting_name

    key = api_key()
    if not key:
        return "ovoz: Gemini kaliti yo'q — o'tkazib yuborildi"
    dkey = day.isoformat()
    done_n = replied = to_doctor = 0
    for user in list(mon.users.values()):
        if done_n >= MAX_PER_PASS:
            break
        p = mon.store.participant(user.id)
        if p is None:
            continue
        rows = mon.store.submissions(dkey, user.id)
        done = set(filter(None, (mon.store.action_detail(dkey, ACTION, user.id) or "").split(",")))
        todo = [r for r in rows if str(r["msg_id"]) not in done
                and (r["kind"] in ("voice", "audio") or (r["kind"] == "video" and r["note"] == "dumaloq video"))]
        if not todo:
            continue
        st = compute_status(mon.cfg, day, p, rows)
        name, ism = st.name, greeting_name(st)
        for row in todo:
            if done_n >= MAX_PER_PASS:
                break
            mid = row["msg_id"]
            try:
                msg = await mon.client.get_messages(user, ids=mid)
                mime = _mime(msg) if msg else None
                size = getattr(getattr(msg, "file", None), "size", 0) or 0
                if mime and size <= MAX_BYTES:
                    data = await mon.client.download_media(msg, file=bytes)
                    res = await asyncio.to_thread(ask, key, mime, data, ism)
                    done_n += 1
                    cat = res.get("category", "")
                    reply = (res.get("reply") or "").strip()
                    summary = (res.get("transcript") or "").strip()
                    log.info("Ovoz → %s: %s", name, cat)
                    if summary:  # humanize keyingi xabarlarda shu mazmunni ham o'qiydi (doktor 12-20)
                        mon.store.meta_set(f"voice_tr:{user.id}:{mid}", summary[:300])
                    if cat == "book" and row["kind"] in ("voice", "audio") and not row["task"]:
                        mon.store.save_submission(user.id, mid, row["day"], row["ts"], row["kind"], "kitob", "ai",
                                                  row["steps"], bool(row["tall"]), "kitob (ovoz, AI)")
                    from .redflag import FLAGS, bp_high, escalate
                    why = [label for k, label in FLAGS.items() if res.get(k) is True]
                    if bp_high(res.get("sys"), res.get("dia")):
                        why.insert(0, f"bosim {res.get('sys')}/{res.get('dia')}")
                    if res.get("red_flag") is True or why:
                        to_doctor += 1
                        if not await escalate(mon, user, name, why, summary or "(ovozli xabar)",
                                              "ovozli xabar", day):
                            await mon.client.send_message("me", f"🩺 {name} (ovozli, bugun 103 haqida yozilgan):\n«{summary}»")
                    elif cat == "health":
                        to_doctor += 1
                        await mon.client.send_message(
                            "me", f"🩺 {name} sog'lig'i haqida yozdi (ovozli):\n«{summary}»\n\n"
                                  f"Javobni o'zingiz yozing — bot bu haqda hech narsa yozmadi.")
                    elif cat in ("book", "chat") and reply:
                        if await mon.deliver(user, name, reply):
                            replied += 1
                    await asyncio.sleep(PAUSE)
            except KeyProblem as exc:
                log.error("Gemini kaliti ishlamadi: %s", exc)
                if not mon.store.meta_get(f"voice_key_alert:{dkey}"):
                    mon.store.meta_set(f"voice_key_alert:{dkey}", "1")
                    await mon.client.send_message("me", "⚠️ Gemini kaliti ishlamadi — ovozli xabarlarga javob "
                                                        "to'xtadi. Yangi kalit kerak bo'lishi mumkin.")
                return "ovoz: Gemini kaliti ishlamadi"
            except RateLimited:
                log.warning("Gemini bepul cheklovi (429) — qolganlari keyingi tekshiruvda")
                return f"ovoz: {done_n} ta tinglandi, {replied} ta javob, {to_doctor} ta doktorga (cheklov)"
            except Transient as exc:
                log.warning("%s — keyingi tekshiruvda qayta uriniladi", exc)
                continue
            except Exception:  # noqa: BLE001
                log.exception("Ovozli xabarni tekshirishda xato")
            done.add(str(mid))
            mon.store.set_action(dkey, ACTION, user.id, ",".join(sorted(done)))
    return f"ovoz: {done_n} ta tinglandi, {replied} ta javob, {to_doctor} ta doktorga"
