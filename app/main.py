"""FastAPI 入口与全部 HTTP 路由。"""

from __future__ import annotations

from typing import List

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import spdx
from app.database import get_db, init_db
from app.models import Component, Manifest, RosterEntry, Trial
from app.notices import router as notices_router
from app.schemas import (
    ComponentCreate,
    ComponentOut,
    ComponentUpdate,
    IssueResult,
    Manifest as ManifestSchema,
    MessageOut,
    RosterAdd,
    RosterOut,
    RosterReplace,
    TrialOut,
)
from app.solver import PackageLicenseLimitError, ensure_within_limit, run_trial

APPROVED = "approved"
DENIED = "denied"
ROSTER_KINDS = (APPROVED, DENIED)

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="第三方许可证合规审批服务",
    description=(
        "录入随包分发组件的受限 SPDX 声明，按审批/禁用名单试算各组件选用的许可、"
        "全包最少待申请许可种类，并在补批后凭原试算签发合规清单。"
        "另支持告知正文修订登记、交付登记、补寄回执与待补查询。"
    ),
    version="1.1.0",
    lifespan=lifespan,
)

app.include_router(notices_router)


# --------------------------------------------------------------------------- 辅助函数


def _roster_ids(db: Session, kind: str) -> List[str]:
    rows = db.scalars(select(RosterEntry).where(RosterEntry.kind == kind)).all()
    return sorted(row.license_id for row in rows)


def _both_rosters(db: Session) -> tuple[set[str], set[str]]:
    return set(_roster_ids(db, APPROVED)), set(_roster_ids(db, DENIED))


def _get_component_or_404(db: Session, component_id: int) -> Component:
    component = db.get(Component, component_id)
    if component is None:
        raise HTTPException(status_code=404, detail=f"组件 {component_id} 不存在")
    return component


def _all_components(db: Session) -> List[Component]:
    return list(db.scalars(select(Component).order_by(Component.id)).all())


def _validate_expression(expression: str) -> None:
    try:
        spdx.parse(expression)
    except spdx.SPDXError as exc:
        raise HTTPException(status_code=400, detail=f"SPDX 表达式非法: {exc}") from exc


def _check_package_limit(db: Session, exclude_id: int | None = None) -> None:
    expressions = [
        c.spdx_expression
        for c in _all_components(db)
        if exclude_id is None or c.id != exclude_id
    ]
    try:
        ensure_within_limit(expressions)
    except PackageLicenseLimitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _trial_to_out(trial: Trial) -> TrialOut:
    result = trial.result
    snapshot = trial.snapshot
    return TrialOut(
        trial_id=trial.id,
        feasible=trial.feasible,
        approved_licenses=snapshot["approved"],
        denied_licenses=snapshot["denied"],
        pending_licenses=result["pending_licenses"],
        components=result["components"],
        infeasible_components=result["infeasible_components"],
        created_at=trial.created_at,
    )


# --------------------------------------------------------------------------- 组件


@app.post("/components", response_model=ComponentOut, status_code=status.HTTP_201_CREATED)
def create_component(payload: ComponentCreate, db: Session = Depends(get_db)) -> Component:
    _validate_expression(payload.spdx_expression)
    ids = sorted(spdx.license_ids(spdx.parse(payload.spdx_expression)))
    component = Component(
        name=payload.name.strip(),
        spdx_expression=payload.spdx_expression,
        license_ids=ids,
    )
    db.add(component)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=f"组件名 {payload.name} 已存在") from exc
    _check_package_limit(db)
    db.commit()
    db.refresh(component)
    return component


@app.get("/components", response_model=List[ComponentOut])
def list_components(db: Session = Depends(get_db)) -> List[Component]:
    return _all_components(db)


@app.get("/components/{component_id}", response_model=ComponentOut)
def get_component(component_id: int, db: Session = Depends(get_db)) -> Component:
    return _get_component_or_404(db, component_id)


@app.put("/components/{component_id}", response_model=ComponentOut)
def update_component(
    component_id: int, payload: ComponentUpdate, db: Session = Depends(get_db)
) -> Component:
    component = _get_component_or_404(db, component_id)
    if payload.name is not None:
        component.name = payload.name.strip()
    if payload.spdx_expression is not None:
        _validate_expression(payload.spdx_expression)
        component.spdx_expression = payload.spdx_expression
        component.license_ids = sorted(
            spdx.license_ids(spdx.parse(payload.spdx_expression))
        )
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="组件名与已有组件冲突") from exc
    _check_package_limit(db, exclude_id=component.id)
    db.commit()
    db.refresh(component)
    return component


