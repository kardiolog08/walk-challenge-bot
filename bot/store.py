"""Mahalliy SQLite baza: ishtirokchilar, topshiriqlar, yuborilgan xabarlar, jarimalar."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS participants (
    user_id     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    first_name  TEXT,
    username    TEXT,
    phone       TEXT,
    active      INTEGER NOT NULL DEFAULT 1,
    first_seen  TEXT NOT NULL,
    updated     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions (
    user_id   INTEGER NOT NULL,
    msg_id    INTEGER NOT NULL,
    day       TEXT NOT NULL,
    ts        TEXT NOT NULL,
    kind      TEXT NOT NULL,      -- video | photo | voice | audio | text | doc
    task      TEXT,               -- video | qadam | kitob | NULL (aniqlanmagan)
    method    TEXT NOT NULL,      -- media | caption | ai | pending | voice | text | text-long
    steps     INTEGER,
    tall      INTEGER NOT NULL DEFAULT 0,
    note      TEXT,
    PRIMARY KEY (user_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_submissions_day ON submissions(day, user_id);
CREATE TABLE IF NOT EXISTS actions (
    day     TEXT NOT NULL,
    kind    TEXT NOT NULL,
    user_id INTEGER NOT NULL DEFAULT 0,
    ts      TEXT NOT NULL,
    detail  TEXT,
    PRIMARY KEY (day, kind, user_id)
);
CREATE TABLE IF NOT EXISTS fines (
    day     TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    amount  REAL NOT NULL,
    missing TEXT NOT NULL,
    mode    TEXT NOT NULL,
    PRIMARY KEY (day, user_id)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    # ---------------- ishtirokchilar ----------------
    def upsert_participant(self, user_id: int, name: str, first_name: str | None,
                           username: str | None, phone: str | None) -> bool:
        """Qo'shadi yoki yangilaydi. Yangi ishtirokchi bo'lsa True qaytaradi."""
        existed = self.db.execute(
            "SELECT 1 FROM participants WHERE user_id=?", (user_id,)
        ).fetchone() is not None
        now = _now()
        self.db.execute(
            """INSERT INTO participants(user_id, name, first_name, username, phone, active, first_seen, updated)
               VALUES(?, ?, ?, ?, ?, 1, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   name=excluded.name, first_name=excluded.first_name, username=excluded.username,
                   phone=excluded.phone, active=1, updated=excluded.updated""",
            (user_id, name, first_name, username, phone, now, now),
        )
        self.db.commit()
        return not existed

    def deactivate_except(self, user_ids: list[int]) -> None:
        if not user_ids:
            return  # papka bo'sh ko'rinsa ham hammani o'chirib yubormaslik uchun
        marks = ",".join("?" * len(user_ids))
        self.db.execute(f"UPDATE participants SET active=0 WHERE user_id NOT IN ({marks})", list(user_ids))
        self.db.commit()

    def participants(self, active_only: bool = True) -> list[sqlite3.Row]:
        sql = "SELECT * FROM participants"
        if active_only:
            sql += " WHERE active=1"
        return self.db.execute(sql + " ORDER BY name COLLATE NOCASE").fetchall()

    def participant(self, user_id: int) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM participants WHERE user_id=?", (user_id,)).fetchone()

    def set_first_name(self, user_id: int, first_name: str) -> None:
        """Murojaat shaklini («Баходир ака») darhol o'zgartirish."""
        self.db.execute("UPDATE participants SET first_name=? WHERE user_id=?", (first_name, user_id))
        self.db.commit()

    # ---------------- topshiriqlar ----------------
    def get_submission(self, user_id: int, msg_id: int) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM submissions WHERE user_id=? AND msg_id=?", (user_id, msg_id)
        ).fetchone()

    def save_submission(self, user_id: int, msg_id: int, day: str, ts: str, kind: str,
                        task: str | None, method: str, steps: int | None, tall: bool, note: str) -> None:
        self.db.execute(
            """INSERT INTO submissions(user_id, msg_id, day, ts, kind, task, method, steps, tall, note)
               VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, msg_id) DO UPDATE SET
                   kind=excluded.kind, task=excluded.task, method=excluded.method,
                   steps=excluded.steps, tall=excluded.tall, note=excluded.note""",
            (user_id, msg_id, day, ts, kind, task, method, steps, int(bool(tall)), note),
        )
        self.db.commit()

    def submissions(self, day: str, user_id: int | None = None) -> list[sqlite3.Row]:
        if user_id is None:
            return self.db.execute(
                "SELECT * FROM submissions WHERE day=? ORDER BY ts", (day,)
            ).fetchall()
        return self.db.execute(
            "SELECT * FROM submissions WHERE day=? AND user_id=? ORDER BY ts", (day, user_id)
        ).fetchall()

    # ---------------- bajarilgan amallar (eslatma, hisobot, javob) ----------------
    def action_done(self, day: str, kind: str, user_id: int = 0) -> bool:
        return self.db.execute(
            "SELECT 1 FROM actions WHERE day=? AND kind=? AND user_id=?", (day, kind, user_id)
        ).fetchone() is not None

    def action_detail(self, day: str, kind: str, user_id: int = 0) -> str | None:
        row = self.db.execute(
            "SELECT detail FROM actions WHERE day=? AND kind=? AND user_id=?", (day, kind, user_id)
        ).fetchone()
        return row["detail"] if row else None

    def set_action(self, day: str, kind: str, user_id: int = 0, detail: str = "") -> None:
        self.db.execute(
            """INSERT INTO actions(day, kind, user_id, ts, detail) VALUES(?, ?, ?, ?, ?)
               ON CONFLICT(day, kind, user_id) DO UPDATE SET ts=excluded.ts, detail=excluded.detail""",
            (day, kind, user_id, _now(), detail),
        )
        self.db.commit()

    def count_actions(self, day: str, kind: str) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM actions WHERE day=? AND kind=? AND user_id<>0", (day, kind)
        ).fetchone()
        return row["n"]

    # ---------------- jarimalar ----------------
    def set_fine(self, day: str, user_id: int, amount: float, missing: str, mode: str) -> None:
        self.db.execute(
            """INSERT INTO fines(day, user_id, amount, missing, mode) VALUES(?, ?, ?, ?, ?)
               ON CONFLICT(day, user_id) DO UPDATE SET
                   amount=excluded.amount, missing=excluded.missing, mode=excluded.mode""",
            (day, user_id, amount, missing, mode),
        )
        self.db.commit()

    def clear_fine(self, day: str, user_id: int) -> None:
        self.db.execute("DELETE FROM fines WHERE day=? AND user_id=?", (day, user_id))
        self.db.commit()

    def fine_totals(self, mode: str = "live") -> dict[int, tuple[float, int]]:
        rows = self.db.execute(
            "SELECT user_id, SUM(amount) AS total, COUNT(*) AS days FROM fines WHERE mode=? GROUP BY user_id",
            (mode,),
        ).fetchall()
        return {r["user_id"]: (r["total"], r["days"]) for r in rows}

    # ---------------- meta ----------------
    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.db.commit()

    def meta_items(self, prefix: str) -> list[tuple[str, str]]:
        rows = self.db.execute("SELECT key, value FROM meta WHERE key LIKE ? ORDER BY key", (prefix + "%",))
        return [(r["key"], r["value"]) for r in rows.fetchall()]

    def meta_del(self, key: str) -> None:
        self.db.execute("DELETE FROM meta WHERE key=?", (key,))
        self.db.commit()
