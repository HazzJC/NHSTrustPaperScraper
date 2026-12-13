"""Engine, sessions and the full-text index."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from . import settings
from .models import Base

_engines: dict[str, object] = {}

FTS_DDL = [
    "CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(text, content='pages', content_rowid='id', "
    "tokenize='porter unicode61')",
    "CREATE TRIGGER IF NOT EXISTS pages_ai AFTER INSERT ON pages BEGIN "
    "INSERT INTO pages_fts(rowid, text) VALUES (new.id, new.text); END",
    "CREATE TRIGGER IF NOT EXISTS pages_ad AFTER DELETE ON pages BEGIN "
    "INSERT INTO pages_fts(pages_fts, rowid, text) VALUES('delete', old.id, old.text); END",
    "CREATE TRIGGER IF NOT EXISTS pages_au AFTER UPDATE ON pages BEGIN "
    "INSERT INTO pages_fts(pages_fts, rowid, text) VALUES('delete', old.id, old.text); "
    "INSERT INTO pages_fts(rowid, text) VALUES (new.id, new.text); END",
]


def _add_missing_columns(engine) -> None:
    """Bring an older database up to the current schema. Only ever adds columns."""
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            have = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table.name})"))}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}"
                if col.server_default is not None:
                    ddl += f" DEFAULT '{col.server_default.arg}'"
                conn.execute(text(ddl))


def get_engine(path: Path | None = None):
    path = Path(path or settings.DB_PATH)
    key = str(path)
    if key not in _engines:
        path.parent.mkdir(parents=True, exist_ok=True)
        # No connection pool: many worker threads each hold a session for a whole organisation, and a
        # SQLite connection costs nothing to open.
        engine = create_engine(f"sqlite:///{path}", future=True, connect_args={"check_same_thread": False}, poolclass=NullPool)

        @event.listens_for(engine, "connect")
        def _pragmas(conn, _):
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=120000")
            cur.close()

        Base.metadata.create_all(engine)
        _add_missing_columns(engine)
        with engine.begin() as conn:
            for ddl in FTS_DDL:
                conn.execute(text(ddl))
        _engines[key] = engine
    return _engines[key]


@contextmanager
def session(path: Path | None = None):
    s: Session = sessionmaker(get_engine(path), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
