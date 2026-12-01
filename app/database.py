"""SQLite 引擎与会话管理。"""

from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATA_DIR = os.environ.get("APP_DATA_DIR", "/data")
DB_PATH = os.environ.get("APP_DB_PATH", os.path.join(DATA_DIR, "license.db"))


class Base(DeclarativeBase):
    pass


def _make_engine():
    # check_same_thread=False：FastAPI 依赖注入会在不同线程中使用会话。
    # timeout：写锁竞争时等待 30s 而不是立即报 database is locked。
    engine = create_engine(
        f"sqlite:///{DB_PATH}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )

    # WAL：读不阻塞写、写不阻塞读；每个事务读到的都是某一已提交状态的一致快照。
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def init_db() -> None:
    """建表并保证数据目录存在；已存在的表与数据保持不变（重启可查）。"""

    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    from app import models  # noqa: F401  确保模型已注册到 Base.metadata

    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
