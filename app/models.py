"""ORM 模型：组件声明、审批/禁用名单、试算与已签发清单。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Component(Base):
    __tablename__ = "components"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    spdx_expression: Mapped[str] = mapped_column(Text, nullable=False)
    # 缓存表达式中出现的许可证 ID，便于“全包最多 12 种许可”的校验。
    license_ids: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class RosterEntry(Base):
    """审批名单（kind='approved'）与禁用名单（kind='denied'）。"""

    __tablename__ = "roster_entries"
    __table_args__ = (UniqueConstraint("kind", "license_id", name="uq_roster_kind_license"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    license_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Trial(Base):
    """合规试算：记录当时的名单快照与选许可结果。"""

    __tablename__ = "trials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    feasible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # 试算时刻的完整快照，签发时据此核对，名单后续变化不影响历史试算。
    snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Manifest(Base):
    """已签发的合规清单；同一试算至多签发一次（幂等）。"""

    __tablename__ = "manifests"
    __table_args__ = (UniqueConstraint("trial_id", name="uq_manifest_trial"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trial_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    content: Mapped[dict] = mapped_column(JSON, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class LicenseRevision(Base):
    """许可证告知正文的登记修订号；同一许可证按递增序号登记（勘误即新修订号）。"""

    __tablename__ = "license_revisions"
    __table_args__ = (
        UniqueConstraint("license_id", "revision", name="uq_license_revision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    license_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class Delivery(Base):
    """交付登记：交付单号、客户与已签发清单号，以及随包附上的各许可正文修订号。"""

    __tablename__ = "deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    delivery_no: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    customer: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    manifest_no: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    items: Mapped[list["DeliveryItem"]] = relationship(
        back_populates="delivery",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class DeliveryItem(Base):
    """交付单中某一许可证随包附上的正文修订号。"""

    __tablename__ = "delivery_items"
    __table_args__ = (
        UniqueConstraint("delivery_id", "license_id", name="uq_delivery_item_license"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    delivery_id: Mapped[int] = mapped_column(
        ForeignKey("deliveries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    license_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)

    delivery: Mapped[Delivery] = relationship(back_populates="items")


class SupplementReceipt(Base):
    """补寄回执流水（只追加）。

    迟到或重报的旧回执只留痕，不改写“已送达最高修订号”；后者由交付单与
    全部回执按 (客户, 许可证) 取最大值得到，因此旧回执永远无法冲掉新版。
    """

    __tablename__ = "supplement_receipts"
    __table_args__ = (
        UniqueConstraint(
            "customer", "license_id", "revision", name="uq_receipt_customer_license_rev"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    license_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    delivered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
