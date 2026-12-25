"""Doimiy nazorat: yangi xabarlarni kuzatish, javob berish, eslatma va hisobot jadvali."""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from telethon import events, types

from . import humanize, names, pause, tg
from .ai import MAX_BYTES, PhotoChecker
from .classify import Item, classify_message
from .config import DB_PATH, REPORT_DIR, TASK_LABEL, TASK_SHORT, Config, load_secrets
from .status import (DayStatus, ack_text, compute_status, greeting_name, morning_text, reminder_text, report_text,
                     write_excel)
from .store import Store

log = logging.getLogger("monitor")

REFRESH_EVERY = 600      # papka a'zolarini har 10 daqiqada yangilash
TICK_EVERY = 30          # jadvalni har 30 soniyada tekshirish
REPORT_RETRIES = 3
SYNC_PAUSE = 0.3         # ishtirokchilar orasidagi pauza (Telegram cheklovidan saqlanish)
MORNING_WINDOW = timedelta(hours=6)  # kompyuter kech yoqilsa ham ertalabki hisobot shu oraliqda boradi
PANEL_USERS_KEY = "bot_users"        # boshqaruv botining o'zida ruxsat berilganlar (panel.py): {id: {name, role}}


@dataclass
class Outgoing:
    """Hamma ishtirokchiga yuboriladigan xabar — tashkilotchi akkaunti ko'radigan ko'rinishda."""
    text: str = ""
    entities: list = field(default_factory=list)          # qalin/kursiv/havola belgilari
    media: list = field(default_factory=list)             # rasm/video/fayl (albom bo'lsa bir nechta)
    captions: list = field(default_factory=list)          # har bir media izohi
    caption_entities: list = field(default_factory=list)  # har bir izohning belgilari


@dataclass
class BroadcastResult:
    test: bool
    total: int
    ok: int = 0
    failed: list = field(default_factory=list)  # yetkazilmadi (bloklagan, akkaunt o'chgan va h.k.)
    left: list = field(default_factory=list)    # Telegram cheklagani uchun yuborilmay qolganlar


@dataclass
class RemindResult:
    pending: int  # shu eslatma hali borishi kerak bo'lganlar
    sent: int     # yuborilganlar (TEST: yuborilardi)


