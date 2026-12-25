"""Telegram bilan ishlash (Telethon): ulanish, papka a'zolari, kunlik xabarlar, xabar yuborish."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime

from telethon import TelegramClient, errors, functions, types
from telethon.sessions import SQLiteSession, StringSession

from .config import BOT_SESSION_PATH, SESSION_PATH, load_secrets

log = logging.getLogger("tg")

MAX_TEXT = 3900  # Telegram chegarasi 4096 belgi


class NotLoggedIn(Exception):
    pass


class FolderError(Exception):
    pass


class SendBlocked(Exception):
    """Telegram vaqtincha xabar yuborishni cheklaganda."""


def session_file():
    return SESSION_PATH.with_name(SESSION_PATH.name + ".session")


def make_client(clone: bool = False) -> TelegramClient:
    """clone=True — asosiy dastur ishlab turganda ham xavfsiz foydalanish uchun sessiyaning nusxasi."""
    sec = load_secrets()
    api_id, api_hash = sec.get("api_id"), sec.get("api_hash")
    if not api_id or not api_hash or not session_file().exists():
        raise NotLoggedIn("Telegramga hali kirilmagan. Avval login.bat ni ishga tushiring.")
    if clone:
        src = SQLiteSession(str(SESSION_PATH))
        try:
            string = StringSession.save(src)
        finally:
            src.close()
        if not string:
            raise NotLoggedIn("Sessiya bo'sh. login.bat ni qayta ishga tushiring.")
        session = StringSession(string)
    else:
        session = str(SESSION_PATH)
    # Nusxa (clone) faqat o'qish/yuborish uchun — yangilanishlarni asosiy dastur qabul qiladi
    return new_client(session, int(api_id), api_hash, receive_updates=not clone)


def new_client(session, api_id: int, api_hash: str, receive_updates: bool = True) -> TelegramClient:
    return TelegramClient(
        session,
        api_id,
        api_hash,
        receive_updates=receive_updates,
        device_model="Challenge Nazorat",
        system_version="Windows",
        app_version="1.0",
        lang_code="uz",
        system_lang_code="uz",
        flood_sleep_threshold=120,
        connection_retries=10,
        retry_delay=5,
        auto_reconnect=True,
    )


def bot_session_file():
    return BOT_SESSION_PATH.with_name(BOT_SESSION_PATH.name + ".session")


def bot_id_from_token(token: str) -> int:
    """Token «123456789:AA...» ko'rinishida; ikki nuqtagacha bo'lgan qism — bot ID (maxfiy emas)."""
    head = token.strip().split(":", 1)[0]
    if not head.isdigit() or ":" not in token:
        raise ValueError("bot tokeni noto'g'ri ko'rinishda")
    return int(head)


async def connect_bot(token: str) -> TelegramClient:
    """Kardiolog uchun boshqaruv botiga ulanadi. Sessiya eski (boshqa) botniki bo'lsa, yangidan kiradi."""
    sec = load_secrets()
    api_id, api_hash = sec.get("api_id"), sec.get("api_hash")
    if not api_id or not api_hash:
        raise NotLoggedIn("Avval login.bat orqali Telegramga kiring.")
    bot_id = bot_id_from_token(token)
    for _ in range(2):
        client = new_client(str(BOT_SESSION_PATH), int(api_id), api_hash)
        await client.start(bot_token=token)
        me = await client.get_me()
        if me.id == bot_id:
            return client
        await client.disconnect()  # sessiya faylini ham yopadi
        bot_session_file().unlink(missing_ok=True)
    raise RuntimeError("bot sessiyasini yangilab bo'lmadi")


async def connect(clone: bool = True) -> TelegramClient:
    client = make_client(clone=clone)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise NotLoggedIn("Telegram sessiyasi bekor qilingan. login.bat ni qayta ishga tushiring.")
    return client


# ---------------- papkalar ----------------
def folder_title(folder) -> str:
    title = getattr(folder, "title", "")
    return title if isinstance(title, str) else getattr(title, "text", str(title))