@app.delete("/components/{component_id}", response_model=MessageOut)
def delete_component(component_id: int, db: Session = Depends(get_db)) -> MessageOut:
    component = _get_component_or_404(db, component_id)
    db.delete(component)
    db.commit()
    return MessageOut(message=f"组件 {component_id} 已删除")


# --------------------------------------------------------------------------- 名单


@app.get("/rosters/{kind}", response_model=RosterOut)
def get_roster(kind: str, db: Session = Depends(get_db)) -> RosterOut:
    if kind not in ROSTER_KINDS:
        raise HTTPException(status_code=404, detail=f"名单种类必须是 {ROSTER_KINDS} 之一")
    return RosterOut(kind=kind, license_ids=_roster_ids(db, kind))


@app.put("/rosters/{kind}", response_model=RosterOut)
def replace_roster(
    kind: str, payload: RosterReplace, db: Session = Depends(get_db)
) -> RosterOut:
    if kind not in ROSTER_KINDS:
        raise HTTPException(status_code=404, detail=f"名单种类必须是 {ROSTER_KINDS} 之一")
    other = DENIED if kind == APPROVED else APPROVED
    conflicts = sorted(set(payload.license_ids) & set(_roster_ids(db, other)))
    if conflicts:
        raise HTTPException(
            status_code=409,
            detail=f"许可证同时存在于 {kind} 与 {other} 名单: {conflicts}",
        )
    db.execute(RosterEntry.__table__.delete().where(RosterEntry.kind == kind))
    for license_id in dict.fromkeys(payload.license_ids):  # 去重保序
        db.add(RosterEntry(kind=kind, license_id=license_id))
    db.commit()
    return RosterOut(kind=kind, license_ids=_roster_ids(db, kind))


@app.post("/rosters/{kind}/entries", response_model=RosterOut, status_code=status.HTTP_201_CREATED)
def add_roster_entry(
    kind: str, payload: RosterAdd, db: Session = Depends(get_db)
) -> RosterOut:
    if kind not in ROSTER_KINDS:
        raise HTTPException(status_code=404, detail=f"名单种类必须是 {ROSTER_KINDS} 之一")
    other = DENIED if kind == APPROVED else APPROVED
    if payload.license_id in _roster_ids(db, other):
        raise HTTPException(
            status_code=409,
            detail=f"许可证 {payload.license_id} 已在 {other} 名单中，不能同时加入 {kind}",
        )
    if payload.license_id not in _roster_ids(db, kind):
        db.add(RosterEntry(kind=kind, license_id=payload.license_id))
        try:
            db.commit()
        except IntegrityError as exc:  # 并发重复写入
            db.rollback()
            raise HTTPException(status_code=409, detail="名单条目重复") from exc
    return RosterOut(kind=kind, license_ids=_roster_ids(db, kind))


@app.delete("/rosters/{kind}/entries/{license_id}", response_model=RosterOut)
def remove_roster_entry(kind: str, license_id: str, db: Session = Depends(get_db)) -> RosterOut:
    if kind not in ROSTER_KINDS:
        raise HTTPException(status_code=404, detail=f"名单种类必须是 {ROSTER_KINDS} 之一")
    rows = db.scalars(
        select(RosterEntry).where(
            RosterEntry.kind == kind, RosterEntry.license_id == license_id
        )
    ).all()
    if not rows:
        raise HTTPException(status_code=404, detail=f"{kind} 名单中不存在许可证 {license_id}")
    for row in rows:
        db.delete(row)
    db.commit()
    return RosterOut(kind=kind, license_ids=_roster_ids(db, kind))


# --------------------------------------------------------------------------- 试算


@app.post("/trials", response_model=TrialOut, status_code=status.HTTP_201_CREATED)
def create_trial(db: Session = Depends(get_db)) -> TrialOut:
    approved, denied = _both_rosters(db)
    outcome = run_trial(_all_components(db), approved, denied)
    trial = Trial(
        feasible=outcome["feasible"],
        snapshot=outcome["snapshot"],
        result={
            "pending_licenses": outcome["pending_licenses"],
            "components": outcome["components"],
            "infeasible_components": outcome["infeasible_components"],
        },
    )
    db.add(trial)
    db.commit()
    db.refresh(trial)
    return _trial_to_out(trial)


