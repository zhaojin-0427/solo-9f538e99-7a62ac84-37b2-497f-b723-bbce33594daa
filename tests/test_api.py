"""端到端 API 流程测试。"""

from __future__ import annotations

import os


# --------------------------------------------------------------------------- 组件与表达式


def test_component_crud_and_invalid_expression(client):
    r = client.post("/components", json={"name": "lib-a", "spdx_expression": "MIT OR Apache-2.0"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["license_ids"] == ["Apache-2.0", "MIT"]

    r = client.post("/components", json={"name": "bad", "spdx_expression": "MIT WITH X"})
    assert r.status_code == 400

    r = client.post("/components", json={"name": "bad2", "spdx_expression": "MIT AND"})
    assert r.status_code == 400

    r = client.put(f"/components/{cid}", json={"spdx_expression": "MIT AND BSD-3-Clause"})
    assert r.status_code == 200
    assert r.json()["license_ids"] == ["BSD-3-Clause", "MIT"]

    r = client.post("/components", json={"name": "lib-a", "spdx_expression": "ISC"})
    assert r.status_code == 409

    r = client.delete(f"/components/{cid}")
    assert r.status_code == 200
    assert client.get(f"/components/{cid}").status_code == 404


def test_package_limit_12_distinct_licenses(client):
    for i in range(12):
        r = client.post("/components", json={"name": f"lib-{i}", "spdx_expression": f"LIC-{i}"})
        assert r.status_code == 201, r.text
    r = client.post("/components", json={"name": "lib-12", "spdx_expression": "LIC-12"})
    assert r.status_code == 400
    assert "12" in r.json()["detail"]

    # 不同组件复用同一许可不超限。
    r = client.post("/components", json={"name": "dup", "spdx_expression": "LIC-0 AND LIC-1"})
    assert r.status_code == 201


# --------------------------------------------------------------------------- 名单


def test_roster_replace_add_remove_and_conflict(client):
    r = client.put("/rosters/approved", json={"license_ids": ["MIT", "Apache-2.0"]})
    assert r.status_code == 200
    assert r.json()["license_ids"] == ["Apache-2.0", "MIT"]

    r = client.put("/rosters/denied", json={"license_ids": ["MIT"]})
    assert r.status_code == 409  # 与 approved 冲突

    r = client.post("/rosters/denied/entries", json={"license_id": "GPL-3.0-only"})
    assert r.status_code == 201

    r = client.post("/rosters/approved/entries", json={"license_id": "GPL-3.0-only"})
    assert r.status_code == 409

    r = client.delete("/rosters/denied/entries/GPL-3.0-only")
    assert r.status_code == 200
    assert r.json()["license_ids"] == []

    r = client.delete("/rosters/denied/entries/MISSING")
    assert r.status_code == 404

    assert client.get("/rosters/unknown").status_code == 404


# --------------------------------------------------------------------------- 试算与签发主流程


def _seed_components(client):
    client.post("/components", json={"name": "alpha", "spdx_expression": "MIT OR GPL-3.0-only"})
    client.post("/components", json={"name": "beta", "spdx_expression": "Apache-2.0 AND (MIT OR ISC)"})
    client.post("/components", json={"name": "gamma", "spdx_expression": "BSD-3-Clause"})


def test_trial_pending_then_approve_then_issue_and_idempotent(client):
    _seed_components(client)

    r = client.post("/trials")
    assert r.status_code == 201, r.text
    trial = r.json()
    assert trial["feasible"] is True
    # 无任何审批时：alpha 选 MIT；beta 需要 Apache-2.0 + MIT；gamma 需要 BSD-3-Clause。
    assert trial["pending_licenses"] == ["Apache-2.0", "BSD-3-Clause", "MIT"]
    alpha = next(c for c in trial["components"] if c["name"] == "alpha")
    assert alpha["selected_licenses"] == ["MIT"]
    trial_id = trial["trial_id"]

    # 未补批前拒签。
    r = client.post(f"/trials/{trial_id}/issue")
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "license_status_invalid"
    assert sorted(r.json()["detail"]["not_approved"]) == ["Apache-2.0", "BSD-3-Clause", "MIT"]

    # 按试算结果补批（原试算保持不变）。
    client.put(
        "/rosters/approved",
        json={"license_ids": ["MIT", "Apache-2.0", "BSD-3-Clause"]},
    )

    r = client.get(f"/trials/{trial_id}")
    assert r.json()["pending_licenses"] == ["Apache-2.0", "BSD-3-Clause", "MIT"]

    r = client.post(f"/trials/{trial_id}/issue")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["issued"] is True
    assert body["returned_existing"] is False
    manifest_id = body["manifest_id"]

    # 重报同一试算：只返回原单。
    r2 = client.post(f"/trials/{trial_id}/issue")
    assert r2.status_code == 200
    assert r2.json()["issued"] is False
    assert r2.json()["returned_existing"] is True
    assert r2.json()["manifest_id"] == manifest_id
    assert r2.json()["content"] == body["content"]

    # 清单可查。
    r = client.get(f"/manifests/{manifest_id}")
    assert r.status_code == 200
    assert r.json()["trial_id"] == trial_id
    assert len(client.get("/manifests").json()) == 1


def test_denied_license_blocks_and_infeasible_report(client):
    _seed_components(client)
    client.put("/rosters/denied", json={"license_ids": ["MIT", "ISC"]})

    r = client.post("/trials")
    trial = r.json()
    assert trial["feasible"] is False
    # alpha 可绕行到 GPL-3.0-only；beta 中 (MIT OR ISC) 两个选项全被禁用，故仅 beta 无解。
    assert trial["infeasible_components"] == ["beta"]
    beta = next(c for c in trial["components"] if c["name"] == "beta")
    assert set(beta["blocking_licenses"]) == {"ISC", "MIT"}
    assert beta["selected_licenses"] == []
    alpha = next(c for c in trial["components"] if c["name"] == "alpha")
    assert alpha["selected_licenses"] == ["GPL-3.0-only"]

    # 不可行试算直接拒签。
    r = client.post(f"/trials/{trial['trial_id']}/issue")
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "trial_infeasible"

    # 解禁后重新试算即可恢复。
    client.delete("/rosters/denied/entries/MIT")
    trial2 = client.post("/trials").json()
    assert trial2["feasible"] is True
    beta = next(c for c in trial2["components"] if c["name"] == "beta")
    assert beta["selected_licenses"] == ["Apache-2.0", "MIT"]
    alpha = next(c for c in trial2["components"] if c["name"] == "alpha")
    assert alpha["selected_licenses"] == ["MIT"]


def test_denied_approval_combination_rejects_issue(client):
    _seed_components(client)
    trial = client.post("/trials").json()
    # 先审批全部原选许可，再把 MIT 移入禁用名单（同一许可不能同时在两份名单），
    # 此时原选许可既未全部已批、又含禁用项，仍须拒签。
    client.put("/rosters/approved", json={"license_ids": ["Apache-2.0", "BSD-3-Clause"]})
    client.put("/rosters/denied", json={"license_ids": ["MIT"]})
    r = client.post(f"/trials/{trial['trial_id']}/issue")
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["reason"] == "license_status_invalid"
    assert detail["denied"] == ["MIT"]
    assert detail["not_approved"] == ["MIT"]


def test_component_change_after_trial_rejects_issue(client):
    _seed_components(client)
    trial = client.post("/trials").json()
    client.put("/rosters/approved", json={"license_ids": ["MIT", "Apache-2.0", "BSD-3-Clause"]})

    # 修改组件声明，与试算快照不一致 -> 拒签。
    cid = next(c["component_id"] for c in trial["components"] if c["name"] == "gamma")
    r = client.put(f"/components/{cid}", json={"spdx_expression": "ISC"})
    assert r.status_code == 200

    r = client.post(f"/trials/{trial['trial_id']}/issue")
    assert r.status_code == 409
    assert r.json()["detail"]["reason"] == "components_changed"

    # 删除组件同样拒签。
    client.delete(f"/components/{cid}")
    r = client.post(f"/trials/{trial['trial_id']}/issue")
    assert r.status_code == 409


def test_trial_not_found_and_manifest_not_found(client):
    assert client.post("/trials/999/issue").status_code == 404
    assert client.get("/trials/999").status_code == 404
    assert client.get("/manifests/999").status_code == 404


# --------------------------------------------------------------------------- 持久化（重启可查）


def test_manifests_survive_restart(tmp_path, client):
    db_file = os.environ["APP_DB_PATH"]
    _seed_components(client)
    trial = client.post("/trials").json()
    client.put("/rosters/approved", json={"license_ids": ["MIT", "Apache-2.0", "BSD-3-Clause"]})
    issued = client.post(f"/trials/{trial['trial_id']}/issue").json()
    manifest_id = issued["manifest_id"]
    assert os.path.exists(db_file)

    # 模拟进程重启：新建指向同一 SQLite 文件的引擎与会话工厂。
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
    # 表已存在，create_all 不会破坏既有数据。
    Base.metadata.create_all(bind=restart_engine)

    with TestClient(app) as new_client:
        r = new_client.get(f"/manifests/{manifest_id}")
        assert r.status_code == 200
        assert r.json()["content"]["components"] == issued["content"]["components"]
        # 重启后重报同一试算仍返回原单。
        r = new_client.post(f"/trials/{trial['trial_id']}/issue")
        assert r.json()["returned_existing"] is True
        assert r.json()["manifest_id"] == manifest_id
        # 历史试算同样可查。
        r = new_client.get(f"/trials/{trial['trial_id']}")
        assert r.status_code == 200
        assert r.json()["trial_id"] == trial["trial_id"]

    restart_engine.dispose()
