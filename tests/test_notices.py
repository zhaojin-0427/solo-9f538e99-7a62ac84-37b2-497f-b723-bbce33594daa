"""告知正文勘误、交付登记、补寄回执与待补查询的端到端测试。"""

from __future__ import annotations

import os
import threading


# --------------------------------------------------------------------------- 夹具与辅助


def _seed_manifest(client, *, licenses=("MIT", "Apache-2.0", "BSD-3-Clause")) -> int:
    """走完整组件 -> 试算 -> 补批 -> 签发流程，返回已签发清单号（manifest id）。"""
    client.post(
        "/components",
        json={"name": "alpha", "spdx_expression": "MIT OR GPL-3.0-only"},
    )
    client.post(
        "/components",
        json={"name": "beta", "spdx_expression": "Apache-2.0 AND (MIT OR ISC)"},
    )
    client.post("/components", json={"name": "gamma", "spdx_expression": "BSD-3-Clause"})
    client.post("/trials")
    client.put("/rosters/approved", json={"license_ids": list(licenses)})
    issued = client.post("/trials/1/issue")
    assert issued.status_code == 200, issued.text
    return issued.json()["manifest_id"]


def _register_rev1(client):
    for license_id in ("MIT", "Apache-2.0", "BSD-3-Clause"):
        r = client.post("/license-revisions", json={"license_id": license_id})
        assert r.status_code == 201, r.text
        assert r.json()["revision"] == 1


def _rev1_items():
    return [
        {"license_id": "Apache-2.0", "revision": 1},
        {"license_id": "BSD-3-Clause", "revision": 1},
        {"license_id": "MIT", "revision": 1},
    ]


# --------------------------------------------------------------------------- 修订登记


def test_revision_autoincrement_and_explicit_sequence(client):
    r = client.post("/license-revisions", json={"license_id": "MIT"})
    assert r.status_code == 201
    assert r.json()["revision"] == 1

    # 自动递增。
    r = client.post(
        "/license-revisions",
        json={"license_id": "MIT", "note": "勘误：联系方式更新"},
    )
    assert r.status_code == 201
    assert r.json()["revision"] == 2
    assert r.json()["note"] == "勘误：联系方式更新"

    # 显式且恰好递增也允许。
    r = client.post("/license-revisions", json={"license_id": "MIT", "revision": 3})
    assert r.status_code == 201
    assert r.json()["revision"] == 3

    # 另一许可独立编号。
    r = client.post("/license-revisions", json={"license_id": "ISC"})
    assert r.json()["revision"] == 1

    # 列表与过滤。
    rows = client.get("/license-revisions").json()
    assert [(row["license_id"], row["revision"]) for row in rows] == [
        ("ISC", 1),
        ("MIT", 1),
        ("MIT", 2),
        ("MIT", 3),
    ]
    assert [row["revision"] for row in client.get(
        "/license-revisions", params={"license_id": "MIT"}
    ).json()] == [1, 2, 3]


def test_revision_must_increment_from_one(client):
    # 首次登记必须是 1。
    r = client.post("/license-revisions", json={"license_id": "MIT", "revision": 2})
    assert r.status_code == 400
    assert r.json()["detail"]["reason"] == "revision_not_incremental"

    client.post("/license-revisions", json={"license_id": "MIT"})
    # 跳号/回退都拒绝。
    for bad in (3, 1):
        r = client.post(
            "/license-revisions", json={"license_id": "MIT", "revision": bad}
        )
        assert r.status_code == 400
        assert r.json()["detail"]["reason"] == "revision_not_incremental"


def test_concurrent_revision_registration_single_winner(client):
    # 并发登记同一许可的下一个修订号：只能有一个显式 rev=2 胜出，其余 400/409，
    # 且库里最终只有一条 rev=2。
    client.post("/license-revisions", json={"license_id": "MIT"})
    outcomes = []
    barrier = threading.Barrier(5)

    def worker():
        barrier.wait()
        outcomes.append(
            client.post(
                "/license-revisions", json={"license_id": "MIT", "revision": 2}
            ).status_code
        )

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes.count(201) == 1
    # 落选者要么在赢家提交后被“非递增”拒绝(400)，要么与赢家同时插入撞上唯一约束(409)。
    assert set(outcomes) <= {201, 400, 409}
    rows = client.get("/license-revisions", params={"license_id": "MIT"}).json()
    assert [row["revision"] for row in rows] == [1, 2]


# --------------------------------------------------------------------------- 交付登记校验


