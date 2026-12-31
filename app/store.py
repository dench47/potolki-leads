from __future__ import annotations

import sqlite3
import threading
import uuid
from pathlib import Path

from app.domain.models import (
    Lead,
    Message,
    STATUS_COMPLETED,
    STATUS_IN_PROGRESS,
    utc_now_iso,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'in_progress',
    telegram_user_id INTEGER,
    telegram_username TEXT,
    name TEXT,
    contact_name TEXT,
    object_type TEXT,
    area_m2 REAL,
    deadline TEXT,
    phone TEXT,
    injection_flag INTEGER NOT NULL DEFAULT 0,
    blocked_flag INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    trello_card_id TEXT,
    trello_card_url TEXT,
    notified INTEGER NOT NULL DEFAULT 0,
    manager_chat_id TEXT,
    manager_name TEXT,
    manual_mode INTEGER NOT NULL DEFAULT 0,
    manager_taken_at TEXT,
    closed_at TEXT,
    name_clarify_asked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_leads_tg ON leads(telegram_user_id);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT NOT NULL REFERENCES leads(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'text',
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    trello_synced INTEGER NOT NULL DEFAULT 0,
    manager_forwarded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_messages_lead ON messages(lead_id);
CREATE TABLE IF NOT EXISTS processed_events (
    source TEXT NOT NULL,
    event_id TEXT NOT NULL,
    lead_id TEXT,
    outcome TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, event_id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id TEXT,
    action TEXT NOT NULL,
    actor TEXT NOT NULL,
    details TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_lead ON audit_log(lead_id);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS manager_links (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    lead_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS user_security (
    telegram_user_id INTEGER PRIMARY KEY,
    username TEXT,
    injection_attempts INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0,
    blocked_at TEXT,
    reason TEXT
);
"""

_LEAD_UPDATE_COLUMNS = {
    "status",
    "telegram_username",
    "name",
    "contact_name",
    "object_type",
    "area_m2",
    "deadline",
    "phone",
    "injection_flag",
    "blocked_flag",
    "completed_at",
    "trello_card_id",
    "trello_card_url",
    "notified",
    "manager_chat_id",
    "manager_name",
    "manual_mode",
    "manager_taken_at",
    "closed_at",
    "name_clarify_asked",
}

_LEAD_NEW_COLUMNS = {
    "contact_name": "TEXT",
    "manager_chat_id": "TEXT",
    "manager_name": "TEXT",
    "manual_mode": "INTEGER NOT NULL DEFAULT 0",
    "manager_taken_at": "TEXT",
    "closed_at": "TEXT",
    "name_clarify_asked": "INTEGER NOT NULL DEFAULT 0",
    "blocked_flag": "INTEGER NOT NULL DEFAULT 0",
}
_MESSAGE_NEW_COLUMNS = {
    "manager_forwarded": "INTEGER NOT NULL DEFAULT 0",
}


class LeadStore:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        existing = {row["name"] for row in self._conn.execute("PRAGMA table_info(leads)")}
        for column, definition in _LEAD_NEW_COLUMNS.items():
            if column not in existing:
                self._conn.execute(f"ALTER TABLE leads ADD COLUMN {column} {definition}")
        existing_messages = {row["name"] for row in self._conn.execute("PRAGMA table_info(messages)")}
        for column, definition in _MESSAGE_NEW_COLUMNS.items():
            if column not in existing_messages:
                self._conn.execute(f"ALTER TABLE messages ADD COLUMN {column} {definition}")
                if column == "manager_forwarded":
                    # Old completed dialogs were already delivered via the card/notification.
                    self._conn.execute(
                        "UPDATE messages SET manager_forwarded = 1 WHERE lead_id IN "
                        "(SELECT id FROM leads WHERE status = ?)",
                        (STATUS_COMPLETED,),
                    )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_lead(row: sqlite3.Row) -> Lead:
        keys = set(row.keys())
        return Lead(
            id=row["id"],
            source=row["source"],
            status=row["status"],
            telegram_user_id=row["telegram_user_id"],
            telegram_username=row["telegram_username"],
            name=row["name"],
            contact_name=row["contact_name"] if "contact_name" in keys else None,
            object_type=row["object_type"],
            area_m2=row["area_m2"],
            deadline=row["deadline"],
            phone=row["phone"],
            injection_flag=bool(row["injection_flag"]),
            blocked_flag=bool(row["blocked_flag"]) if "blocked_flag" in keys else False,
            created_at=row["created_at"],
            completed_at=row["completed_at"],
            trello_card_id=row["trello_card_id"],
            trello_card_url=row["trello_card_url"],
            notified=bool(row["notified"]),
            manager_chat_id=row["manager_chat_id"] if "manager_chat_id" in keys else None,
            manager_name=row["manager_name"] if "manager_name" in keys else None,
            manual_mode=bool(row["manual_mode"]) if "manual_mode" in keys else False,
            manager_taken_at=row["manager_taken_at"] if "manager_taken_at" in keys else None,
            closed_at=row["closed_at"] if "closed_at" in keys else None,
            name_clarify_asked=bool(row["name_clarify_asked"]) if "name_clarify_asked" in keys else False,
        )

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> Message:
        return Message(
            id=row["id"],
            lead_id=row["lead_id"],
            role=row["role"],
            kind=row["kind"],
            text=row["text"],
            created_at=row["created_at"],
            trello_synced=bool(row["trello_synced"]),
            manager_forwarded=(
                bool(row["manager_forwarded"]) if "manager_forwarded" in row.keys() else False
            ),
        )

    # --- leads

    def create_lead(
        self,
        source: str,
        telegram_user_id: int | None = None,
        telegram_username: str | None = None,
        name: str | None = None,
        lead_id: str | None = None,
    ) -> Lead:
        lead = Lead(
            id=lead_id or uuid.uuid4().hex,
            source=source,
            status=STATUS_IN_PROGRESS,
            telegram_user_id=telegram_user_id,
            telegram_username=telegram_username,
            name=name,
            created_at=utc_now_iso(),
        )
        with self._lock:
            self._conn.execute(
                "INSERT INTO leads (id, source, status, telegram_user_id, telegram_username, name, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    lead.id,
                    lead.source,
                    lead.status,
                    lead.telegram_user_id,
                    lead.telegram_username,
                    lead.name,
                    lead.created_at,
                ),
            )
            self._conn.commit()
        return lead

    def delete_lead(self, lead_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE lead_id = ?", (lead_id,))
            self._conn.execute("DELETE FROM leads WHERE id = ?", (lead_id,))
            self._conn.commit()

    def get_lead(self, lead_id: str) -> Lead | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return self._row_to_lead(row) if row else None

    def get_latest_lead_for_user(self, telegram_user_id: int) -> Lead | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM leads WHERE telegram_user_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (telegram_user_id,),
            ).fetchone()
        return self._row_to_lead(row) if row else None

    def update_lead(self, lead_id: str, **fields: object) -> None:
        clean: dict[str, object] = {}
        for key, value in fields.items():
            if key not in _LEAD_UPDATE_COLUMNS:
                raise ValueError(f"Unexpected lead column: {key}")
            if isinstance(value, bool):
                value = int(value)
            clean[key] = value
        if not clean:
            return
        assignments = ", ".join(f"{key} = ?" for key in clean)
        values = list(clean.values()) + [lead_id]
        with self._lock:
            self._conn.execute(f"UPDATE leads SET {assignments} WHERE id = ?", values)
            self._conn.commit()

    def try_mark_completed(self, lead_id: str, completed_at: str | None = None) -> bool:
        completed_at = completed_at or utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE leads SET status = ?, completed_at = ? WHERE id = ? AND status != ?",
                (STATUS_COMPLETED, completed_at, lead_id, STATUS_COMPLETED),
            )
            if cur.rowcount > 0:
                # Messages from the dialog itself are already in the card/notification;
                # only messages sent after the card are queued for the manager on takeover.
                self._conn.execute(
                    "UPDATE messages SET manager_forwarded = 1 WHERE lead_id = ? AND role = 'client'",
                    (lead_id,),
                )
            self._conn.commit()
            return cur.rowcount > 0

    def list_pending_leads(self) -> list[Lead]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT l.* FROM leads l
                WHERE l.status = ?
                  AND (
                    l.trello_card_id IS NULL
                    OR l.notified = 0
                    OR EXISTS (
                        SELECT 1 FROM messages m
                        WHERE m.lead_id = l.id AND m.trello_synced = 0
                    )
                  )
                ORDER BY l.created_at ASC
                """,
                (STATUS_COMPLETED,),
            ).fetchall()
        return [self._row_to_lead(r) for r in rows]

    def count_leads(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM leads").fetchone()
        return int(row["c"])

    # --- manager assignment and HITL

    def assign_manager(self, lead_id: str, manager_chat_ids: list[int]) -> tuple[int | None, str | None]:
        with self._lock:
            row = self._conn.execute(
                "SELECT manager_chat_id, manager_name FROM leads WHERE id = ?", (lead_id,)
            ).fetchone()
            if row is None:
                return None, None
            if row["manager_chat_id"]:
                try:
                    return int(row["manager_chat_id"]), row["manager_name"]
                except ValueError:
                    return None, row["manager_name"]
            if not manager_chat_ids:
                return None, None
            kv_row = self._conn.execute("SELECT value FROM kv WHERE key = 'rr_index'").fetchone()
            try:
                counter = int(kv_row["value"]) if kv_row else 0
            except (TypeError, ValueError):
                counter = 0
            idx = counter % len(manager_chat_ids)
            chat_id = manager_chat_ids[idx]
            manager_name = f"Менеджер {idx + 1}"
            self._conn.execute(
                "INSERT INTO kv (key, value) VALUES ('rr_index', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(counter + 1),),
            )
            self._conn.execute(
                "UPDATE leads SET manager_chat_id = ?, manager_name = ? WHERE id = ?",
                (str(chat_id), manager_name, lead_id),
            )
            self._conn.commit()
            return chat_id, manager_name

    def list_manual_leads_for_chat(self, chat_id: int) -> list[Lead]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM leads WHERE manager_chat_id = ? AND manual_mode = 1 "
                "ORDER BY manager_taken_at DESC, created_at DESC",
                (str(chat_id),),
            ).fetchall()
        return [self._row_to_lead(r) for r in rows]

    def add_manager_link(self, chat_id: int, message_id: int, lead_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO manager_links (chat_id, message_id, lead_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (chat_id, message_id, lead_id, utc_now_iso()),
            )
            self._conn.commit()

    def get_link_lead_id(self, chat_id: int, message_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT lead_id FROM manager_links WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
        return row["lead_id"] if row else None

    def has_manager_link(self, lead_id: str, chat_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM manager_links WHERE lead_id = ? AND chat_id = ? LIMIT 1",
                (lead_id, chat_id),
            ).fetchone()
        return bool(row)

    def get_manager_links_for_lead(self, lead_id: str) -> list[tuple[int, int]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT chat_id, message_id FROM manager_links WHERE lead_id = ? ORDER BY rowid ASC",
                (lead_id,),
            ).fetchall()
        return [(int(row["chat_id"]), int(row["message_id"])) for row in rows]

    # --- idempotency / dedup / audit

    def register_event(
        self, source: str, event_id: str, lead_id: str | None = None, outcome: str = "accepted"
    ) -> bool:
        """Atomic insert-first dedup: returns False if the event was already seen."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO processed_events (source, event_id, lead_id, outcome, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (source, event_id, lead_id, outcome, utc_now_iso()),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def get_event_lead_id(self, source: str, event_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT lead_id FROM processed_events WHERE source = ? AND event_id = ?",
                (source, event_id),
            ).fetchone()
        return row["lead_id"] if row else None

    def mark_event_outcome(self, source: str, event_id: str, outcome: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE processed_events SET outcome = ? WHERE source = ? AND event_id = ?",
                (outcome, source, event_id),
            )
            self._conn.commit()

    def audit(self, lead_id: str | None, action: str, actor: str, details: str | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_log (lead_id, action, actor, details, created_at) VALUES (?, ?, ?, ?, ?)",
                (lead_id, action, actor, details, utc_now_iso()),
            )
            self._conn.commit()

    def list_audit(self, lead_id: str) -> list[dict[str, object]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT action, actor, details, created_at FROM audit_log WHERE lead_id = ? ORDER BY id ASC",
                (lead_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    # --- messages

    def add_message(self, lead_id: str, role: str, kind: str, text: str) -> Message:
        created_at = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO messages (lead_id, role, kind, text, created_at) VALUES (?, ?, ?, ?, ?)",
                (lead_id, role, kind, text, created_at),
            )
            self._conn.commit()
            msg_id = cur.lastrowid
        return Message(
            id=msg_id,
            lead_id=lead_id,
            role=role,
            kind=kind,
            text=text,
            created_at=created_at,
        )

    def list_messages(self, lead_id: str) -> list[Message]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE lead_id = ? ORDER BY id ASC", (lead_id,)
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def list_unsynced_messages(self, lead_id: str) -> list[Message]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE lead_id = ? AND trello_synced = 0 ORDER BY id ASC",
                (lead_id,),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def list_unforwarded_client_messages(self, lead_id: str) -> list[Message]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE lead_id = ? AND role = 'client' "
                "AND manager_forwarded = 0 ORDER BY id ASC",
                (lead_id,),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def mark_message_forwarded(self, message_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET manager_forwarded = 1 WHERE id = ?", (message_id,)
            )
            self._conn.commit()

    def mark_message_synced(self, message_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE messages SET trello_synced = 1 WHERE id = ?", (message_id,))
            self._conn.commit()

    def update_message_text(self, message_id: int, text: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE messages SET text = ? WHERE id = ?", (text, message_id))
            self._conn.commit()

    def count_messages(self, lead_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE lead_id = ?", (lead_id,)
            ).fetchone()
        return int(row["c"])

    # --- security: injection attempts and blacklist

    def register_injection_attempt(
        self, telegram_user_id: int, username: str | None = None
    ) -> int:
        username = username or None
        with self._lock:
            row = self._conn.execute(
                "SELECT injection_attempts FROM user_security WHERE telegram_user_id = ?",
                (telegram_user_id,),
            ).fetchone()
            if row is None:
                attempts = 1
                self._conn.execute(
                    "INSERT INTO user_security (telegram_user_id, username, injection_attempts) "
                    "VALUES (?, ?, ?)",
                    (telegram_user_id, username, attempts),
                )
            elif row["injection_attempts"] >= 2:
                attempts = int(row["injection_attempts"])
                if username:
                    self._conn.execute(
                        "UPDATE user_security SET username = ? WHERE telegram_user_id = ?",
                        (username, telegram_user_id),
                    )
            else:
                attempts = int(row["injection_attempts"]) + 1
                self._conn.execute(
                    "UPDATE user_security SET injection_attempts = ?, "
                    "username = COALESCE(?, username) WHERE telegram_user_id = ?",
                    (attempts, username, telegram_user_id),
                )
            self._conn.commit()
            return attempts

    def block_user(
        self, telegram_user_id: int, username: str | None = None, reason: str = "prompt_injection"
    ) -> None:
        with self._lock:
            existing = self._conn.execute(
                "SELECT 1 FROM user_security WHERE telegram_user_id = ?", (telegram_user_id,)
            ).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE user_security SET blocked = 1, blocked_at = ?, reason = ?, "
                    "username = COALESCE(?, username) WHERE telegram_user_id = ?",
                    (utc_now_iso(), reason, username or None, telegram_user_id),
                )
            else:
                self._conn.execute(
                    "INSERT INTO user_security (telegram_user_id, username, injection_attempts, "
                    "blocked, blocked_at, reason) VALUES (?, ?, 0, 1, ?, ?)",
                    (telegram_user_id, username or None, utc_now_iso(), reason),
                )
            self._conn.execute(
                "UPDATE user_security SET injection_attempts = MAX(injection_attempts, 2) "
                "WHERE telegram_user_id = ?",
                (telegram_user_id,),
            )
            self._conn.commit()

    def is_user_blocked(self, telegram_user_id: int, username: str | None = None) -> bool:
        with self._lock:
            if username:
                row = self._conn.execute(
                    "SELECT 1 FROM user_security WHERE blocked = 1 AND "
                    "(telegram_user_id = ? OR (username IS NOT NULL AND lower(username) = lower(?)))",
                    (telegram_user_id, username),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT 1 FROM user_security WHERE blocked = 1 AND telegram_user_id = ?",
                    (telegram_user_id,),
                ).fetchone()
        return bool(row)

    def get_user_security(self, telegram_user_id: int) -> dict[str, object] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM user_security WHERE telegram_user_id = ?", (telegram_user_id,)
            ).fetchone()
        return dict(row) if row else None

    def ping(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1").fetchone()
        return bool(row)
