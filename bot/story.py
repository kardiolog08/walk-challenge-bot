"""Kanal story'si: har kuni agency joylagan videoni @mashhurkardiolog_ai kanaliga story qilib qo'yish.

Doktor 2026-12-11 «Ha» dedi. Agency videoni 19:00 da joylaydi; story kuniga bir marta,
19:30 dan keyingi birinchi tekshiruvda chiqadi. Video hali yo'q bo'lsa (404) — keyingi tekshiruvda yana urinadi.
"""
from __future__ import annotations

import json
import logging
import random
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, time
from pathlib import Path

log = logging.getLogger("story")

CHANNEL = "mashhurkardiolog_ai"
# "me" = @JMS_cardiologist (ish akkauntining o'zi). Doktor tasdiqlagach qo'shiladi.
TARGETS = [CHANNEL, "me"]  # doktor 2026-12-11: «mening Telegramimga ham»
VIDEO_URL = "https://kardiolog08.github.io/mashhur-media/{day}/instagram_reels.mp4"
LIBRARY = Path(__file__).resolve().parents[2] / "library"
START = time(19, 30)
MAX_SECONDS = 59


def caption_for(day: date) -> str:
    try:
        data = json.loads((LIBRARY / f"{day.isoformat()}.json").read_text(encoding="utf-8"))
        return str(data.get("theme_uz") or "")[:200]
    except Exception:  # noqa: BLE001
        return ""


def _download(day: date, dest: Path) -> bool:
    url = VIDEO_URL.format(day=day.isoformat())
    try:
        with urllib.request.urlopen(url, timeout=120) as resp, open(dest, "wb") as fh:
            fh.write(resp.read())
        return dest.stat().st_size > 10_000
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    import imageio_ffmpeg  # GitHub runner'da tizim ffmpeg'i yo'q
    return imageio_ffmpeg.get_ffmpeg_exe()


def _convert(src: Path, dst: Path) -> float:
    ff = _ffmpeg()
    subprocess.run(
        [ff, "-y", "-loglevel", "error", "-i", str(src), "-t", str(MAX_SECONDS),
         "-vf", "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(dst)],
        check=True)
    info = subprocess.run([ff, "-i", str(dst)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", info)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else float(MAX_SECONDS)


async def post_story(client, store, now: datetime, force: bool = False) -> str:
    """Bugungi story'ni qo'yadi (kuniga bir marta). Natija matnini qaytaradi."""
    from telethon.tl.functions.stories import SendStoryRequest
    from telethon.tl.types import DocumentAttributeVideo, InputMediaUploadedDocument, InputPrivacyValueAllowAll

    day = now.date()
    if not force and now.time() < START:
        return "story: hali vaqti emas (19:30 dan keyin)"
    def done(t: str) -> bool:  # eski kalit story:<sana> = kanalga qo'yilgan (2026-12-11)
        return bool(store.meta_get(f"story:{day.isoformat()}:{t}")
                    or (t == CHANNEL and store.meta_get(f"story:{day.isoformat()}")))
    todo = [t for t in TARGETS if not done(t)]
    if not todo:
        return "story: bugun allaqachon qo'yilgan"
    results = []
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.mp4", Path(tmp) / "story.mp4"
        if not _download(day, src):
            return "story: bugungi video hali joylanmagan (404) — keyingi tekshiruvda"
        duration = _convert(src, dst)
        for target in todo:
            label = "shaxsiy akkaunt" if target == "me" else f"@{target}"
            fail_key = f"story_fail:{day.isoformat()}:{target}"
            try:
                peer = await client.get_input_entity(target)
                uploaded = await client.upload_file(str(dst))
                media = InputMediaUploadedDocument(
                    file=uploaded, mime_type="video/mp4",
                    attributes=[DocumentAttributeVideo(duration=duration, w=720, h=1280, supports_streaming=True)])
                await client(SendStoryRequest(
                    peer=peer, media=media, privacy_rules=[InputPrivacyValueAllowAll()],
                    caption=caption_for(day) or None, period=86400, random_id=random.getrandbits(63)))
            except Exception as exc:  # noqa: BLE001
                log.exception("Story qo'yilmadi (%s)", label)
                if not store.meta_get(fail_key):
                    store.meta_set(fail_key, "1")
                    try:
                        await client.send_message("me", f"⚠️ Story ({label}, {day:%d.%m}) qo'yilmadi: {exc}")
                    except Exception:  # noqa: BLE001
                        pass
                results.append(f"{label}: xato — {exc}")
                continue
            store.meta_set(f"story:{day.isoformat()}:{target}", now.isoformat(timespec="seconds"))
            log.info("Story qo'yildi → %s (%s)", label, day.isoformat())
            results.append(f"{label}: ✅ qo'yildi")
    return "story: " + "; ".join(results)
