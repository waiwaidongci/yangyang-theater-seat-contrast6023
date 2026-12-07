"""走台误停额度与前后区配对检验的请求契约。

规范字段与既有观测契约一致（``decay_s`` / ``clarity_db`` / ``seat_zone``）。
为了让交接脚本、两班并发客户端和不同叫法都能接入，入参对常见别名做归一化，
但取值范围与严格的数值校验仍由领域层统一执行。
"""
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.walkthrough import (
    APPROVED_MODEL_VERSION,
    DEFAULT_ALPHA_BUDGET,
    DEFAULT_TEST_ALPHA,
    NIGHT_FALSE_STOP_CAP,
)


def _alias(data: dict[str, Any], canonical: str, *aliases: str) -> None:
    """把首个出现的别名值搬到规范字段（规范字段优先）。"""
    if data.get(canonical) is not None:
        return
    for alias in aliases:
        if data.get(alias) is not None:
            data[canonical] = data[alias]
            return


class SessionCreate(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(default="", max_length=120)
    alpha_budget: float = Field(default=DEFAULT_ALPHA_BUDGET, gt=0, le=NIGHT_FALSE_STOP_CAP)
    alpha_per_test: float | None = Field(default=None, gt=0, le=NIGHT_FALSE_STOP_CAP)
    planned_batches: int | None = Field(default=None, ge=1, le=5000)
    note: str | None = Field(default=None, max_length=600)
    request_key: str | None = Field(default=None, min_length=1, max_length=96)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        _alias(data, "name", "session_name", "title", "label", "shift_name")
        _alias(data, "alpha_budget", "alpha", "budget", "false_stop_alpha",
               "false_stop_budget", "night_alpha", "false_stop_rate", "max_false_stop_probability")
        _alias(data, "alpha_per_test", "alpha_per_batch", "per_test_alpha",
               "test_alpha", "slice_alpha", "alpha_slice")
        _alias(data, "planned_batches", "batch_count", "planned_batch_count",
               "max_batches", "expected_batches", "planned", "batch_limit")
        _alias(data, "request_key", "idempotency_key", "client_key")
        return data


class SessionItem(BaseModel):
    id: UUID
    name: str
    alpha_budget: float
    alpha_per_test: float | None
    planned_batches: int | None
    alpha_consumed: float
    alpha_remaining: float
    status: str
    request_key: str | None
    created_at: datetime
    closed_at: datetime | None
    inspection_count: int = 0


class ZoneReading(BaseModel):
    model_config = ConfigDict(extra="ignore")
    decay_s: float = Field(ge=0.1, le=8)
    clarity_db: float = Field(ge=-30, le=40)


class PairInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    pair_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    front: ZoneReading | dict[str, float] | None = None
    rear: ZoneReading | dict[str, float] | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_flat(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        _alias(data, "pair_id", "id", "pair_no", "pair")
        # 扁平形态：front_decay_s / front_clarity_db ...
        if data.get("front") is None:
            fd = data.get("front_decay_s", data.get("front_decay", data.get("front_rt60")))
            fc = data.get("front_clarity_db", data.get("front_clarity", data.get("front_c80_db")))
            if fd is not None and fc is not None:
                data["front"] = {"decay_s": fd, "clarity_db": fc}
        if data.get("rear") is None:
            rd = data.get("rear_decay_s", data.get("rear_decay", data.get("rear_rt60")))
            rc = data.get("rear_clarity_db", data.get("rear_clarity", data.get("rear_c80_db")))
            if rd is not None and rc is not None:
                data["rear"] = {"decay_s": rd, "clarity_db": rc}
        return data


class BatchSealInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    pairs: list[dict[str, Any]] = Field(min_length=1, max_length=2000)
    readings: list[dict[str, Any]] | None = None
    model_version: str = Field(default=APPROVED_MODEL_VERSION, max_length=64)
    note: str | None = Field(default=None, max_length=600)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        _alias(data, "name", "batch_name", "title", "label", "seal_name")
        _alias(data, "pairs", "pair_readings", "paired_readings", "items", "pair_list")
        _alias(data, "readings", "rows", "observations", "records")
        _alias(data, "model_version", "model", "approved_model", "model_code")
        return data


class BatchItem(BaseModel):
    id: UUID
    name: str
    checksum: str
    pair_count: int
    model_version: str
    status: str
    created_at: datetime
    opened_at: datetime | None
    consumed_by_inspection_id: UUID | None


class BatchDetail(BatchItem):
    pairs: list[dict[str, Any]]
    inspection: dict[str, Any] | None = None


class InspectionCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    session_id: UUID
    batch_id: UUID | None = None
    batch_ids: list[UUID] | None = None
    alpha: float | None = Field(default=None, gt=0, le=NIGHT_FALSE_STOP_CAP)
    mode: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=600)
    request_key: str | None = Field(default=None, min_length=1, max_length=96)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        _alias(data, "session_id", "session", "budget_id", "false_stop_session", "session_uuid")
        _alias(data, "batch_id", "batch", "sealed_batch_id", "walk_batch_id", "target_batch")
        if data.get("batch_ids") is None:
            for alias in ("batches", "batch_list", "sealed_batch_ids", "batch_refs", "batch_uuids"):
                if data.get(alias) is not None:
                    data["batch_ids"] = data[alias]
                    break
        _alias(data, "alpha", "alpha_level", "significance", "alpha_test",
               "test_alpha", "p_threshold", "significance_level")
        _alias(data, "request_key", "idempotency_key", "client_key")
        return data

    def normalized_batch_ids(self) -> list[UUID]:
        ids: list[UUID] = []
        if self.batch_id is not None:
            ids.append(self.batch_id)
        for bid in self.batch_ids or []:
            if bid not in ids:
                ids.append(bid)
        return ids


class UnsealInput(BaseModel):
    """单批揭封动作的请求体（路径里已带 batch_id）。"""

    model_config = ConfigDict(extra="ignore")

    session_id: UUID
    alpha: float | None = Field(default=None, gt=0, le=NIGHT_FALSE_STOP_CAP)
    note: str | None = Field(default=None, max_length=600)
    request_key: str | None = Field(default=None, min_length=1, max_length=96)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        _alias(data, "session_id", "session", "budget_id", "false_stop_session")
        _alias(data, "alpha", "alpha_level", "significance", "test_alpha", "p_threshold")
        _alias(data, "request_key", "idempotency_key", "client_key")
        return data


class CancelInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    reason: str = Field(default="", max_length=600)


def workflow_block() -> dict[str, Any]:
    """``/api/workflow`` 中发布的走台检验契约（供交接与测试发现）。"""
    return {
        "resource": "walkthrough",
        "endpoints": {
            "sessions": "/api/walkthrough/sessions",
            "session_item": "/api/walkthrough/sessions/{session_id}",
            "session_cancel": "/api/walkthrough/sessions/{session_id}/cancel",
            "batches": "/api/walkthrough/batches",
            "batch_item": "/api/walkthrough/batches/{batch_id}",
            "unseal": "/api/walkthrough/batches/{batch_id}/unseal",
            "inspections": "/api/walkthrough/inspections",
            "inspection_item": "/api/walkthrough/inspections/{inspection_id}",
            "inspection_cancel": "/api/walkthrough/inspections/{inspection_id}/cancel",
        },
        "alias_endpoints": {
            "flat_sessions": "/api/walkthrough-sessions",
            "flat_batches": "/api/walkthrough-batches",
            "flat_inspections": "/api/walkthrough-inspections",
            "walk_batches": "/api/walk-batches",
            "sealed_batches": "/api/sealed-batches",
        },
        "false_stop_cap": NIGHT_FALSE_STOP_CAP,
        "default_alpha_budget": DEFAULT_ALPHA_BUDGET,
        "default_test_alpha": DEFAULT_TEST_ALPHA,
        "budget_rule": "先定本次误停额度再拆封；整晚 sum(alpha_charged) <= alpha_budget <= 0.05（Bonferroni）。",
        "model_version": APPROVED_MODEL_VERSION,
        "correction": "residual = (rear_clarity-front_clarity) - approved_expected_rear_minus_front(decay_front, decay_rear)",
        "test": "exact one-sided binomial sign test on residual signs; negative residual means rear zone worse",
        "decision_rule": "significant only when one-sided p <= allocated alpha -> decision=stop (call repair); otherwise continue",
        "idempotency": "同一批并发/重试揭封只产生一次检验与一次扣额；回读原判不重复扣额；撤单不退额度、不释放批次。",
        "pair_input_schema": PairInput.model_json_schema(),
        "session_input_schema": SessionCreate.model_json_schema(),
        "batch_input_schema": BatchSealInput.model_json_schema(),
        "inspection_input_schema": InspectionCreate.model_json_schema(),
    }
