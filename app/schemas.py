"""请求/响应 Pydantic 模型。"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class ComponentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    spdx_expression: str = Field(min_length=1, description="受限 SPDX 表达式")

    @field_validator("name", "spdx_expression")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class ComponentUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=255)
    spdx_expression: Optional[str] = Field(default=None, min_length=1)

    @field_validator("name", "spdx_expression")
    @classmethod
    def _not_blank(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class ComponentOut(BaseModel):
    id: int
    name: str
    spdx_expression: str
    license_ids: List[str]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class RosterReplace(BaseModel):
    """整体替换某份名单。"""

    license_ids: List[str] = Field(default_factory=list)

    @field_validator("license_ids")
    @classmethod
    def _no_blank_entries(cls, value: List[str]) -> List[str]:
        if any(not item.strip() for item in value):
            raise ValueError("许可证 ID 不能为空字符串或纯空白")
        return value


class RosterAdd(BaseModel):
    """向某份名单追加单个许可证。"""

    license_id: str = Field(min_length=1, max_length=255)

    @field_validator("license_id")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class RosterOut(BaseModel):
    kind: str
    license_ids: List[str]


class TrialComponentOut(BaseModel):
    component_id: int
    name: str
    spdx_expression: str
    selected_licenses: List[str]
    # 不可行组件给出原因，可行组件为空列表。
    blocking_licenses: List[str]


class TrialOut(BaseModel):
    trial_id: int
    feasible: bool
    approved_licenses: List[str]
    denied_licenses: List[str]
    pending_licenses: List[str]
    components: List[TrialComponentOut]
    infeasible_components: List[str]
    created_at: datetime


class IssueResult(BaseModel):
    manifest_id: int
    trial_id: int
    issued: bool
    returned_existing: bool
    content: dict
    issued_at: datetime


class Manifest(BaseModel):
    id: int
    trial_id: int
    content: dict
    issued_at: datetime

    model_config = {"from_attributes": True}


class MessageOut(BaseModel):
    message: str


# --------------------------------------------------------------------------- 正文修订登记


class LicenseRevisionCreate(BaseModel):
    license_id: str = Field(min_length=1, max_length=255)
    # 可缺省：缺省时由服务端按该许可证当前最大修订号 +1 分配。
    revision: Optional[int] = Field(default=None, ge=1)
    note: Optional[str] = Field(default=None, max_length=2000)

    @field_validator("license_id")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class LicenseRevisionOut(BaseModel):
    id: int
    license_id: str
    revision: int
    note: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


# --------------------------------------------------------------------------- 交付登记


class DeliveryItemIn(BaseModel):
    license_id: str = Field(min_length=1, max_length=255)
    revision: int = Field(ge=1)

    @field_validator("license_id")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class DeliveryCreate(BaseModel):
    delivery_no: str = Field(min_length=1, max_length=255)
    customer: str = Field(min_length=1, max_length=255)
    manifest_no: str = Field(min_length=1, max_length=255)
    # 清单实际选用的每种许可随包附上的修订号；缺项、多填、重号或修订号未登记均整单拒绝。
    items: List[DeliveryItemIn] = Field(min_length=1)

    @field_validator("delivery_no", "customer", "manifest_no")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class DeliveryItemOut(BaseModel):
    license_id: str
    revision: int

    model_config = {"from_attributes": True}


class DeliveryOut(BaseModel):
    id: int
    delivery_no: str
    customer: str
    manifest_no: str
    items: List[DeliveryItemOut]
    created_at: datetime

    model_config = {"from_attributes": True}


# --------------------------------------------------------------------------- 补寄回执


class SupplementReceiptCreate(BaseModel):
    customer: str = Field(min_length=1, max_length=255)
    license_id: str = Field(min_length=1, max_length=255)
    revision: int = Field(ge=1)

    @field_validator("customer", "license_id")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能为空字符串或纯空白")
        return value


class SupplementReceiptOut(BaseModel):
    id: int
    customer: str
    license_id: str
    revision: int
    delivered: bool
    # 该回执是否把“已送达最高修订号”推高；迟到/重报的旧回执为 False。
    updated: bool
    delivered_revision: int
    created_at: datetime

    model_config = {"from_attributes": True}


# --------------------------------------------------------------------------- 待补查询


class PendingSupplementOut(BaseModel):
    customer: str
    license_id: str
    # 当前已登记的最新正文修订号。
    latest_revision: int
    # 该客户该许可已送达的最高修订号（交付单或补寄回执，取最大值）。
    delivered_revision: int
    # 随附版本落后、被本次待补涉及的交付单号。
    delivery_nos: List[str]
