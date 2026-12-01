"""pytest 夹具：每个测试使用独立的临时 SQLite 数据库。"""

from __future__ import annotations

import pytest


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("APP_DB_PATH", str(db_path))

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import database, main
    from app.database import Base
    from fastapi.testclient import TestClient

    # 替换全局引擎/会话工厂为指向临时文件的新引擎，模型模块不重新加载，
    # 因此 ORM 类与 Base.metadata 的注册关系保持不变。
    test_engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    test_session = sessionmaker(bind=test_engine, autoflush=False, autocommit=False, future=True)
    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(database, "SessionLocal", test_session)
    Base.metadata.create_all(bind=test_engine)

    with TestClient(main.app) as test_client:
        yield test_client

    test_engine.dispose()
