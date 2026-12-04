"""SQLite persistence: chats, messages, uploads, extraction results, batches."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import event
from sqlmodel import Field, Session, SQLModel, create_engine, select

from .config import get_config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


class Chat(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    title: str = "New chat"
    title_locked: bool = False         # set when the user renames the chat
    auto_titled: bool = False          # set once the title was taken from an extracted tender
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow, index=True)
    pending_json: str = "{}"          # e.g. {"upload_id": ..., "missing": ["script_name"], "family": ...}

    @property
    def pending(self) -> dict:
        return json.loads(self.pending_json or "{}")


class Message(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    chat_id: str = Field(index=True, foreign_key="chat.id")
    role: str                          # user | assistant
    content: str = ""
    data_json: str = "{}"              # uploads, result ids, batch id, question, usage, stages
    created_at: datetime = Field(default_factory=utcnow, index=True)

    @property
    def data(self) -> dict:
        return json.loads(self.data_json or "{}")


class Upload(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    chat_id: Optional[str] = Field(default=None, index=True)
    filename: str
    size: int
    kind: str                          # record | batch | notice | text | none
    path: str
    summary_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def summary(self) -> dict:
        return json.loads(self.summary_json or "{}")


class ExtractionRecord(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    chat_id: Optional[str] = Field(default=None, index=True)
    upload_id: Optional[str] = None
    batch_id: Optional[str] = Field(default=None, index=True)
    record_index: int = 0
    script_name: str = ""
    status: str = ""                   # valid | review
    field_count: int = 0
    mode: str = ""
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    path: str = ""                     # JSON file with the API payload + engine output
    created_at: datetime = Field(default_factory=utcnow)


class Batch(SQLModel, table=True):
    id: str = Field(default_factory=new_id, primary_key=True)
    chat_id: Optional[str] = Field(default=None, index=True)
    upload_id: str
    status: str = "queued"             # queued | running | done | failed | stopped
    total: int = 0
    duplicates: int = 0
    done: int = 0
    valid: int = 0
    review: int = 0
    failed: int = 0
    skipped: int = 0
    cost_usd: float = 0.0
    zip_path: str = ""
    error: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    finished_at: Optional[datetime] = None


class ManualTask(SQLModel, table=True):
    """Work a person has to do: CAPTCHA/geo-blocked downloads, archived or missing attachments,
    tenders missing from the scrape. Resolved by the operator (never bypassed automatically)."""
    id: str = Field(default_factory=new_id, primary_key=True)
    kind: str = Field(index=True)       # captcha | bot_challenge | waf_blocked | geo_blocked | archived | missing_attachment | download_failed | missing_tender
    source: str = ""                    # script_name / family
    url: str = ""
    title: str = ""
    detail: str = ""
    hint: str = ""
    result_id: Optional[str] = None
    chat_id: Optional[str] = None
    status: str = Field(default="open", index=True)   # open | resolved | dismissed
    note: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)
    resolved_at: Optional[datetime] = None


class ChatUsage(SQLModel, table=True):
    """Token usage of conversational Claude calls (extraction usage is on ExtractionRecord)."""
    id: str = Field(default_factory=new_id, primary_key=True)
    chat_id: str = Field(index=True)
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    created_at: datetime = Field(default_factory=utcnow)


_engine = None


def get_engine():
    global _engine
    if _engine is None:
        cfg = get_config()
        cfg.var_dir.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(f"sqlite:///{cfg.db_path}", connect_args={"check_same_thread": False})

        @event.listens_for(_engine, "connect")
        def _pragmas(dbapi_conn, _record):  # pragma: no cover - sqlite setup
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        SQLModel.metadata.create_all(_engine)
    return _engine


def session() -> Session:
    return Session(get_engine(), expire_on_commit=False)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def chat_or_none(db: Session, chat_id: str) -> Chat | None:
    return db.get(Chat, chat_id)


def messages_for(db: Session, chat_id: str) -> list[Message]:
    return list(db.exec(select(Message).where(Message.chat_id == chat_id).order_by(Message.created_at)))