def norm_name(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


async def list_folders(client: TelegramClient) -> list:
    res = await client(functions.messages.GetDialogFiltersRequest())
    filters = getattr(res, "filters", res)
    return [f for f in filters if isinstance(f, (types.DialogFilter, types.DialogFilterChatlist))]


async def find_folder(client: TelegramClient, name: str):
    folders = await list_folders(client)
    want = norm_name(name)
    exact = [f for f in folders if norm_name(folder_title(f)) == want]
    if len(exact) == 1:
        return exact[0]
    partial = [f for f in folders if want and want in norm_name(folder_title(f))]
    if len(partial) == 1:
        return partial[0]
    names = ", ".join(f"«{folder_title(f)}»" for f in folders) or "(papkalar yo'q)"
    raise FolderError(
        f"Telegramda «{name}» nomli papka topilmadi (yoki bir nechta mos keldi). Mavjud papkalar: {names}. "
        "config.toml dagi [telegram] folder qiymatini to'g'rilang."
    )


async def folder_users(client: TelegramClient, folder, exclude: list[str]) -> list[types.User]:
    """Papkadagi shaxsiy chatlar egalari (botlar, o'chirilgan akkauntlar va o'zingizdan tashqari)."""
    seen: set[int] = set()
    input_users = []
    for peer in list(folder.pinned_peers) + list(folder.include_peers):
        if isinstance(peer, types.InputPeerUser) and peer.user_id not in seen:
            seen.add(peer.user_id)
            input_users.append(types.InputUser(peer.user_id, peer.access_hash))

    users: list[types.User] = []
    for i in range(0, len(input_users), 100):
        chunk = await client(functions.users.GetUsersRequest(id=input_users[i:i + 100]))
        users.extend(u for u in chunk if isinstance(u, types.User))

    # "Kontaktlar" / "Kontakt emaslar" kabi bayroqlar bilan tuzilgan papka
    if any(getattr(folder, flag, False) for flag in ("contacts", "non_contacts", "bots")):
        excluded = {p.user_id for p in getattr(folder, "exclude_peers", []) if isinstance(p, types.InputPeerUser)}
        async for dialog in client.iter_dialogs():
            ent = dialog.entity
            if not isinstance(ent, types.User) or ent.id in seen or ent.id in excluded:
                continue
            if ent.bot:
                ok = bool(folder.bots)
            elif ent.contact:
                ok = bool(folder.contacts)
            else:
                ok = bool(folder.non_contacts)
            if ok:
                seen.add(ent.id)
                users.append(ent)

    # exclude ro'yxati: @username, raqamli ID yoki telefon raqami (+998...)
    skip = {x.strip().lower().lstrip("@").lstrip("+") for x in exclude if x and x.strip().lower() != "me"}
    out = []
    for u in users:
        if u.is_self or u.bot or u.deleted:
            continue
        keys = {str(u.id), (u.username or "").lower(), (u.phone or "").lstrip("+")} - {""}
        if keys & skip:
            continue
        out.append(u)
    return out


def raw_name(user) -> str:
    """Kontaktda siz saqlagan nom — ichida shaxsiy izohlaringiz bo'lishi mumkin."""
    return " ".join(x for x in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if x).strip()


_NOTE_BRACKETS = re.compile(r"[(\[{][^)\]}]*[)\]}]?")
_USERNAME = re.compile(r"@\w+")
_CHALLENGE_WORD = re.compile(r"^(чел|chel|chal)", re.IGNORECASE)
_NOTE_WORDS = {
    "доллар", "долл", "usd", "минг", "сум", "сўм", "so'm", "som", "сом", "тулов", "тўлов", "to'lov", "tolov",
    "тулаган", "тўлаган", "туламайди", "тўламайди", "to'lamaydi", "хафтада", "haftada",
}
_TRIM = ".,;:!?-–—_/\\|\"«»*"


def clean_name(text: str) -> str:
    """Kontakt nomidan izohlarni olib tashlaydi: «Пулатов Баходир Челлендж (туламайди)» -> «Пулатов Баходир».

    Ishtirokchiga boradigan xabarlarda va hisobotlarda faqat shu toza nom ishlatiladi.
    """
    text = _USERNAME.sub(" ", _NOTE_BRACKETS.sub(" ", text or ""))
    words = []
    for word in text.split():
        bare = word.strip(_TRIM).translate(str.maketrans({"’": "'", "‘": "'", "ʻ": "'", "`": "'"})).lower()
        if not bare or "$" in word or any(ch.isdigit() for ch in bare):
            continue
        if _CHALLENGE_WORD.match(bare) or bare in _NOTE_WORDS:
            continue
        words.append(word.strip(_TRIM))
    return " ".join(words)


def display_name(user) -> str:
    name = clean_name(raw_name(user))
    if name:
        return name
    if getattr(user, "username", None):
        return f"@{user.username}"
    return f"Ishtirokchi {user.id}"


# ---------------- xabarlar ----------------
async def day_messages(client: TelegramClient, peer, start_utc: datetime, end_utc: datetime) -> list:
    """[start, end) oralig'idagi xabarlar, eskisidan yangisiga."""
    out = []
    async for msg in client.iter_messages(peer, offset_date=end_utc):
        if msg.date < start_utc:
            break
        out.append(msg)
    out.reverse()
    return out


def split_text(text: str, limit: int = MAX_TEXT) -> list[str]:
    parts, cur = [], ""
    for line in text.split("\n"):
        while len(line) > limit:  # juda uzun qatorni bo'lib yuboramiz
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = f"{cur}\n{line}" if cur else line
        if len(candidate) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = candidate
    if cur.strip():
        parts.append(cur)
    return parts


def media_key(msg) -> tuple[str, int] | None:
    """Rasm/fayl identifikatori — u Telegramda hamma akkauntlar uchun bir xil."""
    media = getattr(msg, "media", None)
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        return "photo", media.photo.id
    if isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document):
        return "doc", media.document.id
    return None


