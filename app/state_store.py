from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.domain import ManualStatus, StatusThresholds, TodoItem


class DashboardStateStore:
    """Durable dashboard-only state. It never writes to ThinkWise."""

    def __init__(self, path: Path, timezone: ZoneInfo) -> None:
        self._path = path
        self._timezone = timezone
        self._lock = threading.RLock()
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(
            str(path),
            check_same_thread=False,
            timeout=5,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA foreign_keys=ON")
            if str(path) != ":memory:":
                self._connection.execute("PRAGMA journal_mode=WAL")
            self._initialize()
            self.backup_if_due()

    def _initialize(self) -> None:
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS project_mark (
                hashfname  TEXT PRIMARY KEY,
                mark       TEXT NOT NULL CHECK(mark IN ('done', 'running', 'hold')),
                memo       TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS setting (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT ''
            );

            -- One shared list is intentional: every authorized account manages the CEO board.
            CREATE TABLE IF NOT EXISTS todo_item (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                text       TEXT NOT NULL CHECK(length(trim(text)) BETWEEN 1 AND 120),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS google_oauth_state (
                state_hash TEXT PRIMARY KEY,
                expires_at TEXT NOT NULL
            );

            -- AI 오늘 브리핑: KST 날짜 하나에 한 행. calls는 그날 AI 호출 횟수(비용 상한의 근거).
            CREATE TABLE IF NOT EXISTS briefing_day (
                day           TEXT PRIMARY KEY,
                fingerprint   TEXT NOT NULL DEFAULT '',
                text          TEXT,
                generated_at  TEXT,
                attempted_at  TEXT,
                calls         INTEGER NOT NULL DEFAULT 0,
                error_type    TEXT,
                model         TEXT,
                input_tokens  INTEGER,
                output_tokens INTEGER,
                elapsed_ms    INTEGER
            );

            -- 직원별 오늘 한 일 AI 요약: (KST 날짜, 회원 번호)마다 한 행. calls는 그 사람의 그날 AI 호출 횟수.
            CREATE TABLE IF NOT EXISTS worklog_summary (
                day           TEXT NOT NULL,
                member_no     INTEGER NOT NULL,
                fingerprint   TEXT NOT NULL DEFAULT '',
                text          TEXT,
                generated_at  TEXT,
                attempted_at  TEXT,
                calls         INTEGER NOT NULL DEFAULT 0,
                error_type    TEXT,
                model         TEXT,
                input_tokens  INTEGER,
                output_tokens INTEGER,
                elapsed_ms    INTEGER,
                PRIMARY KEY (day, member_no)
            );
            """
        )
        setting_columns = {
            str(row["name"])
            for row in self._connection.execute("PRAGMA table_info(setting)").fetchall()
        }
        if "updated_at" not in setting_columns:
            self._connection.execute(
                "ALTER TABLE setting ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''"
            )
        self._connection.commit()

    def get_marks(self) -> dict[str, ManualStatus]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT hashfname, mark FROM project_mark"
            ).fetchall()
        return {str(row["hashfname"]): row["mark"] for row in rows}

    def set_mark(self, hashfname: str, mark: ManualStatus, memo: str = "") -> None:
        updated_at = datetime.now(self._timezone).isoformat(timespec="seconds")
        with self._lock:
            self._connection.execute(
                """
                INSERT INTO project_mark(hashfname, mark, memo, updated_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(hashfname) DO UPDATE SET
                    mark = excluded.mark,
                    memo = excluded.memo,
                    updated_at = excluded.updated_at
                """,
                (hashfname, mark, memo, updated_at),
            )
            self._connection.commit()
            self.backup_if_due(force=True)

    def delete_mark(self, hashfname: str) -> None:
        with self._lock:
            self._connection.execute(
                "DELETE FROM project_mark WHERE hashfname = ?", (hashfname,)
            )
            self._connection.commit()
            self.backup_if_due(force=True)

    def get_thresholds(self) -> StatusThresholds:
        with self._lock:
            rows = self._connection.execute("SELECT k, v FROM setting").fetchall()
        values = {str(row["k"]): int(row["v"]) for row in rows}
        defaults = StatusThresholds()
        return StatusThresholds(
            active_days=values.get("active_days", defaults.active_days),
            idle_days=values.get("idle_days", defaults.idle_days),
            dormant_days=values.get("dormant_days", defaults.dormant_days),
            online_minutes=values.get("online_minutes", defaults.online_minutes),
        )

    def set_thresholds(self, thresholds: StatusThresholds) -> None:
        values = thresholds.model_dump()
        updated_at = datetime.now(self._timezone).isoformat(timespec="seconds")
        with self._lock:
            self._connection.executemany(
                """
                INSERT INTO setting(k, v, updated_at) VALUES(?, ?, ?)
                ON CONFLICT(k) DO UPDATE SET
                    v = excluded.v,
                    updated_at = excluded.updated_at
                """,
                [(key, str(value), updated_at) for key, value in values.items()],
            )
            self._connection.commit()
            self.backup_if_due(force=True)

    def list_todos(self) -> list[TodoItem]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT id, text, created_at FROM todo_item ORDER BY id"
            ).fetchall()
        return [
            TodoItem(
                id=int(row["id"]),
                text=str(row["text"]),
                created_at=str(row["created_at"]),
            )
            for row in rows
        ]

    def add_todo(self, text: str) -> TodoItem:
        created_at = datetime.now(self._timezone).isoformat(timespec="seconds")
        with self._lock:
            cursor = self._connection.execute(
                "INSERT INTO todo_item(text, created_at) VALUES(?, ?)",
                (text, created_at),
            )
            self._connection.commit()
            self.backup_if_due(force=True)
        return TodoItem(id=int(cursor.lastrowid), text=text, created_at=created_at)

    def delete_todo(self, todo_id: int) -> bool:
        # Completion removes the row too, so completed items never need periodic cleanup.
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM todo_item WHERE id = ?",
                (todo_id,),
            )
            self._connection.commit()
            if cursor.rowcount:
                self.backup_if_due(force=True)
        return cursor.rowcount > 0

    def create_google_oauth_state(self, ttl_minutes: int = 10) -> str:
        state = secrets.token_urlsafe(32)
        state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
        now = datetime.now(self._timezone)
        expires_at = (now + timedelta(minutes=ttl_minutes)).isoformat(timespec="seconds")
        with self._lock:
            self._connection.execute(
                "DELETE FROM google_oauth_state WHERE expires_at < ?",
                (now.isoformat(timespec="seconds"),),
            )
            self._connection.execute(
                "INSERT INTO google_oauth_state(state_hash, expires_at) VALUES(?, ?)",
                (state_hash, expires_at),
            )
            self._connection.commit()
        return state

    def consume_google_oauth_state(self, state: str) -> bool:
        state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
        now = datetime.now(self._timezone).isoformat(timespec="seconds")
        with self._lock:
            cursor = self._connection.execute(
                "DELETE FROM google_oauth_state WHERE state_hash = ? AND expires_at >= ?",
                (state_hash, now),
            )
            self._connection.execute(
                "DELETE FROM google_oauth_state WHERE expires_at < ?",
                (now,),
            )
            self._connection.commit()
        return cursor.rowcount > 0

    def get_briefing_day(self, day: date) -> dict[str, object] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM briefing_day WHERE day = ?", (day.isoformat(),)
            ).fetchone()
        return dict(row) if row else None

    def save_briefing_day(self, day: date, values: dict[str, object]) -> None:
        columns = ["day", *values]
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{name} = excluded.{name}" for name in values)
        with self._lock:
            self._connection.execute(
                f"INSERT INTO briefing_day({', '.join(columns)}) VALUES({placeholders}) "
                f"ON CONFLICT(day) DO UPDATE SET {updates}",
                (day.isoformat(), *values.values()),
            )
            # 30일보다 오래된 브리핑은 남길 이유가 없다(일정 제목이 저장소에 쌓이지 않게).
            cutoff = (day - timedelta(days=30)).isoformat()
            self._connection.execute("DELETE FROM briefing_day WHERE day < ?", (cutoff,))
            self._connection.commit()

    def get_worklog_summaries(self, day: date) -> dict[int, dict[str, object]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM worklog_summary WHERE day = ?", (day.isoformat(),)
            ).fetchall()
        return {int(row["member_no"]): dict(row) for row in rows}

    def save_worklog_summary(self, day: date, member_no: int, values: dict[str, object]) -> None:
        columns = ["day", "member_no", *values]
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{name} = excluded.{name}" for name in values)
        with self._lock:
            self._connection.execute(
                f"INSERT INTO worklog_summary({', '.join(columns)}) VALUES({placeholders}) "
                f"ON CONFLICT(day, member_no) DO UPDATE SET {updates}",
                (day.isoformat(), member_no, *values.values()),
            )
            # 요약은 '오늘' 화면용이다. 7일 넘게 남길 이유가 없다(업무 요약이 저장소에 쌓이지 않게).
            cutoff = (day - timedelta(days=7)).isoformat()
            self._connection.execute("DELETE FROM worklog_summary WHERE day < ?", (cutoff,))
            self._connection.commit()

    def backup_if_due(self, *, force: bool = False) -> Path | None:
        if str(self._path) == ":memory:":
            return None
        with self._lock:
            backup_dir = (self._path.parent / "backups").resolve()
            backup_dir.mkdir(parents=True, exist_ok=True)
            today = datetime.now(self._timezone).date()
            target = backup_dir / f"dashboard-{today.isoformat()}.db"
            self._remove_expired_backups(backup_dir, today)
            if target.exists() and not force:
                return target
            with sqlite3.connect(target) as destination:
                self._connection.backup(destination)
            return target

    def _remove_expired_backups(self, backup_dir: Path, today: date) -> None:
        cutoff = today - timedelta(days=29)
        for path in backup_dir.glob("dashboard-????-??-??.db"):
            try:
                backup_date = date.fromisoformat(path.stem.removeprefix("dashboard-"))
            except ValueError:
                continue
            if backup_date < cutoff and path.resolve().parent == backup_dir:
                path.unlink()

    def close(self) -> None:
        with self._lock:
            self._connection.close()