def test_delivery_registration_happy_path_and_list(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)

    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-001",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": _rev1_items(),
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["delivery_no"] == "DLV-001"
    assert [item["license_id"] for item in body["items"]] == [
        "Apache-2.0",
        "BSD-3-Clause",
        "MIT",
    ]

    # 按客户/单号过滤。
    assert len(client.get("/deliveries", params={"customer": "acme"}).json()) == 1
    assert client.get("/deliveries", params={"customer": "other"}).json() == []
    assert client.get(f"/deliveries/{body['id']}").json()["manifest_no"] == str(manifest_id)


def test_delivery_unknown_manifest_404(client):
    _register_rev1(client)
    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-X",
            "customer": "acme",
            "manifest_no": "999",
            "items": _rev1_items(),
        },
    )
    assert r.status_code == 404
    assert r.json()["detail"]["reason"] == "manifest_not_found"


def test_delivery_missing_item_rejects_whole_order(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    items = [item for item in _rev1_items() if item["license_id"] != "MIT"]

    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-BAD",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": items,
        },
    )
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert detail["reason"] == "items_do_not_match_manifest"
    assert detail["missing"] == ["MIT"]
    assert detail["extra"] == []
    # 整单拒绝：没有任何交付落库。
    assert client.get("/deliveries").json() == []


def test_delivery_extra_item_rejects_whole_order(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    client.post("/license-revisions", json={"license_id": "ISC"})
    items = _rev1_items() + [{"license_id": "ISC", "revision": 1}]

    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-BAD",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": items,
        },
    )
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert detail["reason"] == "items_do_not_match_manifest"
    assert detail["missing"] == []
    assert detail["extra"] == ["ISC"]
    assert client.get("/deliveries").json() == []


def test_delivery_unregistered_revision_rejects_whole_order(client):
    manifest_id = _seed_manifest(client)
    # 只登记两个许可的修订号，BSD-3-Clause 未登记。
    client.post("/license-revisions", json={"license_id": "MIT"})
    client.post("/license-revisions", json={"license_id": "Apache-2.0"})

    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-BAD",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": _rev1_items(),
        },
    )
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert detail["reason"] == "revision_not_registered"
    assert detail["unregistered"] == ["BSD-3-Clause@1"]
    assert client.get("/deliveries").json() == []


def test_delivery_duplicate_license_in_items_rejected(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    items = _rev1_items() + [{"license_id": "MIT", "revision": 1}]
    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-BAD",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": items,
        },
    )
    assert r.status_code == 400
    assert r.json()["detail"]["reason"] == "duplicate_license_in_items"
    assert client.get("/deliveries").json() == []


def test_delivery_duplicate_delivery_no_conflict(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    payload = {
        "delivery_no": "DLV-001",
        "customer": "acme",
        "manifest_no": str(manifest_id),
        "items": _rev1_items(),
    }
    assert client.post("/deliveries", json=payload).status_code == 201
    r = client.post("/deliveries", json=payload)
    assert r.status_code == 409


# --------------------------------------------------------------------------- 勘误后待补与抵补


def test_erratum_creates_pending_then_new_delivery_cures_all(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)

    # 两笔交付给同一客户，随附均为 rev1。
    for no in ("DLV-001", "DLV-002"):
        r = client.post(
            "/deliveries",
            json={
                "delivery_no": no,
                "customer": "acme",
                "manifest_no": str(manifest_id),
                "items": _rev1_items(),
            },
        )
        assert r.status_code == 201, r.text

    # 全部随附最新版：尚无待补。
    assert client.get("/pending-supplements").json() == []

    # MIT 勘误到 rev2：两笔历史交付都进入待补，且只涉及 MIT。
    r = client.post(
        "/license-revisions", json={"license_id": "MIT", "note": "勘误"}
    )
    assert r.status_code == 201 and r.json()["revision"] == 2

    pending = client.get("/pending-supplements").json()
    assert len(pending) == 1
    row = pending[0]
    assert row == {
        "customer": "acme",
        "license_id": "MIT",
        "latest_revision": 2,
        "delivered_revision": 1,
        "delivery_nos": ["DLV-001", "DLV-002"],
    }

    # 过滤参数生效。
    assert (
        client.get(
            "/pending-supplements", params={"license_id": "Apache-2.0"}
        ).json()
        == []
    )
    assert (
        len(client.get("/pending-supplements", params={"customer": "acme"}).json())
        == 1
    )

    # 新一笔交付直接随附 MIT rev2：该客户该许可的全部历史交付一次性补齐。
    r = client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-003",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": [
                {"license_id": "Apache-2.0", "revision": 1},
                {"license_id": "BSD-3-Clause", "revision": 1},
                {"license_id": "MIT", "revision": 2},
            ],
        },
    )
    assert r.status_code == 201, r.text
    assert client.get("/pending-supplements").json() == []


