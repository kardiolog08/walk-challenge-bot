"""Xabarlarni «odam yozgandek» qilish: Gemini chatdagi oxirgi yozishmani o'qib, tayyor matnni doktor uslubida,
har kuni har xil qilib qayta yozadi. Kerakli ma'lumot (nima yetishmayapti, karta, chek) saqlanadi.

Doktor 2026-12-13: «Har xil qilib har kuni yozuvlarni har xil jo'nat. Odam jo'natgandek, xuddi o'zim
jo'natgandek, tepadagi xabarlarni o'qib chiqasan».
Gemini ishlamasa — asl matn ketadi (hech narsa to'xtamaydi).
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request

from .voice import MODELS, api_key

log = logging.getLogger("humanize")

HISTORY = 20
STORE = None  # gh_run o'rnatadi: ovozli xabarlar mazmuni (meta voice_tr:<uid>:<msg>)

PROMPT = """Сен кардиолог шифокор Машҳура Сирожиддиновнасан. Юриш челленжи иштирокчисига Telegramда ўзинг ёзяпсан.
Иштирокчи: {ism}. Хабар мақсади: {purpose}.

Чатдаги охирги ёзишма (эскидан янгига):
{history}

Тайёр хабар (мазмуни шу бўлиши керак):
<<<
{base}
>>>

Шу хабарни қайта ёз:
- ўзинг ёзгандек табиий, жонли, ўзбек кириллицасида, қисқа; ҳар сафар бошқача сўзлар билан, шаблонга ўхшамасин;
- юқоридаги ёзишмани ҳисобга ол: кеча нима деган бўлса (касал, сафарда, оиласида гап бор, раҳмат деган) — шунга мос ёз,
  ўша гапни такрорлама, кечаги хабаринг билан бир хил бўлмасин;
- тайёр хабардаги ҳамма муҳим маълумотни сақла (нима етишмаяпти, муддат, сумма, карта рақами, чек) — рақамларни ўзгартирма;
- тайёр хабарда жарима бўлмаса — жарима ҳақида ёзма; тайёр хабарда китоб бўлмаса — китоб ҳақида ёзма ва сўрама;
- оҳанг: ишончли шифокор катта одамга гапиргандек — илиқ, ҳурматли, лекин ялинмасдан, узр сўрамасдан, ортиқча тушунтирмасдан; битта аниқ иш сўра ва қисқа «нима учун»ини айт; бошқа шифокорлар ҳақида гапирма, уларни таққослама ёки танқид қилма;
- тиббий маслаҳат, ташхис, дори ёзма; 1-2 та эмодзи етарли.
{extra}
Фақат JSON қайтар: {{"text": "...", "skip": false, "why": ""}}
"""

FINE_EXTRA = """- агар ёзишмадан узрли сабаб кўринса (касал, шифохонада, яқини вафот этган, сафарда ва ҳ.к.), "skip": true қил ва
  "why" га сабабни қисқа ёз — бундай одамга жарима ёзилмайди, доктор ўзи ҳал қилади."""


def _marker(msg) -> str:
    if msg.video_note is not None:
        return "[думалоқ видео]"
    if msg.voice is not None:
        return "[овозли хабар]"
    if msg.video is not None:
        return "[видео]"
    if msg.photo is not None:
        return "[расм]"
    if msg.document is not None:
        return "[файл]"
    return ""


async def history_text(client, user, ism: str) -> str:
    try:
        msgs = await client.get_messages(user, limit=HISTORY)
    except Exception as exc:  # noqa: BLE001
        log.warning("Chat tarixini o'qib bo'lmadi: %s", exc)
        return "(ёзишма йўқ)"
    lines = []
    for m in reversed(msgs):
        who = "Доктор" if m.out else ism
        tr = STORE.meta_get(f"voice_tr:{user.id}:{m.id}") if STORE is not None and not m.out else None
        body = " ".join(filter(None, [_marker(m), f"(мазмуни: {tr})" if tr else "",
                                      (m.message or "").strip()]))[:400]
        if body:
            lines.append(f"{m.date:%d.%m %H:%M} {who}: {body}")
    return "\n".join(lines) or "(ёзишма йўқ)"


def _call(key: str, prompt: str) -> dict:
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"response_mime_type": "application/json", "temperature": 0.9}}
    last = None
    for model in MODELS:
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                out = json.loads(resp.read())
            return json.loads(out["candidates"][0]["content"]["parts"][0]["text"])
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise RuntimeError(str(last))


async def rewrite(client, user, ism: str, base: str, purpose: str, fine: bool = False,
                  keep: tuple = ()) -> tuple[str | None, str]:
    """(matn, sabab). matn None bo'lsa — yubormaslik kerak (faqat jarimada: uzrli sabab). Xato bo'lsa — asl matn."""
    key = api_key()
    if not key:
        return base, ""
    hist = await history_text(client, user, ism)
    prompt = PROMPT.format(ism=ism, purpose=purpose, history=hist, base=base.strip(),
                           extra=FINE_EXTRA if fine else "")
    try:
        res = await asyncio.to_thread(_call, key, prompt)
    except Exception as exc:  # noqa: BLE001
        log.warning("Matnni qayta yozib bo'lmadi, asl matn ketadi: %s", exc)
        return base, ""
    if fine and res.get("skip"):
        return None, str(res.get("why") or "")
    text = str(res.get("text") or "").strip()
    if len(text) < 15 or any(k and k not in text for k in keep):
        return base, ""  # muhim narsa (karta raqami, summa) tushib qolgan bo'lsa — asl matn
    await asyncio.sleep(4)  # bepul daraja: daqiqasiga ~10 so'rov
    return text, ""