class Monitor:
    def __init__(self, cfg: Config, client, store: Store, ai: PhotoChecker):
        self.cfg = cfg
        self.client = client
        self.store = store
        self.ai = ai
        self.panel = None  # kardiolog uchun boshqaruv boti (ulangan bo'lsa)
        self.users: dict[int, types.User] = {}
        self.unsure: set[int] = set()  # murojaati (aka/opa) avtomatik aniq topilmaganlar
        self.ack_tasks: dict[int, asyncio.Task] = {}
        self.send_lock = asyncio.Lock()
        self.blocked_until = 0.0
        self.last_refresh = 0.0
        self.last_alert: dict[str, float] = {}
        self.last_fail: dict[str, float] = {}
        self.initialized = False

    # ---------------- ishtirokchilar ----------------
    async def refresh_participants(self) -> list[types.User]:
        folder = await tg.find_folder(self.client, self.cfg.folder)
        # kardiolog va bot adminlari o'z xabarini olmasin
        exclude = list(self.cfg.exclude) + list(self.cfg.bot_admins) + list(self.cfg.bot_approvers)
        exclude += self.panel_user_ids()
        if self.cfg.report_to.lower() != "me":
            exclude.append(self.cfg.report_to)
        users = await tg.folder_users(self.client, folder, exclude)
        new = []
        for u in users:
            # Kontakt nomidagi shaxsiy izohlar ("(100$ тулов)" va h.k.) bazaga ham, xabarlarga ham tushmaydi.
            # first_name ustunida murojaat saqlanadi: «Баходир ака», «Dilnoza opa».
            addr, _ = self.address_for(u.id, tg.clean_name(tg.raw_name(u)))
            if self.store.upsert_participant(u.id, tg.display_name(u), addr, u.username, u.phone):
                new.append(u)
        if users:
            self.store.deactivate_except([u.id for u in users])
        else:
            log.warning("«%s» papkasida shaxsiy chat topilmadi", tg.folder_title(folder))
        self.users = {u.id: u for u in users}
        self.last_refresh = _time.monotonic()
        if new and self.initialized:
            log.info("Yangi ishtirokchi(lar): %s", ", ".join(tg.display_name(u) for u in new))
        return users

    def panel_user_ids(self) -> list[str]:
        """Botda ruxsat berilgan admin va doktorlarning ID lari (ular ishtirokchi hisoblanmaydi)."""
        try:
            data = json.loads(self.store.meta_get(PANEL_USERS_KEY) or "{}")
        except ValueError:
            return []
        return [str(k) for k in data if str(k).isdigit()] if isinstance(data, dict) else []

    def address_for(self, user_id: int, clean_name: str) -> tuple[str, bool]:
        """Murojaat: doktor botda /ism bilan yozgani, bo'lmasa kontakt nomidan avtomatik («Баходир ака»)."""
        override = self.store.meta_get(f"address:{user_id}")
        text, sure = (override, True) if override else names.address(clean_name)
        if sure:
            self.unsure.discard(user_id)
        else:
            self.unsure.add(user_id)
        return text, sure

    # ---------------- xabarlarni qayd qilish ----------------
    async def ingest(self, user, msg) -> Item | None:
        """Xabarni tekshirib bazaga yozadi. Yangi qayd bo'lsa Item qaytaradi."""
        if not isinstance(msg, types.Message) or msg.out:
            return None
        existing = self.store.get_submission(user.id, msg.id)
        if existing is not None and not (existing["method"] == "pending" and self.ai.enabled):
            return None
        item = classify_message(msg, self.cfg.voice_counts_as_book, self.cfg.book_text_min_chars)
        if item.ignored:
            return None
        if item.kind == "photo" and self.ai.enabled:
            await self._ai_check(msg, item)
        if existing is not None and item.method == "pending":
            return None  # AI hali ham aniqlay olmadi — o'zgarish yo'q
        self.store.save_submission(
            user.id, msg.id, self.cfg.local_date(msg.date).isoformat(), msg.date.isoformat(),
            item.kind, item.task, item.method, item.steps, item.tall, item.note,
        )
        if item.task:
            log.info("%s: %s qabul qilindi (%s)%s", tg.display_name(user), TASK_LABEL[item.task], item.method,
                     f", {item.steps} qadam" if item.steps else "")
        return item

    async def _ai_check(self, msg, item: Item) -> None:
        if item.image_size and item.image_size > MAX_BYTES:
            return
        try:
            data = await self.client.download_media(msg, file=bytes)
        except Exception as exc:  # noqa: BLE001
            log.warning("Rasmni yuklab bo'lmadi: %s", exc)
            return
        res = await self.ai.check(data, item.image_mime or "image/jpeg", msg.message or "")
        if res is None:
            return
        if res.category in ("qadam", "kitob"):
            item.task, item.method = res.category, "ai"
        elif item.method != "caption":
            item.task, item.method = None, "ai"
        item.steps = res.steps
        item.note = res.note

    async def sync_day(self, day: date) -> int:
        """Har bir ishtirokchining shu kungi xabarlarini Telegramdan qayta o'qiydi (o'tkazib yuborilmasligi uchun)."""
        start, end = self.cfg.day_bounds_utc(day)
        added = 0
        for user in list(self.users.values()):
            try:
                msgs = await tg.day_messages(self.client, user, start, end)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s: xabarlarni o'qib bo'lmadi: %s", tg.display_name(user), exc)
                continue
            for msg in msgs:
                if await self.ingest(user, msg):
                    added += 1
            await asyncio.sleep(SYNC_PAUSE)
        return added

    def statuses(self, day: date) -> list[DayStatus]:
        dkey = day.isoformat()
        return [compute_status(self.cfg, day, p, self.store.submissions(dkey, p["user_id"]))
                for p in self.store.participants(active_only=True) if not pause.is_paused(p, day)]

    # ---------------- yuborish ----------------
    async def deliver(self, user, name: str, text: str, force: bool = False) -> bool:
        """Ishtirokchiga xabar. TEST rejimida — faqat sizning Saved Messages ga."""
        if not force and pause.is_paused(self.store.participant(getattr(user, "id", 0)), self.cfg.today()):
            log.info("%s pauzada — xabar yuborilmadi", name)
            return False
        target, body = (user, text) if self.cfg.live else ("me", f"🧪 TEST → {name}\n\n{text}")
        async with self.send_lock:
            if _time.monotonic() < self.blocked_until:
                return False
            try:
                sent = await tg.send(self.client, target, body)
            except tg.SendBlocked as exc:
                self.blocked_until = _time.monotonic() + 3600
                log.error("Xabar yuborish 1 soatga to'xtatildi: %s", exc)
                await self.alert("blocked", f"⛔️ Challenge nazoratchisi: {exc}. Xabar yuborish 1 soatga to'xtatildi.")
                return False
            await asyncio.sleep(random.uniform(*self.cfg.send_delay))
            if sent is not None and self.cfg.live:
                log.info("Yuborildi → %s", name)
            return sent is not None

    async def alert(self, key: str, text: str) -> None:
        """Sizga (Saved Messages) muhim ogohlantirish, soatiga ko'pi bilan bir marta."""
        now = _time.monotonic()
        if now - self.last_alert.get(key, -1e9) < 3600:
            return
        self.last_alert[key] = now
        try:
            await self.client.send_message("me", text)
        except Exception:  # noqa: BLE001
            log.exception("Ogohlantirishni yuborib bo'lmadi")

    async def report_target(self):
        to = self.cfg.report_to
        if not self.cfg.live or to.lower() == "me":
            return "me"
        try:
            return await self.client.get_input_entity(int(to) if to.lstrip("-").isdigit() else to)
        except Exception as exc:  # noqa: BLE001
            log.error("Hisobot oluvchisi topilmadi (%s): %s", to, exc)
            await self.alert("report_to", f"⚠️ Hisobotni {to} ga yuborib bo'lmadi ({exc}). Hisobot sizga yuborildi.")
            return "me"

    def remind_kind(self, level: int) -> str:
        return f"{self.cfg.mode}:remind{level}"

    def pending_reminders(self, day: date, level: int) -> list[DayStatus]:
        """Shu eslatma hali borishi kerak bo'lganlar: vazifasi to'liq emas va bu eslatmani olmagan."""
        kind, dkey = self.remind_kind(level), day.isoformat()
        return [st for st in self.statuses(day)
                if not st.complete and st.user_id in self.users
                and not self.store.action_done(dkey, kind, st.user_id)]

    async def send_reminders(self, day: date, level: int, digest: bool = True) -> RemindResult:
        kind, dkey = self.remind_kind(level), day.isoformat()
        total = len(self.cfg.reminders)
        pending = self.pending_reminders(day, level)
        if not self.cfg.live:
            # TEST: ishtirokchilarga hech narsa ketmaydi. Bot ulanmagan bo'lsa — Saved Messages ga
            # 30 ta alohida xabar o'rniga bitta umumiy ro'yxat + namuna matn
            if pending and digest:
                await self._test_digest(level, pending)
            for st in pending:
                self.store.set_action(dkey, kind, st.user_id, ",".join(st.missing))
            log.info("%s-eslatma (TEST): %d kishiga ketardi", level, len(pending))
            return RemindResult(len(pending), len(pending))
        sent = 0
        for st in pending:
            text = reminder_text(self.cfg, st, level, total)
            text, _ = await humanize.rewrite(self.client, self.users[st.user_id], greeting_name(st), text,
                                             "эслатма: бугунги вазифалар ҳали келмаган — аввал ҳол-аҳвол сўра, кейин эслат")
            if await self.deliver(self.users[st.user_id], st.name, text):
                self.store.set_action(dkey, kind, st.user_id, ",".join(st.missing))
                sent += 1
        log.info("%s-eslatma: %d kishiga yuborildi (LIVE)", level, sent)
        return RemindResult(len(pending), sent)

    # ---------------- doktor tasdig'i ----------------
    def reminder_level(self, now: datetime | None = None) -> int:
        """Hozir amaldagi eslatma raqami (1, 2, ...); 0 — eslatma vaqti emas yoki kun yakunlangan."""
        now = now or self.cfg.now()
        t = now.time()
        if t >= self.cfg.report_time:
            return 0
        return sum(1 for rt in self.cfg.reminders if t >= rt)

    def reminder_valid(self, day: date, level: int) -> bool:
        """Tasdiq hali kech emasmi: o'sha kun, keyingi eslatma va hisobot vaqti hali kelmagan."""
        now = self.cfg.now()
        return day == now.date() and self.reminder_level(now) == level

    def approval_needed(self) -> bool:
        """Eslatmadan oldin doktordan so'raladimi. TEST da bot ulanmagan bo'lsa — yo'q (baribir hech kimga ketmaydi)."""
        return self.cfg.approve and (self.cfg.live or self.panel is not None)

    def acks_allowed(self) -> bool:
        """Avtomatik «qabul qilindi» javobiga doktor botda ruxsat berganmi (/javoblar)."""
        return not self.cfg.approve or self.store.meta_get("acks_policy") == "on"

    async def request_reminders(self, day: date, level: int) -> str:
        """Eslatma rejasini botda doktorga ko'rsatadi. Yuborish faqat «✅ Ha» bosilgandan keyin (panel.py)."""
        when = self.cfg.reminders[level - 1].strftime("%H:%M")
        pending = self.pending_reminders(day, level)
        panel = self.panel
        if panel is not None:
            await panel.expire_reminders(day, below=level)
        if not pending:
            if panel is not None:
                await panel.notify(f"✅ {when} — hamma bugungi vazifalarni topshirgan, eslatma kerak emas.")
            return "kerak emas"
        if panel is None or not panel.approver_chats():
            log.error("%s-eslatma yuborilmadi: tasdiqlaydigan odam yo'q (boshqaruv boti ulanmagan "
                      "yoki tasdiqlovchi botda Start bosmagan)", level)
            await self.alert("approve", f"⚠️ {when} eslatmasi {len(pending)} kishiga yuborilmadi: boshqaruv boti "
                                        "ulanmagan yoki doktor botda Start bosmagan — tasdiqlab bo'lmadi.")
            return "tasdiqlovchi yo'q"
        await panel.ask_reminders(day, level, pending)
        return f"so'raldi: {len(pending)} ta"

    async def _remind_slot(self, day: date, level: int) -> str:
        await self.sync_day(day)
        if self.approval_needed():
            return await self.request_reminders(day, level)
        res = await self.send_reminders(day, level)
        return f"{res.sent} ta"

    async def _test_digest(self, level: int, pending: list[DayStatus]) -> None:
        total = len(self.cfg.reminders)
        when = self.cfg.reminders[level - 1].strftime("%H:%M") if 0 < level <= total else ""
        kind = "ogohlantirish (jarima bilan)" if level >= total else "yumshoq eslatma"
        lines = [f"🧪 TEST — {level}-eslatma {when}, {kind}.",
                 f"LIVE rejimda quyidagi {len(pending)} kishining har biriga alohida yuborilardi:", ""]
        lines += [f"{i}. {st.name} — {', '.join(TASK_SHORT[t] for t in st.missing)}"
                  for i, st in enumerate(pending, 1)]
        sample = pending[0]
        lines += ["", f"Namuna matn ({sample.name} uchun):", "———",
                  reminder_text(self.cfg, sample, level, total), "———"]
        for part in tg.split_text("\n".join(lines)):
            await tg.send(self.client, "me", part)
            await asyncio.sleep(1)

    async def report_destinations(self) -> list[tuple[object, object]]:
        """Hisobot kimlarga boradi: boshqaruv botida Start bosgan adminlarga (TEST rejimida ham — doktor
        jarayonni ko'rib borsin). LIVE da config dagi report_to ga ham (bot orqali olmagan bo'lsa).
        Hech kim bo'lmasa — sizning Saved Messages."""
        dests, covered = [], set()
        if self.panel is not None:
            for chat in self.panel.report_chats():
                dests.append((self.panel.client, chat))
                covered.add(chat)
        if self.cfg.live and self.cfg.report_to.lower() != "me":
            known = self.panel.known_id(self.cfg.report_to) if self.panel is not None else None
            if known is None or known not in covered:
                dests.append((self.client, await self.report_target()))
        return dests or [(self.client, "me")]

    async def send_to_reports(self, text: str, excel=None) -> None:
        """Matnni (va Excel faylni) hisobot oluvchilarning har biriga yuboradi."""
        delivered, error = 0, None
        for client, target in await self.report_destinations():
            try:
                for part in tg.split_text(text):
                    await tg.send(client, target, part)
                    await asyncio.sleep(1)
                if excel:
                    await tg.send(client, target, "📎 Batafsil jadval (Excel)", file=str(excel))
                delivered += 1
            except Exception as exc:  # noqa: BLE001 — bitta oluvchidagi xato boshqalarga xalaqit bermasin
                error = exc
                log.exception("Hisobotni %s ga yuborib bo'lmadi", getattr(target, "id", target))
        if not delivered and error is not None:
            raise error

    def report_parts(self, day: date, late: bool = False, note: str = "", suffix: str = ""):
        """Hisobot matni va Excel fayl (jarimalarni o'zgartirmaydi)."""
        statuses = self.statuses(day)
        totals = self.store.fine_totals("live")
        text = report_text(self.cfg, day, statuses, totals, late=late, note=note)
        excel = None
        if self.cfg.attach_excel:
            excel = write_excel(REPORT_DIR / f"hisobot_{day.isoformat()}{suffix}.xlsx",
                                self.cfg, day, statuses, totals)
        return text, excel

    async def send_report(self, day: date, late: bool = False) -> str:
        """Kun yakunidagi rasmiy hisobot: jarimalar yoziladi va hisobot oluvchilarga yuboriladi."""
        dkey = day.isoformat()
        for st in self.statuses(day):
            if st.missing:
                self.store.set_fine(dkey, st.user_id, self.cfg.fine_for(len(st.missing)),
                                    ",".join(st.missing), self.cfg.mode)
            else:
                self.store.clear_fine(dkey, st.user_id)
        text, excel = self.report_parts(day, late=late)
        body = text
        if not self.cfg.live:
            body = "🧪 TEST rejimi — ishtirokchilarga hech narsa yuborilmagan.\n\n" + text
            acks = self.store.count_actions(dkey, "test:ack")
            if acks:
                body += f"\n\n🧪 Bugun {acks} kishiga avtomatik «qabul qilindi» javobi ketgan bo'lardi."
                sample = self.store.meta_get(f"test_ack_sample:{dkey}")
                if sample and "|" in sample:
                    who, ack = sample.split("|", 1)
                    body += f"\nNamuna ({who} uchun):\n———\n{ack}\n———"
        await self.send_to_reports(body, excel)
        log.info("%s hisobot yuborildi (%s)", dkey, "LIVE" if self.cfg.live else "TEST")
        return text

    async def send_morning(self, today: date) -> None:
        """Ertalabki qisqa hisobot: kechagi kun yakuni va bugungi vazifalar."""
        yday = today - timedelta(days=1)
        await self.sync_day(yday)
        text = morning_text(self.cfg, yday, self.statuses(yday), self.cfg.required_for(today),
                            with_commands=self.panel is not None)
        if not self.cfg.live:
            text = "🧪 TEST rejimi — ishtirokchilarga hech narsa yuborilmagan.\n\n" + text
        await self.send_to_reports(text)
        log.info("Ertalabki hisobot yuborildi (%s)", "LIVE" if self.cfg.live else "TEST")

    # ---------------- hammaga xabar (boshqaruv botidan) ----------------
    async def find_bot_media(self, bot_peer, keys: list) -> list:
        """Bot tashkilotchi chatiga o'tkazgan fayllarni tashkilotchi akkauntidan topadi.
        Ishtirokchilarga aynan shu nusxa yuboriladi — qayta yuklash shart emas, sifat o'zgarmaydi."""
        for attempt in range(4):
            found = {}
            async for m in self.client.iter_messages(bot_peer, limit=max(20, 3 * len(keys))):
                key = tg.media_key(m)
                if key in keys and key not in found:
                    found[key] = m.media
            if all(k in found for k in keys):
                return [found[k] for k in keys]
            await asyncio.sleep(1 + attempt)
        raise RuntimeError("bot o'tkazgan fayl tashkilotchi akkauntida topilmadi")

    async def _send_outgoing(self, peer, out: Outgoing):
        if not out.media:
            return await tg.send(self.client, peer, out.text, formatting_entities=out.entities, link_preview=True)
        if len(out.media) == 1:
            return await tg.send_file(self.client, peer, out.media[0], caption=out.captions[0],
                                      formatting_entities=out.caption_entities[0])
        return await tg.send_file(self.client, peer, out.media, caption=out.captions,
                                  formatting_entities=out.caption_entities)

    async def broadcast(self, out: Outgoing, progress=None) -> BroadcastResult:
        """Xabarni har bir ishtirokchining shaxsiy chatiga yuboradi. TEST — faqat Saved Messages ga namuna."""
        try:
            await self.refresh_participants()  # yaqinda qo'shilganlar ham olinsin
        except Exception as exc:  # noqa: BLE001
            log.warning("Papkani yangilab bo'lmadi, oldingi ro'yxat ishlatiladi: %s", exc)
        people = [(self.users[p["user_id"]], p["name"]) for p in self.store.participants()
                  if p["user_id"] in self.users]
        res = BroadcastResult(test=not self.cfg.live, total=len(people))
        if not self.cfg.live:
            names = ", ".join(name for _, name in people) or "—"
            head = (f"🧪 TEST — boshqaruv botiga kelgan xabar. LIVE rejimda quyidagi {len(people)} "
                    f"ishtirokchining har biriga shaxsiy chatiga yuborilardi:\n{names}\n\nXabarning o'zi 👇")
            for part in tg.split_text(head):
                await tg.send(self.client, "me", part)
            await self._send_outgoing("me", out)
            log.info("Tarqatish (TEST): %d kishiga ketardi", len(people))
            return res
        for i, (user, name) in enumerate(people, 1):
            async with self.send_lock:
                if _time.monotonic() < self.blocked_until:
                    res.left = [n for _, n in people[i - 1:]]
                    break
                try:
                    sent = await self._send_outgoing(user, out)
                except tg.SendBlocked as exc:
                    self.blocked_until = _time.monotonic() + 3600
                    log.error("Tarqatish to'xtatildi: %s", exc)
                    await self.alert("blocked", f"⛔️ Challenge nazoratchisi: {exc}. Xabar yuborish 1 soatga to'xtatildi.")
                    res.left = [n for _, n in people[i - 1:]]
                    break
                except Exception as exc:  # noqa: BLE001 — bitta odamdagi xato tarqatishni to'xtatmasin
                    log.warning("%s: yuborib bo'lmadi: %s", name, exc)
                    sent = None
                if sent:
                    res.ok += 1
                else:
                    res.failed.append(name)
                await asyncio.sleep(random.uniform(*self.cfg.send_delay))
            if progress is not None:
                try:
                    await progress(i, len(people), res.ok)
                except Exception:  # noqa: BLE001
                    log.debug("Tarqatish holatini yangilab bo'lmadi", exc_info=True)
        log.info("Tarqatish: %d/%d yuborildi, yetkazilmadi %d, to'xtab qoldi %d",
                 res.ok, res.total, len(res.failed), len(res.left))
        return res

    # ---------------- tezkor javob ----------------
    async def on_new_message(self, event) -> None:
        try:
            if not event.is_private or event.out:
                return
            user = self.users.get(event.sender_id)
            if user is None:
                return
            item = await self.ingest(user, event.message)
            if item is not None and item.task and self.cfg.auto_ack:
                self.schedule_ack(user, self.cfg.local_date(event.message.date))
        except Exception:  # noqa: BLE001
            log.exception("Yangi xabarni qayta ishlashda xato")

    def schedule_ack(self, user, day: date) -> None:
        old = self.ack_tasks.get(user.id)
        if old is not None and not old.done():
            old.cancel()  # ketma-ket kelgan xabarlarga bitta javob
        self.ack_tasks[user.id] = asyncio.create_task(self._ack_later(user, day))

    async def _ack_later(self, user, day: date) -> None:
        try:
            await asyncio.sleep(self.cfg.ack_delay)
        except asyncio.CancelledError:
            return
        await self.send_ack(user, day)

    async def send_ack(self, user, day: date) -> None:
        """Yangi topshirilgan vazifalar uchun bitta «qabul qilindi» javobi (oldin javob berilganlari takrorlanmaydi)."""
        try:
            p = self.store.participant(user.id)
            if p is None:
                return
            dkey = day.isoformat()
            st = compute_status(self.cfg, day, p, self.store.submissions(dkey, user.id))
            kind = f"{self.cfg.mode}:ack"
            before = set(filter(None, (self.store.action_detail(dkey, kind, user.id) or "").split(",")))
            got = [t for t in st.required if t in st.done]
            if st.book and "kitob" not in got:
                got.append("kitob")  # kitob talab qilinmasa ham — tinglaganni rag'batlantiramiz
            newly = [t for t in got if t not in before]
            if not newly:
                return
            text = ack_text(self.cfg, st)
            if not self.cfg.live:
                # TEST: javob yuborilmaydi, faqat qayd qilinadi (kechki hisobotda soni va namunasi chiqadi)
                self.store.set_action(dkey, kind, user.id, ",".join(sorted(before | set(newly))))
                self.store.meta_set(f"test_ack_sample:{dkey}", f"{st.name}|{text}")
                log.info("TEST: %s ga javob ketardi: %s", st.name, text.replace("\n", " / "))
                return
            if not self.acks_allowed():
                log.info("%s ga javob yuborilmadi: doktor avtomatik javoblarga ruxsat bermagan (/javoblar)", st.name)
                return
            text, _ = await humanize.rewrite(self.client, user, greeting_name(st), text,
                                             "мақтов: бугунги вазифа келди, раҳмат айт ва руҳлантир")
            if await self.deliver(user, st.name, text):
                self.store.set_action(dkey, kind, user.id, ",".join(sorted(before | set(newly))))
        except Exception:  # noqa: BLE001
            log.exception("Javob yuborishda xato")

    async def react_day(self, user, day: date) -> int:
        """Doktor 2026-12-11: chatni o'qilgan qilib, videoga ❤, shagomer rasmiga 👍 qo'yish (faqat LIVE)."""
        if not self.cfg.live:
            return 0
        from telethon.tl.functions.messages import SendReactionRequest
        from telethon.tl.types import ReactionEmoji
        dkey, kind = day.isoformat(), "live:react"
        done = set(filter(None, (self.store.action_detail(dkey, kind, user.id) or "").split(",")))
        sent, last = 0, 0
        try:
            for row in self.store.submissions(dkey, user.id):
                last = max(last, row["msg_id"])
                emoji = {"video": "❤", "photo": "👍", "voice": "👍", "audio": "👍"}.get(row["kind"])
                if emoji is None or str(row["msg_id"]) in done:
                    continue
                try:
                    await self.client(SendReactionRequest(peer=user, msg_id=row["msg_id"],
                                                          reaction=[ReactionEmoji(emoticon=emoji)]))
                    sent += 1
                except Exception as exc:  # noqa: BLE001
                    log.warning("Reaksiya qo'yilmadi (%s): %s", user.id, exc)
                done.add(str(row["msg_id"]))  # xato bo'lsa ham qayta urinmaymiz
                self.store.set_action(dkey, kind, user.id, ",".join(sorted(done)))
                await asyncio.sleep(random.uniform(1.0, 2.5))
            if last:
                await self.client.send_read_acknowledge(user, max_id=last)
        except Exception:  # noqa: BLE001
            log.exception("Reaksiya/o'qildi belgisida xato")
        if sent:
            log.info("Reaksiya → %s: %d ta", user.id, sent)
        return sent

    # ---------------- jadval ----------------
    def _due(self, dkey: str, key: str) -> bool:
        detail = self.store.action_detail(dkey, key)
        if detail is None:
            return True
        if detail.startswith("xato:"):
            tries = int(detail.split(":")[1] or 0)
            waited = _time.monotonic() - self.last_fail.get(f"{dkey}/{key}", -1e9)
            return tries < REPORT_RETRIES and waited > 300
        return False

    async def _run_job(self, dkey: str, key: str, job, done: str, label: str) -> None:
        """Kunda bir marta bajariladigan ish (eslatma, hisobot). Xato bo'lsa 5 daqiqadan keyin qayta urinadi
        (3 martagacha). job() matn qaytarsa, u bazaga natija sifatida yoziladi."""
        detail = self.store.action_detail(dkey, key) or ""
        tries = int(detail.split(":")[1]) if detail.startswith("xato:") else 0
        try:
            result = await job()
            self.store.set_action(dkey, key, 0, result if isinstance(result, str) and result else done)
        except Exception as exc:  # noqa: BLE001
            self.store.set_action(dkey, key, 0, f"xato:{tries + 1}")
            self.last_fail[f"{dkey}/{key}"] = _time.monotonic()
            log.exception("%s: yuborishda xato", label)
            await self.alert(f"fail:{key}", f"⚠️ {dkey} {label}ni yuborishda xato: {exc}")

    async def _run_report(self, day: date, late: bool = False) -> None:
        async def job():
            if self.panel is not None:
                await self.panel.expire_reminders(day)  # javobsiz qolgan eslatma so'rovlari endi yuborilmaydi
            await self.sync_day(day)
            await self.send_report(day, late=late)
        await self._run_job(day.isoformat(), f"{self.cfg.mode}:report", job,
                            "kechikib" if late else "yuborildi", "hisobot")

    async def tick(self) -> None:
        cfg, store = self.cfg, self.store
        now = cfg.now()
        today, t = now.date(), now.time()
        dkey, mode = today.isoformat(), cfg.mode

        if _time.monotonic() - self.last_refresh > REFRESH_EVERY:
            try:
                await self.refresh_participants()
            except Exception as exc:  # noqa: BLE001
                log.warning("Papkani yangilab bo'lmadi: %s", exc)
                await self.alert("folder", f"⚠️ Challenge nazoratchisi papkani o'qiy olmadi: {exc}")

        if t < cfg.report_time:
            due = [i for i, rt in enumerate(cfg.reminders) if t >= rt]
            if due:
                last = due[-1]
                for i in due[:-1]:  # dastur o'chiq bo'lgan paytdagi eski eslatmalar yuborilmaydi
                    slot = f"{mode}:slot{i + 1}"
                    if not store.action_done(dkey, slot):
                        store.set_action(dkey, slot, 0, "o'tkazib yuborildi")
                level = last + 1
                slot = f"{mode}:slot{level}"
                if self._due(dkey, slot):
                    # Doktor tasdig'i kerak bo'lsa — botda so'raladi, yuborish «✅ Ha» dan keyin (panel.py)
                    await self._run_job(dkey, slot, lambda: self._remind_slot(today, level), "bajarildi",
                                        f"{level}-eslatma")
        elif self._due(dkey, f"{mode}:report"):
            await self._run_report(today)

        # Kecha kompyuter o'chiq bo'lib hisobot ketmagan bo'lsa — kechikib yuboramiz
        yday = today - timedelta(days=1)
        first = store.meta_get(f"first_day:{mode}")
        if first and yday.isoformat() >= first and self._due(yday.isoformat(), f"{mode}:report"):
            await self._run_report(yday, late=True)

        # Ertalabki hisobot (kechagi kun yakuni)
        if cfg.morning_report is not None and first and yday.isoformat() >= first:
            start = datetime.combine(today, cfg.morning_report, cfg.tz)
            key = f"{mode}:morning"
            if start <= now < start + MORNING_WINDOW and self._due(dkey, key):
                await self._run_job(dkey, key, lambda: self.send_morning(today), "yuborildi", "ertalabki hisobot")

        # Avtomatik javoblar uchun doktordan bir marta ruxsat so'rash (botda Start bosilgandan keyin)
        if self.panel is not None:
            await self.panel.maybe_ask_acks()

    async def scheduler(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("Jadvalda xato")
            await asyncio.sleep(TICK_EVERY)


async def start_panel(cfg: Config, mon: Monitor, me) -> str:
    """Kardiolog uchun boshqaruv botini ishga tushiradi (token bo'lsa). Oynada ko'rsatiladigan holatni qaytaradi."""
    token = (load_secrets().get("bot_token") or "").strip()
    if not token:
        return "ulanmagan (bot.bat orqali ulanadi)"
    from .panel import ControlBot  # aylana importdan saqlanish uchun shu yerda
    bot_client = None
    try:
        bot_client = await tg.connect_bot(token)
        panel = ControlBot(cfg, mon, bot_client, owner_id=me.id, owner_name=tg.display_name(me))
        await panel.setup()
    except Exception as exc:  # noqa: BLE001 — bot ishlamasa ham asosiy nazorat davom etadi
        log.exception("Boshqaruv boti ishga tushmadi")
        if bot_client is not None:
            await bot_client.disconnect()
        return f"ishga tushmadi ({exc})"
    mon.panel = panel
    # Tashkilotchi akkaunti botni bir marta o'zi «Start» qiladi: bot fayllarni shu chat orqali uzatadi
    key = f"bot_owner_started:{panel.me.id}"
    if not mon.store.meta_get(key):
        try:
            await mon.client.send_message(panel.username, "/start")
            mon.store.meta_set(key, "1")
        except Exception as exc:  # noqa: BLE001
            log.warning("Botni tashkilotchi akkauntidan ishga tushirib bo'lmadi: %s", exc)
    await panel.resume()  # dastur yuborish paytida qayta ishga tushgan bo'lsa
    admins, approvers = panel.roles_summary()
    return f"@{panel.username} (adminlar: {admins}; tasdiqlaydi: {approvers})"


def report_desc(cfg: Config, mon: Monitor) -> str:
    parts = []
    if mon.panel is not None:
        parts.append("boshqaruv botida Start bosgan adminlar")
    if cfg.live and cfg.report_to.lower() != "me":
        parts.append(cfg.report_to)
    return (", ".join(parts) or "siz (Saved Messages)") + ("" if cfg.live else " — TEST")


def approve_desc(cfg: Config, mon: Monitor) -> str:
    if not cfg.approve:
        return "o'chiq — eslatmalar so'ramasdan yuboriladi"
    if mon.panel is None:
        return ("bot ulanmagan — LIVE rejimda eslatma yuborilmaydi" if cfg.live
                else "bot ulanmagan (TEST: eslatma ro'yxati Saved Messages ga)")
    return "har bir eslatma botda «✅ Ha» bosilgandan keyin"


async def run_forever(cfg: Config) -> int:
    """Asosiy rejim. Qaytish kodi 3 — sozlash xatosi (start.bat qayta urinmaydi)."""
    try:
        client = await tg.connect(clone=False)
    except tg.NotLoggedIn as exc:
        print(f"❌ {exc}")
        return 3
    store = Store(DB_PATH)
    ai = PhotoChecker(cfg.ai_enabled, cfg.ai_model)
    mon = Monitor(cfg, client, store, ai)
    sched = None
    try:
        me = await client.get_me()
        try:
            users = await mon.refresh_participants()
        except tg.FolderError as exc:
            print(f"❌ {exc}")
            return 3
        mon.initialized = True
        today = cfg.today()
        if not store.meta_get(f"first_day:{cfg.mode}"):
            store.meta_set(f"first_day:{cfg.mode}", today.isoformat())
        client.add_event_handler(mon.on_new_message, events.NewMessage(incoming=True))
        bot_status = await start_panel(cfg, mon, me)

        print("=" * 60)
        print(f" Challenge nazoratchisi ishga tushdi — {cfg.now():%d.%m.%Y %H:%M}")
        print(f" Akkaunt:        {tg.display_name(me)}" + (f" (@{me.username})" if me.username else ""))
        print(f" Papka:          «{cfg.folder}» — {len(users)} ishtirokchi")
        print(f" Rejim:          {'LIVE — xabarlar ishtirokchilarga boradi' if cfg.live else 'TEST — hamma xabar faqat Saved Messages ga'}")
        print(f" Eslatmalar:     {', '.join(r.strftime('%H:%M') for r in cfg.reminders)}   Hisobot: {cfg.report_time:%H:%M}")
        print(f" Hisobot kimga:  {report_desc(cfg, mon)}")
        print(f" Boshqaruv boti: {bot_status}")
        print(f" Tasdiqlash:     {approve_desc(cfg, mon)}")
        print(f" AI tekshiruv:   {ai.status_text()}")
        print("=" * 60)
        print(" Oynani yopmang. To'xtatish uchun Ctrl+C.")

        added = await mon.sync_day(today)
        log.info("Bugungi xabarlar o'qildi: %d ta yangi qayd", added)
        sched = asyncio.create_task(mon.scheduler())
        await client.run_until_disconnected()
        return 0
    finally:
        if sched is not None:
            sched.cancel()
        if mon.panel is not None and mon.panel.client.is_connected():
            await mon.panel.client.disconnect()
        store.close()
        if client.is_connected():
            await client.disconnect()