@app.get("/trials", response_model=List[TrialOut])
def list_trials(db: Session = Depends(get_db)) -> List[TrialOut]:
    trials = db.scalars(select(Trial).order_by(Trial.id)).all()
    return [_trial_to_out(t) for t in trials]


@app.get("/trials/{trial_id}", response_model=TrialOut)
def get_trial(trial_id: int, db: Session = Depends(get_db)) -> TrialOut:
    trial = db.get(Trial, trial_id)
    if trial is None:
        raise HTTPException(status_code=404, detail=f"试算 {trial_id} 不存在")
    return _trial_to_out(trial)


# --------------------------------------------------------------------------- 签发


@app.post("/trials/{trial_id}/issue", response_model=IssueResult)
def issue_manifest(trial_id: int, db: Session = Depends(get_db)) -> IssueResult:
    trial = db.get(Trial, trial_id)
    if trial is None:
        raise HTTPException(status_code=404, detail=f"试算 {trial_id} 不存在")

    # 幂等：同一试算重复签发只返回原单。
    existing = db.scalar(select(Manifest).where(Manifest.trial_id == trial_id))
    if existing is not None:
        return IssueResult(
            manifest_id=existing.id,
            trial_id=trial_id,
            issued=False,
            returned_existing=True,
            content=existing.content,
            issued_at=existing.issued_at,
        )

    snapshot = trial.snapshot
    result = trial.result

    # 条件一：试算本身必须有合规选项。
    if not trial.feasible:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "trial_infeasible",
                "message": "试算存在无合规选项的组件，不能签发",
                "infeasible_components": result["infeasible_components"],
            },
        )

    # 条件二：组件及其声明须与试算快照完全一致。
    current = {c.id: c for c in _all_components(db)}
    snapshot_components = snapshot["components"]
    if sorted(current.keys()) != sorted(item["component_id"] for item in snapshot_components):
        raise HTTPException(
            status_code=409,
            detail={"reason": "components_changed", "message": "组件集合与试算快照不一致"},
        )
    for item in snapshot_components:
        component = current[item["component_id"]]
        if component.name != item["name"] or component.spdx_expression != item["spdx_expression"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "reason": "components_changed",
                    "message": f"组件 {item['component_id']} 的名称或声明与试算快照不一致",
                },
            )

    # 条件三：原选许可须全部已批且未禁用。
    approved, denied = _both_rosters(db)
    selected_all = {
        lic
        for item in result["components"]
        for lic in item["selected_licenses"]
    }
    not_approved = sorted(selected_all - approved)
    still_denied = sorted(selected_all & denied)
    if not_approved or still_denied:
        raise HTTPException(
            status_code=409,
            detail={
                "reason": "license_status_invalid",
                "message": "原选许可未全部已批且未禁用，拒签",
                "not_approved": not_approved,
                "denied": still_denied,
            },
        )

    content = {
        "trial_id": trial_id,
        "feasible": True,
        "approved_licenses": snapshot["approved"],
        "denied_licenses": snapshot["denied"],
        "pending_licenses": result["pending_licenses"],
        "components": result["components"],
    }
    manifest = Manifest(trial_id=trial_id, content=content)
    db.add(manifest)
    try:
        db.commit()
    except IntegrityError:  # 并发下唯一约束兜底，仍返回原单。
        db.rollback()
        existing = db.scalar(select(Manifest).where(Manifest.trial_id == trial_id))
        return IssueResult(
            manifest_id=existing.id,
            trial_id=trial_id,
            issued=False,
            returned_existing=True,
            content=existing.content,
            issued_at=existing.issued_at,
        )
    db.refresh(manifest)
    return IssueResult(
        manifest_id=manifest.id,
        trial_id=trial_id,
        issued=True,
        returned_existing=False,
        content=manifest.content,
        issued_at=manifest.issued_at,
    )


@app.get("/manifests", response_model=List[ManifestSchema])
def list_manifests(db: Session = Depends(get_db)) -> List[Manifest]:
    return list(db.scalars(select(Manifest).order_by(Manifest.id)).all())


@app.get("/manifests/{manifest_id}", response_model=ManifestSchema)
def get_manifest(manifest_id: int, db: Session = Depends(get_db)) -> Manifest:
    manifest = db.get(Manifest, manifest_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail=f"清单 {manifest_id} 不存在")
    return manifest


@app.get("/health", response_model=MessageOut)
def health() -> MessageOut:
    return MessageOut(message="ok")
