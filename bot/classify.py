"""Ishtirokchi yuborgan xabarni vazifaga ajratish: video, qadam (shagomer) yoki kitob."""
from __future__ import annotations

import re
from dataclasses import dataclass

from telethon import types

# O'zbek lotin yozuvidagi turli apostroflarni bitta ko'rinishga keltiramiz: o‘ oʻ o` o’ -> o'
_APOS = str.maketrans({"‘": "'", "’": "'", "`": "'", "ʻ": "'", "ʼ": "'"})

KEYWORDS = {
    "qadam": re.compile(
        r"qadam|kadam|қадам|кадам|шаг|shag|\bsteps?\b|шагомер|\d+[.,]?\d*\s*(km|км)\b|"
        r"yurdim|юрдим|piyoda|пиёда",
        re.IGNORECASE,
    ),
    # Kitob — "Савдогарлар устози" audiokitobi (YouTube): "tingladim", "3-qism" kabi so'zlar ham kiradi
    "kitob": re.compile(
        r"kitob|китоб|книг|\bbook|\bbet\b|\bбет\b|\d+\s*-?\s*(bet|бет)|sahifa|саҳифа|сахифа|страниц|\bстр\b|"
        r"o'?qid|o'?qiyap|o'?qib|[уў][қк]ид|[уў][қк]ияп|[уў][қк]иб|прочит|xulosa|хулоса|muallif|муаллиф|"
        r"tingla|тингла|eshitdim|эшитдим|\bqism|\bқисм|\bкисм|savdogar|савдогар",
        re.IGNORECASE,
    ),
}

TALL_RATIO = 1.85  # bo'yi enidan 1.85 baravar uzun rasm odatda telefon skrinshoti bo'ladi


@dataclass
class Item:
    kind: str                # video | photo | voice | audio | text | doc | other
    task: str | None         # video | qadam | kitob | None
    method: str              # media | caption | pending | voice | text | text-long | ignored
    steps: int | None = None
    tall: bool = False
    note: str = ""
    image_mime: str | None = None
    image_size: int = 0

    @property
    def ignored(self) -> bool:
        return self.method == "ignored"


def normalize(text: str | None) -> str:
    return (text or "").translate(_APOS).lower()


def keyword_task(text: str | None) -> str | None:
    """Izohdagi so'zlarga qarab vazifani topadi. Ikkala vazifa so'zi ham bo'lsa — aniqlanmagan."""
    norm = normalize(text)
    hits = [task for task, rx in KEYWORDS.items() if rx.search(norm)]
    return hits[0] if len(hits) == 1 else None


def _photo_dims(msg) -> tuple[int, int] | None:
    media = msg.media
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        best = None
        for size in media.photo.sizes:
            w, h = getattr(size, "w", None), getattr(size, "h", None)
            if w and h and (best is None or w * h > best[0] * best[1]):
                best = (w, h)
        return best
    doc = msg.document
    if doc is not None:
        for attr in doc.attributes:
            if isinstance(attr, types.DocumentAttributeImageSize):
                return attr.w, attr.h
    return None


def _image(msg) -> tuple[str, int] | None:
    """Rasm bo'lsa (mime, hajm) qaytaradi."""
    media = msg.media
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        size = 0
        for s in media.photo.sizes:
            if isinstance(s, types.PhotoSize):
                size = max(size, s.size)
            elif isinstance(s, types.PhotoSizeProgressive) and s.sizes:
                size = max(size, max(s.sizes))
        return "image/jpeg", size
    doc = msg.document
    if doc is not None and (doc.mime_type or "").startswith("image/") and msg.sticker is None:
        return doc.mime_type, doc.size or 0
    return None


def classify_message(msg, voice_counts_as_book: bool = True, book_text_min_chars: int = 0) -> Item:
    """Telethon Message obyektini vazifaga ajratadi (AI tekshiruvisiz, tezkor qoidalar)."""
    text = msg.message or ""

    if msg.sticker is not None or msg.gif is not None:
        return Item("other", None, "ignored")
    if msg.video_note is not None:
        return Item("video", "video", "media", note="dumaloq video")
    if msg.video is not None:
        return Item("video", "video", "media")
    doc = msg.document
    if doc is not None and (doc.mime_type or "").startswith("video/"):
        return Item("video", "video", "media", note="video fayl")

    image = _image(msg)
    if image is not None:
        mime, size = image
        dims = _photo_dims(msg)
        tall = bool(dims and dims[0] > 0 and dims[1] / dims[0] >= TALL_RATIO)
        task = keyword_task(text)
        return Item("photo", task, "caption" if task else "pending", tall=tall,
                    image_mime=mime, image_size=size)

    if msg.voice is not None:
        if voice_counts_as_book:
            return Item("voice", "kitob", "voice", note="ovozli xabar")
        return Item("voice", None, "voice")
    if msg.audio is not None:
        return Item("audio", None, "media")
    if doc is not None:
        task = keyword_task(text) or keyword_task(getattr(msg.file, "name", "") if msg.file else "")
        return Item("doc", task if task == "kitob" else None, "caption" if task == "kitob" else "media")

    if text.strip():
        norm = normalize(text)
        has_book = bool(KEYWORDS["kitob"].search(norm))
        has_steps = bool(KEYWORDS["qadam"].search(norm))
        if has_book and not has_steps:
            return Item("text", "kitob", "text")
        if book_text_min_chars and len(text.strip()) >= book_text_min_chars and "?" not in text:
            return Item("text", "kitob", "text-long", note="uzun matn (xulosa)")
        # "12000 qadam yurdim" kabi matn skrinshotsiz isbot hisoblanmaydi
        return Item("text", None, "text")

    return Item("other", None, "ignored")
