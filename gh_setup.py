"""Telegramga ulanishni GitHub Issue orqali, doktor faqat kodlarni yozadigan qilib bajaradi.

Bosqichlar (holat data/setup.json da, Actions keshida saqlanadi):
  1. Issue matnida telefon raqam → my.telegram.org kodi yuboriladi.
  2. Izohda my.telegram.org kodi → api_id/api_hash olinadi (ilova yo'q bo'lsa yaratiladi),
     keyin Telegram kirish kodi yuboriladi.
  3. Izohda Telegram kodi → kirish. Ikki bosqichli parol kerak bo'lsa — 4-bosqich.
Kod yozilgan izohlar ishlatilgandan keyin o'chiriladi. Maxfiy qiymatlar logga chiqmaydi.
Javob matni GITHUB_OUTPUT orqali emas, data/../reply.txt fayliga yoziladi (workflow uni issue'ga yozadi).
"""
from __future__ import annotations

import asyncio
import base64
import subprocess
import html
import http.cookiejar
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bot import tg  # noqa: E402
from bot.config import DATA_DIR, SESSION_PATH, load_secrets, save_secrets  # noqa: E402

STATE = DATA_DIR / "setup.json"
REPLY = Path(__file__).resolve().parent / "reply.txt"
MY = "https://my.telegram.org"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def say(text: str) -> None:
    REPLY.write_text(text, encoding="utf-8")
    print(text)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st), encoding="utf-8")


# ---------------- my.telegram.org ----------------
def _opener(cookies: dict | None = None):
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [("User-Agent", UA), ("Origin", MY), ("Referer", MY + "/auth")]
    if cookies:
        op.addheaders.append(("Cookie", "; ".join(f"{k}={v}" for k, v in cookies.items())))
    return op, jar