def test_customers_are_independent(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    for customer in ("acme", "globex"):
        client.post(
            "/deliveries",
            json={
                "delivery_no": f"DLV-{customer}",
                "customer": customer,
                "manifest_no": str(manifest_id),
                "items": _rev1_items(),
            },
        )
    client.post("/license-revisions", json={"license_id": "MIT", "revision": 2})

    pending = client.get("/pending-supplements").json()
    assert {(row["customer"], row["license_id"]) for row in pending} == {
        ("acme", "MIT"),
        ("globex", "MIT"),
    }

    # 只给 acme 补寄，globex 仍然待补。
    r = client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 2},
    )
    assert r.status_code == 201, r.text
    pending = client.get("/pending-supplements").json()
    assert [(row["customer"], row["license_id"]) for row in pending] == [
        ("globex", "MIT")
    ]


# --------------------------------------------------------------------------- 补寄回执


def test_supplement_receipt_cures_pending(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-001",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": _rev1_items(),
        },
    )
    client.post("/license-revisions", json={"license_id": "MIT", "revision": 2})
    assert len(client.get("/pending-supplements").json()) == 1

    r = client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 2},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["updated"] is True
    assert body["delivered_revision"] == 2
    assert client.get("/pending-supplements").json() == []


def test_late_or_duplicate_old_receipt_never_overwrites_newer(client):
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-001",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": _rev1_items(),
        },
    )
    client.post("/license-revisions", json={"license_id": "MIT", "revision": 2})
    # 补寄最新版，待补清空、已送达版本=2。
    r = client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 2},
    )
    assert r.json()["updated"] is True
    assert client.get("/pending-supplements").json() == []

    # 迟到的旧回执（rev1）：留痕但 updated=False，已送达版本保持 2，待补仍为空。
    r = client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 1},
    )
    assert r.status_code == 201, r.text
    assert r.json()["updated"] is False
    assert r.json()["delivered_revision"] == 2
    assert client.get("/pending-supplements").json() == []

    # 重报 rev2 回执：不新增流水，返回原回执，同样不改变已送达版本。
    r = client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 2},
    )
    assert r.status_code == 201
    body = r.json()
    assert body["updated"] is False
    assert body["delivered_revision"] == 2

    receipts = client.get(
        "/supplement-receipts",
        params={"customer": "acme", "license_id": "MIT"},
    ).json()
    # 只有 rev2 与迟到 rev1 两条流水，重报没有产生第三条。
    assert [receipt["revision"] for receipt in receipts] == [2, 1]
    assert all(receipt["delivered_revision"] == 2 for receipt in receipts)


def test_supplement_receipt_unregistered_revision_rejected(client):
    r = client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 9},
    )
    assert r.status_code == 400
    assert r.json()["detail"]["reason"] == "revision_not_registered"
    assert client.get("/supplement-receipts").json() == []


# --------------------------------------------------------------------------- 并发一致性


