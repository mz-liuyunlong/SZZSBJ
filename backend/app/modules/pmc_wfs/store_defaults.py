"""WFS 店铺设置：读 / 存建货件默认值（Rocky 2026-11-04 合成一处；2026-12-08 做成设置页）。

取值顺序（``resolve_defaults``，待创建货件建单时也用它）：
本店铺那一行 → 同来源账号的「全部店铺通用」行 → 系统默认值（``SYSTEM_DEFAULTS``）。

只写本系统的两张表，不调领星、不调 Walmart。写入先过国内仓同一道数据库写入保护
（``require_writable_database``），每次保存都在 ``evt_wfs_settings_changes`` 留一条记录。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.api import ApiError, ErrorCode
from app.modules.data_pages.models import LingxingStoreDimension as Store
from app.modules.pmc_domestic.packing_service import require_writable_database
from app.modules.pmc_domestic.packing_users import user_names
from app.modules.pmc_wfs.store_defaults_models import (
    COMMON_STORE,
    SYSTEM_DEFAULTS,
    WfsSettingsChange,
    WfsStoreCreationDefaults,
)

VALUE_KEYS = (
    "transport",
    "ship_date_offset",
    "pallet_boxes",
    "mixed_boxes",
    "carrier_opt",
    "its",
    "return_address",
)
DEFAULT_REASONS = {True: "设置全部店铺通用的建货件默认值", False: "按店铺设置建货件默认值"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReturnAddress(Strict):
    address_line1: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    state_code: str = Field(pattern=r"^[A-Z]{2}$")
    postal_code: str = Field(pattern=r"^\d{5}(-\d{4})?$")
    country_code: Literal["US"] = "US"

    @field_validator("address_line1", "city")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("address must not be blank")
        return value.strip()


class StoreDefaultsRow(Strict):
    store_id: str
    store_name: str | None
    source_account_ref: str
    transport: str
    ship_date_offset: int
    pallet_boxes: int
    mixed_boxes: int
    carrier_opt: str
    its: bool
    return_address: ReturnAddress | None = None
    # store = 本店铺单独设置；common = 沿用 / 就是「全部店铺通用」；default = 系统默认值
    level: Literal["store", "common", "default"]
    updated_by: str | None = None
    # 最后修改人的姓名（Rocky 2026-11-05：显示姓名，不显示账号编号）
    updated_by_name: str | None = None
    updated_at: datetime | None = None


class StoreDefaultsList(Strict):
    # 「全部店铺通用」：每个来源账号一行（store_id = "*"），页面排在第一行。
    common: list[StoreDefaultsRow] = Field(default_factory=list)
    items: list[StoreDefaultsRow]
    can_manage: bool = False


class StoreDefaultsUpdate(Strict):
    transport: Literal["LTL", "SMALL_PARCEL", "FTL"]
    ship_date_offset: int = Field(ge=0, le=120)
    pallet_boxes: int = Field(ge=1, le=100)
    mixed_boxes: int = Field(ge=0, le=1000)
    carrier_opt: Literal["own", "wm"]
    its: bool = False
    return_address: ReturnAddress | None = None
    reason: str = Field(default="", max_length=500)
    # 只用于「全部店铺通用」（store_id = "*"）：能看到多个来源账号时指明是哪一个。
    source_account_ref: str | None = Field(default=None, max_length=128)


def _values(row: WfsStoreCreationDefaults) -> dict[str, Any]:
    return {key: getattr(row, key) for key in VALUE_KEYS}


def resolve_defaults(session, account: str, store_id: str | None = None) -> dict[str, Any]:
    """本店铺 → 全部店铺通用 → 系统默认值。返回值带 ``level`` 说明取自哪一层。"""
    for key, level in ((store_id, "store"), (COMMON_STORE, "common")):
        if not key:
            continue
        row = session.get(WfsStoreCreationDefaults, (account, key))
        if row is not None:
            return {**_values(row), "level": level}
    return {**SYSTEM_DEFAULTS, "level": "default"}


class StoreDefaultsService:
    def __init__(self, session, accounts: frozenset[str], stores: frozenset[str] | None):
        self.s, self.accounts, self.stores = session, accounts, stores

    def _stores(self) -> dict[str, tuple[str, str | None]]:
        """店铺 ID → (来源账号, 店铺名)，只含当前账号能看的来源账号和店铺。"""
        name = func.nullif(func.trim(Store.store_name), "")
        stmt = (
            select(Store.store_id, func.max(Store.source_account_ref), func.max(name))
            .where(Store.source_account_ref.in_(self.accounts), func.trim(Store.store_id) != "")
            .group_by(Store.store_id)
            .order_by(Store.store_id)
        )
        if self.stores is not None:
            stmt = stmt.where(Store.store_id.in_(self.stores))
        return {sid: (account, label) for sid, account, label in self.s.execute(stmt).all()}

    def _row(self, account, store_id, store_name, saved, names) -> StoreDefaultsRow:
        values = resolve_defaults(self.s, account, None if store_id == COMMON_STORE else store_id)
        row = saved.get((account, store_id))
        return StoreDefaultsRow(
            store_id=store_id,
            store_name=store_name,
            source_account_ref=account,
            **values,
            updated_by=row.updated_by if row else None,
            updated_by_name=names.get(row.updated_by, row.updated_by) if row else None,
            updated_at=row.updated_at if row else None,
        )

    def list(self, can_manage: bool = False) -> StoreDefaultsList:
        saved = {
            (r.source_account_ref, r.store_id): r
            for r in self.s.scalars(
                select(WfsStoreCreationDefaults).where(
                    WfsStoreCreationDefaults.source_account_ref.in_(self.accounts)
                )
            )
        }
        names = user_names(self.s, (r.updated_by for r in saved.values()))
        stores = self._stores()
        accounts = sorted({account for account, _ in stores.values()} or self.accounts)
        common = [self._row(a, COMMON_STORE, "全部店铺通用", saved, names) for a in accounts]
        items = [self._row(a, sid, label, saved, names) for sid, (a, label) in stores.items()]
        return StoreDefaultsList(common=common, items=items, can_manage=can_manage)

    def update(self, store_id: str, cmd: StoreDefaultsUpdate, actor: str) -> StoreDefaultsRow:
        require_writable_database(self.s)
        if store_id == COMMON_STORE:
            account = self._common_account(cmd.source_account_ref)
        else:
            stores = self._stores()
            if store_id not in stores:
                raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
            account, _ = stores[store_id]
        values = cmd.model_dump(mode="json", exclude={"reason", "source_account_ref"})
        row = self.s.get(WfsStoreCreationDefaults, (account, store_id))
        before = None
        if row is None:
            self.s.add(
                WfsStoreCreationDefaults(
                    source_account_ref=account, store_id=store_id, updated_by=actor, **values
                )
            )
        else:
            before = {key: getattr(row, key) for key in values}
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_by, row.updated_at = actor, datetime.now(UTC)
        self.s.add(
            WfsSettingsChange(
                entity="creation_defaults",
                entity_key=f"{account}:{store_id}"[:128],
                before_json=before,
                after_json=values,
                reason=cmd.reason.strip() or DEFAULT_REASONS[store_id == COMMON_STORE],
                actor=actor,
            )
        )
        try:
            self.s.commit()
        except IntegrityError:
            # 两个人同时第一次保存同一家店：后到的那次让他刷新再改。
            self.s.rollback()
            raise ApiError(
                code=ErrorCode.INVALID_REQUEST, status_code=409, details={"reason": "CHANGED"}
            ) from None
        listed = self.list()
        if store_id == COMMON_STORE:
            return next(r for r in listed.common if r.source_account_ref == account)
        return next(r for r in listed.items if r.store_id == store_id)

    def _common_account(self, requested: str | None) -> str:
        """「全部店铺通用」属于一个来源账号：只有一个时自动用它，多个时要指明。"""
        accounts = sorted(self.accounts)
        if requested:
            if requested not in accounts:
                raise ApiError(code=ErrorCode.DATA_SCOPE_DENIED, status_code=403)
            return requested
        if len(accounts) != 1:
            raise ApiError(
                code=ErrorCode.INVALID_REQUEST,
                status_code=409,
                message="当前账号能看到多个来源账号，请指明「全部店铺通用」属于哪一个",
                details={"reason": "ACCOUNT_REQUIRED"},
            )
        return accounts[0]
