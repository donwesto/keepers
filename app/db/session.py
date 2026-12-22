from __future__ import annotations

import datetime
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db.models import Base

logger = logging.getLogger("keepers.app")

SQLITE_BUSY_TIMEOUT_S = 30.0

_engine = None
_SessionLocal: sessionmaker | None = None


def _migrate_schema(engine) -> None:
    """Additive-only migration for a database created by an older version of
    this app: for each table that already exists, add any column the current
    ORM models declare but the actual table is missing.

    Never drops, renames, or alters an existing column, never touches row
    data, and always adds new columns as nullable (regardless of what the ORM
    model declares) so this can never fail against a table that already has
    rows. This is deliberately simple rather than a full migration framework:
    the schema only ever grows additively in this app.
    """
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            existing_cols = {
                row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info('{table.name}')").fetchall()
            }
            if not existing_cols:
                continue  # brand-new table; create_all() already created it fully
            for column in table.columns:
                if column.name in existing_cols:
                    continue
                col_type = column.type.compile(engine.dialect)
                conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {col_type}')
                logger.info("Schema migration: added column %s.%s", table.name, column.name)
        conn.commit()


# Audit tables whose photo_id became nullable with ON DELETE SET NULL, so the audit
# records outlive photo rows that "Sync library" removes. Databases from before that
# change have photo_id NOT NULL, which SQLite can't alter in place.
_AUDIT_TABLES = ("deletion_audit", "rotation_audit")


def _audit_table_is_stale(cursor, name: str) -> bool:
    columns = cursor.execute(f"PRAGMA table_info('{name}')").fetchall()  # cid, name, type, notnull, ...
    if not columns:
        return False  # brand-new database; create_all() made it in the current shape
    not_null = any(c[1] == "photo_id" and c[3] for c in columns)
    fks = cursor.execute(f"PRAGMA foreign_key_list('{name}')").fetchall()  # ..., from(3), ..., on_delete(6)
    set_null = any(fk[3] == "photo_id" and fk[6].upper() == "SET NULL" for fk in fks)
    return not_null or not set_null


def _backup_database(db_path: Path) -> Path:
    """Consistent copy (includes the WAL) next to the database, before a migration."""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    target = db_path.with_name(f"{db_path.stem}_backup_{stamp}{db_path.suffix}")
    source = sqlite3.connect(db_path)
    try:
        destination = sqlite3.connect(target)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    return target


def _rebuild_stale_audit_tables(engine, db_path: Path) -> None:
    """One-time rebuild of the audit tables into their current shape, keeping every
    row. Backs the database up first, runs in one transaction, and refuses to commit
    if foreign-key integrity would be broken."""
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        stale = [name for name in _AUDIT_TABLES if _audit_table_is_stale(cursor, name)]
        if not stale:
            return
        backup = _backup_database(db_path)
        logger.info("Schema migration: rebuilding %s (backup: %s)", ", ".join(stale), backup)
        cursor.execute("PRAGMA foreign_keys=OFF")  # only takes effect outside a transaction
        try:
            cursor.execute("BEGIN")
            for name in stale:
                table = Base.metadata.tables[name]
                old_columns = {c[1] for c in cursor.execute(f"PRAGMA table_info('{name}')").fetchall()}
                columns = ", ".join(f'"{c.name}"' for c in table.columns if c.name in old_columns)
                cursor.execute(f'ALTER TABLE "{name}" RENAME TO "{name}__old"')
                cursor.execute(str(CreateTable(table).compile(engine)))
                cursor.execute(f'INSERT INTO "{name}" ({columns}) SELECT {columns} FROM "{name}__old"')
                cursor.execute(f'DROP TABLE "{name}__old"')  # also drops its indexes
                for index in table.indexes:
                    cursor.execute(str(CreateIndex(index).compile(engine)))
            problems = cursor.execute("PRAGMA foreign_key_check").fetchall()
            if problems:
                raise RuntimeError(f"Audit table rebuild would break foreign keys: {problems[:5]}")
            raw.commit()
        except Exception:
            raw.rollback()
            raise
        finally:
            cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        raw.close()


def audit_tables_ready(engine) -> bool:
    """False while the audit tables still have the old NOT NULL photo link, i.e. their
    one-time rebuild failed: then photo rows with audit records can't be removed."""
    raw = engine.raw_connection()
    try:
        cursor = raw.cursor()
        return not any(_audit_table_is_stale(cursor, name) for name in _AUDIT_TABLES)
    finally:
        raw.close()


def init_engine(db_path: Path):
    global _engine, _SessionLocal
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Scans, checks and the UI write from several threads at once. SQLite allows one
    # writer at a time; instead of failing with "database is locked" after the default
    # 5 s, a writer waits up to 30 s for the other one to finish.
    _engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_S})

    @event.listens_for(_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute(f"PRAGMA busy_timeout={int(SQLITE_BUSY_TIMEOUT_S * 1000)}")
        cursor.close()

    Base.metadata.create_all(_engine)
    _migrate_schema(_engine)
    try:
        _rebuild_stale_audit_tables(_engine, db_path)
    except Exception:  # noqa: BLE001 - rolled back; the app works, only "Sync library" stays off
        logger.exception("Schema migration of the audit tables failed and was rolled back")
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def dispose_engine() -> None:
    """Close every connection to the database, e.g. before its folder is moved."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_engine():
    if _engine is None:
        raise RuntimeError("Database engine not initialized; call init_engine() first")
    return _engine


@contextmanager
def session_scope() -> Session:
    if _SessionLocal is None:
        raise RuntimeError("Database engine not initialized; call init_engine() first")
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