def test_concurrent_delivery_erratum_receipt_keeps_consistent_state(tmp_path, client):
    db_file = os.environ["APP_DB_PATH"]
    manifest_id = _seed_manifest(client)
    _register_rev1(client)

    # 换一个带较长 busy timeout 的引擎，避免 SQLite 写锁竞争报 locked。
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import database
    from app.database import Base
    from fastapi.testclient import TestClient

    database.engine.dispose()
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
        future=True,
    )
    database.engine = engine
    database.SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, future=True
    )
    Base.metadata.create_all(bind=engine)

    errors = []

    def make_client():
        return TestClient(client.app)

    # 阶段一：5 笔交付并发提交，同时有只读待补查询穿插。
    barrier = threading.Barrier(7)

    def deliver(no):
        barrier.wait()
        r = make_client().post(
            "/deliveries",
            json={
                "delivery_no": no,
                "customer": "acme",
                "manifest_no": str(manifest_id),
                "items": _rev1_items(),
            },
        )
        if r.status_code != 201:
            errors.append((no, r.status_code, r.text))

    def query_pending():
        barrier.wait()
        r = make_client().get("/pending-supplements")
        if r.status_code != 200:
            errors.append(("query", r.status_code, r.text))

    threads = [threading.Thread(target=deliver, args=(f"DLV-{i}",)) for i in range(5)]
    threads += [threading.Thread(target=query_pending) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [], errors
    assert len(client.get("/deliveries").json()) == 5

    # 阶段二：勘误到 rev2 后，并发“补寄 + 重报旧回执 + 重复补寄 + 待补查询”。
    r = client.post("/license-revisions", json={"license_id": "MIT", "revision": 2})
    assert r.status_code == 201, r.text
    pending = client.get("/pending-supplements").json()
    assert len(pending) == 1
    assert sorted(pending[0]["delivery_nos"]) == [f"DLV-{i}" for i in range(5)]

    barrier2 = threading.Barrier(4)

    def receipt(rev, ok_statuses):
        barrier2.wait()
        r = make_client().post(
            "/supplement-receipts",
            json={"customer": "acme", "license_id": "MIT", "revision": rev},
        )
        if r.status_code not in ok_statuses:
            errors.append((f"receipt{rev}", r.status_code, r.text))

    def query_pending2():
        barrier2.wait()
        r = make_client().get("/pending-supplements")
        if r.status_code != 200:
            errors.append(("query2", r.status_code, r.text))

    threads = [
        threading.Thread(target=receipt, args=(2, (201,))),   # 有效补寄
        threading.Thread(target=receipt, args=(1, (201,))),   # 迟到旧回执
        threading.Thread(target=receipt, args=(2, (201,))),   # 重报
        threading.Thread(target=query_pending2),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [], errors

    # 最终不变量：已送达版本为 2，待补为空；回执流水只有 rev2/rev1 两条。
    assert client.get("/pending-supplements").json() == []
    receipts = client.get(
        "/supplement-receipts",
        params={"customer": "acme", "license_id": "MIT"},
    ).json()
    assert sorted(receipt["revision"] for receipt in receipts) == [1, 2]

    # 再勘误 rev3：全部 5 笔随附 rev1 的交付一致地进入待补，已送达仍停在 2。
    r = client.post("/license-revisions", json={"license_id": "MIT", "revision": 3})
    assert r.status_code == 201, r.text
    pending = client.get("/pending-supplements").json()
    assert len(pending) == 1
    row = pending[0]
    assert row["latest_revision"] == 3
    assert row["delivered_revision"] == 2
    assert sorted(row["delivery_nos"]) == [f"DLV-{i}" for i in range(5)]

    engine.dispose()


# --------------------------------------------------------------------------- 重启持久化


def test_notice_state_survives_restart(tmp_path, client):
    db_file = os.environ["APP_DB_PATH"]
    manifest_id = _seed_manifest(client)
    _register_rev1(client)
    client.post(
        "/deliveries",
        json={
            "delivery_no": "DLV-001",
            "customer": "acme",
            "manifest_no": str(manifest_id),
            "items": _rev1_items(),
        },
    )
    client.post("/license-revisions", json={"license_id": "MIT", "revision": 2})
    client.post(
        "/supplement-receipts",
        json={"customer": "acme", "license_id": "MIT", "revision": 2},
    )
    assert client.get("/pending-supplements").json() == []

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import database
    from app.database import Base
    from app.main import app
    from fastapi.testclient import TestClient

    database.engine.dispose()
    restart_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    database.engine = restart_engine
    database.SessionLocal = sessionmaker(
        bind=restart_engine, autoflush=False, autocommit=False, future=True
    )
    Base.metadata.create_all(bind=restart_engine)

    with TestClient(app) as new_client:
        # 修订登记、交付、回执、待补结果全部可查且一致。
        assert len(new_client.get("/license-revisions").json()) == 4
        deliveries = new_client.get("/deliveries").json()
        assert len(deliveries) == 1 and deliveries[0]["delivery_no"] == "DLV-001"
        receipts = new_client.get("/supplement-receipts").json()
        assert [(r["license_id"], r["revision"]) for r in receipts] == [("MIT", 2)]
        assert new_client.get("/pending-supplements").json() == []

        # 重启后再登记 rev3，待补立即恢复可见，证明状态连续。
        r = new_client.post(
            "/license-revisions", json={"license_id": "MIT", "revision": 3}
        )
        assert r.status_code == 201
        pending = new_client.get("/pending-supplements").json()
        assert len(pending) == 1
        assert pending[0]["delivery_nos"] == ["DLV-001"]
        assert pending[0]["delivered_revision"] == 2

    restart_engine.dispose()
