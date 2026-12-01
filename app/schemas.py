"""请求/响应 Pydantic 模型。"""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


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
