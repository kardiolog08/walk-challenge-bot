"""Ixtiyoriy: rasmni Claude yordamida tekshirish (qadam skrinshoti yoki kitob isboti).

Kirish ma'lumoti (ANTHROPIC_API_KEY yoki `ant auth login`) bo'lmasa, o'zi o'chadi va
dastur oddiy qoidalar (izoh so'zlari + rasm shakli) bilan ishlashda davom etadi.
"""
from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass

log = logging.getLogger("ai")

try:
    import anthropic
except Exception:  # noqa: BLE001
    anthropic = None

# Bu modellarda rad etilgan so'rovni server boshqa modelda qayta bajaradi
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5"}
SUPPORTED_MIME = {"image/jpeg", "image/png", "image/gif", "image/webp"}
MAX_BYTES = 4_500_000

SYSTEM = (
    "You review proof images that participants of a daily health challenge, run by a cardiologist, "
    "send to the organizer on Telegram. Every day each participant must send a video, a screenshot of "
    "a step counter (pedometer, phone health app, fitness app or smartwatch showing today's steps), and "
    "proof of reading the assigned book (a photo of a book page or cover, a screenshot of an e-book page, "
    "or handwritten notes about the book). You classify one image at a time."
)

PROMPT = (
    "Classify this image.\n"
    "- category: \"qadam\" if it shows a step count (pedometer, health or fitness app, smartwatch); "
    "\"kitob\" if it is proof of reading (book page, book cover, e-book page, notes about a book); "
    "\"boshqa\" for anything else.\n"
    "- steps: the day's step count shown, as an integer; 0 if it is not a step counter or the number "
    "is unreadable.\n"
    "- note: at most 8 words in Uzbek (Latin script) saying what is shown, for example "
    "\"Samsung Health, 12 340 qadam\" or \"kitob sahifasi\".\n"
    "Caption the participant sent with the image: {caption}"
)

SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["qadam", "kitob", "boshqa"]},
        "steps": {"type": "integer"},
        "note": {"type": "string"},
    },
    "required": ["category", "steps", "note"],
    "additionalProperties": False,
}


@dataclass
class AIResult:
    category: str          # qadam | kitob | boshqa
    steps: int | None
    note: str


def _has_credentials() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    candidates = [os.path.expanduser("~/.config/anthropic")]
    if os.environ.get("APPDATA"):
        candidates.append(os.path.join(os.environ["APPDATA"], "Anthropic"))
    if os.environ.get("ANTHROPIC_CONFIG_DIR"):
        candidates.append(os.environ["ANTHROPIC_CONFIG_DIR"])
    return any(os.path.isdir(os.path.join(c, "credentials")) for c in candidates)


class PhotoChecker:
    def __init__(self, enabled: bool, model: str):
        self.model = model
        self.client = None
        self.enabled = False
        self.reason = ""
        self._failures = 0
        if not enabled:
            self.reason = "config.toml da o'chirilgan"
            return
        if anthropic is None:
            self.reason = "anthropic kutubxonasi o'rnatilmagan"
            return
        if not _has_credentials():
            self.reason = "Claude API kirish ma'lumoti yo'q"
            return
        try:
            self.client = anthropic.AsyncAnthropic(max_retries=2, timeout=60.0)
            self.enabled = True
        except Exception as exc:  # noqa: BLE001
            self.reason = f"Claude API ulanmadi: {exc}"

    def status_text(self) -> str:
        return f"yoqilgan ({self.model})" if self.enabled else f"o'chiq — {self.reason}"

    def _disable(self, reason: str) -> None:
        if self.enabled:
            log.warning("AI tekshiruv o'chirildi: %s", reason)
        self.enabled = False
        self.reason = reason

    async def check(self, data: bytes, mime: str, caption: str) -> AIResult | None:
        if not self.enabled or not data or mime not in SUPPORTED_MIME or len(data) > MAX_BYTES:
            return None
        content = [
            {"type": "image", "source": {"type": "base64", "media_type": mime,
                                         "data": base64.standard_b64encode(data).decode("ascii")}},
            {"type": "text", "text": PROMPT.format(caption=(caption or "").strip()[:300] or "(none)")},
        ]
        kwargs = dict(
            model=self.model,
            max_tokens=2048,
            system=SYSTEM,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        )
        cred_errors = tuple(e for e in (getattr(anthropic, "CredentialsError", None),) if e)
        try:
            if self.model in FALLBACK_MODELS:
                resp = await self.client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
                )
            else:
                resp = await self.client.messages.create(**kwargs)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, *cred_errors) as exc:
            self._disable(f"kirish rad etildi ({exc.__class__.__name__})")
            return None
        except anthropic.NotFoundError:
            self._disable(f"model topilmadi: {self.model}")
            return None
        except anthropic.BadRequestError as exc:
            log.warning("AI so'rovi qabul qilinmadi: %s", exc.message)
            return self._count_failure()
        except anthropic.RateLimitError:
            log.warning("AI: so'rovlar chegarasi, keyinroq qayta uriniladi")
            return None
        except anthropic.APIStatusError as exc:
            log.warning("AI server xatosi %s", exc.status_code)
            return self._count_failure()
        except anthropic.APIConnectionError:
            log.warning("AI: internet bilan aloqa yo'q")
            return None
        except Exception as exc:  # noqa: BLE001 — masalan, kirish ma'lumoti topilmasa
            log.warning("AI tekshiruvda kutilmagan xato: %s", exc)
            return self._count_failure()

        self._failures = 0
        if resp.stop_reason == "refusal":
            return None
        text = next((b.text for b in resp.content if b.type == "text"), None)
        if not text:
            return None
        try:
            data_out = json.loads(text)
        except json.JSONDecodeError:
            return None
        category = data_out.get("category")
        if category not in ("qadam", "kitob", "boshqa"):
            return None
        steps = data_out.get("steps")
        steps = steps if isinstance(steps, int) and steps > 0 and category == "qadam" else None
        return AIResult(category, steps, str(data_out.get("note", ""))[:80])

    def _count_failure(self) -> None:
        self._failures += 1
        if self._failures >= 5:
            self._disable("ketma-ket 5 marta xato")
        return None
