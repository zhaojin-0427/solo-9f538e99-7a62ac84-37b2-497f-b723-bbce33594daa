"""告知正文勘误、交付登记与补寄管理路由。

业务模型：

* 许可证告知正文按“许可证 + 递增修订号”登记，勘误即登记新修订号；
* 交付登记引用本系统已签发的合规清单，清单实际选用的每种许可都必须给出
  随包附上的修订号，缺项、多填、重号或修订号未登记一律整单拒绝（不写任何数据）；
* 客户对某许可的“已送达版本”= 该客户全部交付单与全部补寄回执中该许可
  修订号的最大值；客户只要在任一笔交付或补寄中收到最新正文，即视为补齐
  该许可在该客户的全部历史交付；
* 补寄回执为只追加流水，迟到或重报的旧回执只留痕，永远无法冲掉已送达的新版；
* 待补结果在单个事务内一次读出，对应同一已提交状态；全部数据落盘 SQLite，
  重启后仍可查。
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    Delivery,
    DeliveryItem,
    LicenseRevision,
    Manifest,
    SupplementReceipt,
)
from app.schemas import (
    DeliveryCreate,
    DeliveryItemOut,
    DeliveryOut,
    LicenseRevisionCreate,
    LicenseRevisionOut,
    PendingSupplementOut,
    SupplementReceiptCreate,
    SupplementReceiptOut,
)

router = APIRouter()


# --------------------------------------------------------------------------- 辅助函数


def _registered_revision_map(db: Session) -> dict[tuple[str, int], LicenseRevision]:
    rows = db.scalars(select(LicenseRevision)).all()
    return {(row.license_id, row.revision): row for row in rows}


def _latest_revisions(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(
            LicenseRevision.license_id,
            func.max(LicenseRevision.revision),
        ).group_by(LicenseRevision.license_id)
    ).all()
    return {license_id: revision for license_id, revision in rows}


def _manifest_license_ids(manifest: Manifest) -> set[str]:
    """清单实际选用的全部许可证（取自试算结果中各组件的 selected_licenses）。"""
    ids: set[str] = set()
    for component in manifest.content.get("components", []):
        ids.update(component.get("selected_licenses", []))
    return ids


def _delivered_map(db: Session) -> dict[tuple[str, str], int]:
    """每个 (客户, 许可证) 已送达的最高修订号。

    取交付单随附版本与补寄回执版本的最大值；两者都不存在的键不在字典中。
    """

    delivered: dict[tuple[str, str], int] = {}

    delivery_rows = db.execute(
        select(Delivery.customer, DeliveryItem.license_id, func.max(DeliveryItem.revision))
        .join(DeliveryItem, DeliveryItem.delivery_id == Delivery.id)
        .group_by(Delivery.customer, DeliveryItem.license_id)
    ).all()
    for customer, license_id, revision in delivery_rows:
        delivered[(customer, license_id)] = revision

    receipt_rows = db.execute(
        select(
            SupplementReceipt.customer,
            SupplementReceipt.license_id,
            func.max(SupplementReceipt.revision),
        ).group_by(SupplementReceipt.customer, SupplementReceipt.license_id)
    ).all()
    for customer, license_id, revision in receipt_rows:
        delivered[(customer, license_id)] = max(
            revision, delivered.get((customer, license_id), 0)
        )

    return delivered


def _delivery_to_out(delivery: Delivery) -> DeliveryOut:
    return DeliveryOut(
        id=delivery.id,
        delivery_no=delivery.delivery_no,
        customer=delivery.customer,
        manifest_no=delivery.manifest_no,
        items=[
            DeliveryItemOut(license_id=item.license_id, revision=item.revision)
            for item in sorted(delivery.items, key=lambda item: item.license_id)
        ],
        created_at=delivery.created_at,
    )


# --------------------------------------------------------------------------- 正文修订登记


@router.post(
    "/license-revisions",
    response_model=LicenseRevisionOut,
    status_code=status.HTTP_201_CREATED,
)
def register_license_revision(
    payload: LicenseRevisionCreate, db: Session = Depends(get_db)
) -> LicenseRevision:
    latest = db.scalar(
        select(func.max(LicenseRevision.revision)).where(
            LicenseRevision.license_id == payload.license_id
        )
    )
    next_revision = 1 if latest is None else latest + 1
    revision = payload.revision if payload.revision is not None else next_revision

    # 显式给出的修订号必须恰好是该许可证的下一个序号：首登为 1，之后只能 +1，
    # 跳号与回退一律拒绝；缺省时由服务端自动取下一个序号。
    if revision != next_revision:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "reason": "revision_not_incremental",
                "message": (
                    f"许可证 {payload.license_id} 的下一个修订号必须为 {next_revision}"
                ),
                "latest_revision": latest,
                "expected_revision": next_revision,
            },
        )

    row = LicenseRevision(
        license_id=payload.license_id.strip(),
        revision=revision,
        note=payload.note.strip() if payload.note else None,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:  # 并发登记同一修订号，唯一约束兜底。
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"许可证 {payload.license_id} 的修订号 {revision} 已登记",
        ) from exc
    db.refresh(row)
    return row


@router.get("/license-revisions", response_model=List[LicenseRevisionOut])
def list_license_revisions(
    license_id: Optional[str] = None, db: Session = Depends(get_db)
) -> List[LicenseRevision]:
    stmt = select(LicenseRevision).order_by(
        LicenseRevision.license_id, LicenseRevision.revision
    )
    if license_id is not None:
        stmt = stmt.where(LicenseRevision.license_id == license_id)
    return list(db.scalars(stmt).all())


# --------------------------------------------------------------------------- 交付登记


@router.post(
    "/deliveries",
    response_model=DeliveryOut,
    status_code=status.HTTP_201_CREATED,
)
def register_delivery(
    payload: DeliveryCreate, db: Session = Depends(get_db)
) -> Delivery:
    # 清单号引用本系统已签发的合规清单。
    manifest = db.get(Manifest, int(payload.manifest_no)) if payload.manifest_no.isdigit() else None
    if manifest is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"reason": "manifest_not_found", "manifest_no": payload.manifest_no},
        )

    submitted = [(item.license_id.strip(), item.revision) for item in payload.items]
    submitted_licenses = [license_id for license_id, _ in submitted]

    # 同一交付单内许可证不允许重复。
    if len(set(submitted_licenses)) != len(submitted_licenses):
        duplicates = sorted(
            {license_id for license_id in submitted_licenses if submitted_licenses.count(license_id) > 1}
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"reason": "duplicate_license_in_items", "duplicates": duplicates},
        )

    expected = _manifest_license_ids(manifest)
    actual = set(submitted_licenses)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing or extra:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "reason": "items_do_not_match_manifest",
                "message": "随附修订号的许可证集合必须与清单实际选用的许可证完全一致",
                "manifest_licenses": sorted(expected),
                "missing": missing,
                "extra": extra,
            },
        )

    registered = _registered_revision_map(db)
    unregistered = sorted(
        f"{license_id}@{revision}"
        for license_id, revision in submitted
        if (license_id, revision) not in registered
    )
    if unregistered:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "reason": "revision_not_registered",
                "message": "存在未登记的许可证修订号，整单拒绝",
                "unregistered": unregistered,
            },
        )

    delivery = Delivery(
        delivery_no=payload.delivery_no.strip(),
        customer=payload.customer.strip(),
        manifest_no=payload.manifest_no.strip(),
    )
    delivery.items = [
        DeliveryItem(license_id=license_id, revision=revision)
        for license_id, revision in submitted
    ]
    db.add(delivery)
    try:
        db.commit()
    except IntegrityError as exc:  # 交付单号重复。
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"交付单号 {payload.delivery_no} 已登记",
        ) from exc
    db.refresh(delivery)
    return delivery


@router.get("/deliveries", response_model=List[DeliveryOut])
def list_deliveries(
    customer: Optional[str] = None,
    delivery_no: Optional[str] = None,
    db: Session = Depends(get_db),
) -> List[Delivery]:
    stmt = select(Delivery).order_by(Delivery.id)
    if customer is not None:
        stmt = stmt.where(Delivery.customer == customer)
    if delivery_no is not None:
        stmt = stmt.where(Delivery.delivery_no == delivery_no)
    deliveries = list(db.scalars(stmt).all())
    return [_delivery_to_out(delivery) for delivery in deliveries]


@router.get("/deliveries/{delivery_id}", response_model=DeliveryOut)
def get_delivery(delivery_id: int, db: Session = Depends(get_db)) -> Delivery:
    delivery = db.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail=f"交付单 {delivery_id} 不存在")
    return _delivery_to_out(delivery)


# --------------------------------------------------------------------------- 补寄回执


@router.post(
    "/supplement-receipts",
    response_model=SupplementReceiptOut,
    status_code=status.HTTP_201_CREATED,
)
def submit_supplement_receipt(
    payload: SupplementReceiptCreate, db: Session = Depends(get_db)
) -> SupplementReceiptOut:
    license_id = payload.license_id.strip()
    customer = payload.customer.strip()

    registered = _registered_revision_map(db)
    if (license_id, payload.revision) not in registered:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "reason": "revision_not_registered",
                "message": f"许可证 {license_id} 的修订号 {payload.revision} 未登记",
                "unregistered": [f"{license_id}@{payload.revision}"],
            },
        )

    delivered_before = _delivered_map(db).get((customer, license_id), 0)

    receipt = SupplementReceipt(
        customer=customer,
        license_id=license_id,
        revision=payload.revision,
        delivered=True,
    )
    db.add(receipt)
    try:
        db.commit()
    except IntegrityError:
        # 同一（客户、许可证、修订号）回执重报：不新增流水，直接返回现状，
        # updated=False，已送达版本保持不变。
        db.rollback()
        delivered_after = _delivered_map(db).get((customer, license_id), 0)
        existing = db.scalar(
            select(SupplementReceipt)
            .where(
                SupplementReceipt.customer == customer,
                SupplementReceipt.license_id == license_id,
                SupplementReceipt.revision == payload.revision,
            )
            .order_by(SupplementReceipt.id)
        )
        return SupplementReceiptOut(
            id=existing.id,
            customer=customer,
            license_id=license_id,
            revision=payload.revision,
            delivered=True,
            updated=False,
            delivered_revision=delivered_after,
            created_at=existing.created_at,
        )

    db.refresh(receipt)
    delivered_after = max(delivered_before, payload.revision)
    return SupplementReceiptOut(
        id=receipt.id,
        customer=customer,
        license_id=license_id,
        revision=payload.revision,
        delivered=True,
        # 只有回执修订号高于此前已送达版本时才视为有效更新；
        # 迟到的旧回执 updated=False，且不可能把已送达版本冲低。
        updated=payload.revision > delivered_before,
        delivered_revision=delivered_after,
        created_at=receipt.created_at,
    )


@router.get("/supplement-receipts", response_model=List[SupplementReceiptOut])
def list_supplement_receipts(
    customer: Optional[str] = None,
    license_id: Optional[str] = None,
    db: Session = Depends(get_db),
) -> List[SupplementReceiptOut]:
    stmt = select(SupplementReceipt).order_by(SupplementReceipt.id)
    if customer is not None:
        stmt = stmt.where(SupplementReceipt.customer == customer)
    if license_id is not None:
        stmt = stmt.where(SupplementReceipt.license_id == license_id)
    receipts = list(db.scalars(stmt).all())
    delivered = _delivered_map(db)
    return [
        SupplementReceiptOut(
            id=receipt.id,
            customer=receipt.customer,
            license_id=receipt.license_id,
            revision=receipt.revision,
            delivered=receipt.delivered,
            updated=False,  # 列表为流水留痕视角，是否“推高版本”只在提交响应中给出。
            delivered_revision=delivered.get(
                (receipt.customer, receipt.license_id), receipt.revision
            ),
            created_at=receipt.created_at,
        )
        for receipt in receipts
    ]


# --------------------------------------------------------------------------- 待补查询


@router.get("/pending-supplements", response_model=List[PendingSupplementOut])
def list_pending_supplements(
    customer: Optional[str] = None,
    license_id: Optional[str] = None,
    db: Session = Depends(get_db),
) -> List[PendingSupplementOut]:
    # 以下读取全部发生在同一事务/同一会话快照内，
    # 并发的交付、勘误、补寄提交后才可见，结果对应同一已提交状态。
    latest = _latest_revisions(db)
    delivered = _delivered_map(db)

    deliveries = list(db.scalars(select(Delivery).order_by(Delivery.id)).all())
    # (customer, license_id) -> 涉及的交付单号（随附版本落后最新版即涉及）。
    involved: dict[tuple[str, str], list[str]] = {}
    pairs: set[tuple[str, str]] = set()
    for delivery in deliveries:
        if customer is not None and delivery.customer != customer:
            continue
        for item in delivery.items:
            if license_id is not None and item.license_id != license_id:
                continue
            pairs.add((delivery.customer, item.license_id))
            if item.revision < latest.get(item.license_id, item.revision):
                involved.setdefault(
                    (delivery.customer, item.license_id), []
                ).append(delivery.delivery_no)

    results: List[PendingSupplementOut] = []
    for pair_customer, pair_license in sorted(pairs):
        latest_revision = latest.get(pair_license)
        if latest_revision is None:
            # 修订登记被清理等异常情况下无“最新版”概念，跳过。
            continue
        delivered_revision = delivered.get((pair_customer, pair_license), 0)
        if delivered_revision >= latest_revision:
            # 已从某笔交付或补寄收到最新正文：该许可在该客户的全部交付均补齐。
            continue
        results.append(
            PendingSupplementOut(
                customer=pair_customer,
                license_id=pair_license,
                latest_revision=latest_revision,
                delivered_revision=delivered_revision,
                delivery_nos=involved.get((pair_customer, pair_license), []),
            )
        )
    return results