async def send(client: TelegramClient, peer, text: str, file=None, **kw):
    """Xabar yuboradi. Yetkazib bo'lmasa None qaytaradi, Telegram cheklasa SendBlocked.

    Matn qanday yozilgan bo'lsa shunday ketadi (markdown belgilari o'zgartirilmaydi).
    """
    kw.setdefault("link_preview", False)
    kw.setdefault("parse_mode", None)
    return await _guarded(peer, lambda: client.send_message(peer, text, file=file, **kw))


async def send_file(client: TelegramClient, peer, file, caption="", **kw):
    """Rasm, video, ovozli xabar, fayl yoki albom (ro'yxat) yuboradi — xatolar send() dagidek."""
    kw.setdefault("parse_mode", None)
    return await _guarded(peer, lambda: client.send_file(peer, file, caption=caption, **kw))


async def _guarded(peer, make_call):
    for attempt in range(2):
        try:
            return await make_call()
        except errors.FloodWaitError as exc:
            if attempt:
                raise SendBlocked(f"Telegram {exc.seconds} soniya kutishni so'radi") from exc
            log.warning("Telegram %s soniya kutishni so'radi", exc.seconds)
            await asyncio.sleep(exc.seconds + 3)
        except errors.PeerFloodError as exc:
            raise SendBlocked("Telegram vaqtincha yangi xabar yuborishni chekladi (PeerFlood)") from exc
        except (errors.UserIsBlockedError, errors.YouBlockedUserError, errors.InputUserDeactivatedError,
                errors.UserDeactivatedBanError, errors.UserPrivacyRestrictedError,
                errors.ChatWriteForbiddenError) as exc:
            log.warning("Xabar yetkazilmadi (%s): %s", getattr(peer, "id", peer), exc.__class__.__name__)
            return None
    return None