def _post(op, path: str, data: dict) -> str:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(MY + path, data=body, headers={
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "X-Requested-With": "XMLHttpRequest"})
    with op.open(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _get(op, path: str) -> str:
    with op.open(MY + path, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def my_send_code(phone: str) -> str:
    op, _ = _opener()
    resp = _post(op, "/auth/send_password", {"phone": phone})
    try:
        return json.loads(resp)["random_hash"]
    except (ValueError, KeyError):
        raise RuntimeError(f"my.telegram.org kod yubormadi: {resp[:200]}") from None


def _parse_app(page: str) -> tuple[str, str] | None:
    # 1) xom HTML: "api_id" dan keyingi birinchi son, "api_hash" dan keyingi birinchi 32 ta hex (atributlar ichida ham)
    m_id = re.search(r"api_id.{0,600}?(?<![\w.])(\d{4,12})(?![\w.])", page, re.S | re.I)
    m_hash = re.search(r"api_hash.{0,600}?(?<![0-9a-f])([0-9a-f]{32})(?![0-9a-f])", page, re.S | re.I)
    if m_id and m_hash:
        return m_id.group(1), m_hash.group(1)
    text = html.unescape(re.sub(r"<[^>]+>", " ", page))
    text = re.sub(r"\s+", " ", text)
    m_id = re.search(r"api_id\s*:?\s*(\d{3,12})\b", text)
    m_hash = re.search(r"api_hash\s*:?\s*([0-9a-f]{32})\b", text)
    if m_id and m_hash:
        return m_id.group(1), m_hash.group(1)
    vals = [html.unescape(re.sub(r"<[^>]+>", "", v)).strip()
            for v in re.findall(r'<span[^>]*uneditable-input[^>]*>(.*?)</span>', page, re.S)]
    api_id = next((v for v in vals if v.isdigit()), None)
    api_hash = next((v for v in vals if re.fullmatch(r"[0-9a-f]{32}", v)), None)
    return (api_id, api_hash) if api_id and api_hash else None


def _debug(page: str) -> None:
    """Sahifa tuzilishini logga chiqaradi; raqamlar va uzun hex qatorlar yashiriladi."""
    for key in ("api_id", "api_hash"):
        i = page.find(key)
        if i >= 0:
            snippet = re.sub(r"[0-9]", "9", re.sub(r"[A-Za-z0-9]{12,}", "<hex>", page[i:i + 500]))
            print(f"DEBUG {key}: {snippet!r}")


def my_get_api(phone: str, random_hash: str, code: str) -> tuple[str, str]:
    op, jar = _opener()
    resp = _post(op, "/auth/login", {"phone": phone, "random_hash": random_hash, "password": code})
    if resp.strip() != "true":
        raise ValueError(f"my.telegram.org kodi qabul qilinmadi: {resp[:120]}")
    page = _get(op, "/apps")
    found = _parse_app(page)
    if found:
        return found
    if "App configuration" in page:
        _debug(page)
        raise RuntimeError("my.telegram.org: ilova bor, lekin ma'lumotini o'qib bo'lmadi")
    m = re.search(r'name="hash"\s+value="([^"]+)"', page)
    if not m:
        raise RuntimeError("my.telegram.org: ilova sahifasini o'qib bo'lmadi")
    resp = _post(op, "/apps/create", {
        "hash": m.group(1), "app_title": "Challenge Nazorat", "app_shortname": "challengenazorat",
        "app_url": "", "app_platform": "desktop", "app_desc": "Challenge monitor"})
    found = _parse_app(resp) or _parse_app(_get(op, "/apps"))
    if not found:
        _debug(resp)
        title = re.search(r"<title>(.*?)</title>", resp, re.S)
        raise RuntimeError("my.telegram.org ilova ma'lumotini o'qib bo'lmadi "
                           f"(sahifa: {title.group(1).strip() if title else resp[:40]!r})")
    return found


# ---------------- Telegram kirish ----------------
def _client():
    sec = load_secrets()
    return tg.new_client(str(SESSION_PATH), int(sec["api_id"]), sec["api_hash"])


async def tg_send_code(phone: str) -> str | None:
    client = _client()
    await client.connect()
    try:
        if await client.is_user_authorized():
            return None
        sent = await client.send_code_request(phone)
        return sent.phone_code_hash
    finally:
        await client.disconnect()


async def tg_sign_in(st: dict, code: str = "", password: str = "") -> str:
    """Qaytaradi: 'ok:<ism>', 'need_password', 'bad_code', 'bad_password'."""
    from telethon import errors as tgerr

    client = _client()
    await client.connect()
    try:
        try:
            if password:
                await client.sign_in(password=password)
            else:
                await client.sign_in(phone=st["phone"], code=code, phone_code_hash=st["tg_hash"])
        except tgerr.SessionPasswordNeededError:
            return "need_password"
        except (tgerr.PhoneCodeInvalidError, tgerr.PhoneCodeExpiredError):
            return "bad_code"
        except tgerr.PasswordHashInvalidError:
            return "bad_password"
        me = await client.get_me()
        name = tg.display_name(me) + (f" (@{me.username})" if me.username else "")
        return f"ok:{name}"
    finally:
        await client.disconnect()


# ---------------- bosqichlar ----------------
PHONE_RE = re.compile(r"\+?\d[\d \-()]{8,}\d")


def handle(text: str, is_new_issue: bool) -> int:
    text = (text or "").strip()
    st = load_state()

    if is_new_issue or st.get("stage") in (None, "done"):
        m = PHONE_RE.search(text)
        if not m:
            say("❓ Telefon raqam topilmadi. Issue matniga ish Telegrami raqamini yozing, masalan +998901234567.")
            return 0
        phone = "+" + re.sub(r"\D", "", m.group(0))
        try:
            rh = my_send_code(phone)
        except Exception as exc:  # noqa: BLE001
            say(f"❌ {exc}\nBir necha daqiqadan keyin yangi issue ochib qayta urinib ko'ring.")
            return 1
        save_state({"stage": "my_code", "phone": phone, "my_hash": rh})
        say("✅ 1/3. Ish Telegramingizga **Telegram** nomidan xabar keldi (my.telegram.org uchun kod, "
            "harf va raqamlardan iborat).\n\nShu kodni **shu yerga izoh qilib yozing** va «Comment» ni bosing.")
        return 0

    code = text.split()[0] if text else ""
    if st.get("stage") == "password" and text == "pubkey":
        # Parol ochiq holda git'ga tushmasligi uchun: shu yerda yaratilgan kalit bilan shifrlab yuboriladi
        key = DATA_DIR / "pw.key"
        if not key.exists():
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                            "-out", str(key)], check=True, capture_output=True)
        pub = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"], check=True,
                             capture_output=True, text=True).stdout
        print("PUBKEY-BEGIN\n" + pub + "PUBKEY-END")
        say("🔐 Parol uchun shifrlash kaliti tayyor.")
        return 0
    if st.get("stage") == "password" and text.startswith("enc:"):
        key = DATA_DIR / "pw.key"
        try:
            blob = base64.b64decode(text[4:].strip())
            text = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", str(key),
                                   "-pkeyopt", "rsa_padding_mode:oaep"], input=blob, check=True,
                                  capture_output=True).stdout.decode("utf-8")
        except Exception:  # noqa: BLE001
            say("❌ Shifrlangan parolni ochib bo'lmadi.")
            return 1
    if st["stage"] == "my_code":
        try:
            api_id, api_hash = my_get_api(st["phone"], st["my_hash"], code)
        except ValueError:
            say("❌ Bu kod qabul qilinmadi. Telegramdagi kodni aynan o'zini (katta-kichik harflari bilan) qayta yozing.")
            return 0
        except Exception as exc:  # noqa: BLE001
            say(f"❌ {exc}")
            return 1
        sec = load_secrets()
        sec.update(api_id=int(api_id), api_hash=api_hash)
        save_secrets(sec)
        tg_hash = asyncio.run(tg_send_code(st["phone"]))
        if tg_hash is None:
            save_state({"stage": "done", "phone": st["phone"]})
            say("✅ Telegram allaqachon ulangan.")
            return 0
        st.update(stage="tg_code", tg_hash=tg_hash)
        st.pop("my_hash", None)
        save_state(st)
        say("✅ 2/3. Telegram kalitlari olindi.\n\nEndi Telegram ilovangizga **kirish kodi** (5 ta raqam) keldi. "
            "Uni **shu yerga izoh qilib yozing**.\n\n⚠️ Telegram kodni boshqalarga yubormaslik haqida ogohlantiradi — "
            "bu yerga yozish xavfsiz: kod faqat sizning yopiq loyihangizda, ishlatilgach o'chiriladi.")
        return 0

    if st["stage"] in ("tg_code", "password"):
        if st["stage"] == "tg_code":
            res = asyncio.run(tg_sign_in(st, code=re.sub(r"\D", "", code)))
        else:
            res = asyncio.run(tg_sign_in(st, password=text))
        if res == "need_password":
            st["stage"] = "password"
            save_state(st)
            say("🔐 Akkauntda ikki bosqichli parol bor. Parolni **shu yerga izoh qilib yozing** — "
                "ishlatilgach izoh darhol o'chiriladi.")
            return 0
        if res == "bad_code":
            say("❌ Kod noto'g'ri yoki eskirgan. Yangi issue ochib, boshidan qayta boshlang.")
            save_state({"stage": "done"})
            return 0
        if res == "bad_password":
            say("❌ Parol noto'g'ri. Qayta yozing.")
            return 0
        save_state({"stage": "done", "phone": st["phone"]})
        say(f"✅ 3/3. Telegramga ulandi: {res[3:]}.\n\nBirinchi tekshiruv hozir TEST rejimida o'tadi — "
            "ishtirokchilarga hech narsa yuborilmaydi. Natija ish Telegramingizdagi «Saved Messages» ga keladi.")
        return 0

    say("ℹ️ Hozir hech narsa kutilmayapti.")
    return 0


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Matn hodisa faylidan o'qiladi (env orqali berilsa, Actions logida ko'rinib qolardi)
    control = Path(__file__).resolve().parent / "control.txt"
    if os.environ.get("GITHUB_EVENT_NAME") == "push" and control.exists():
        # Claude challenge-control tarmog'iga yozgan matn: telefon raqam (yangi boshlash) yoki kod
        text = control.read_text(encoding="utf-8").strip()
        return handle(text, bool(PHONE_RE.fullmatch(text)))
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    if "comment" in event:
        return handle(event["comment"].get("body") or "", False)
    return handle((event.get("issue") or {}).get("body") or "", True)


if __name__ == "__main__":
    sys.exit(main())
