"""走台检验业务编排：封存、定额度、拆封裁决、扣额流水与撤单/回读。

所有状态迁移都在单个 PostgreSQL 事务内完成，并通过行锁与
``walk_inspection_batches.batch_id`` 唯一账本保证：

* 同一批并发揭封只产生一条检验、一次扣额；
* 已拆封批次不能进入任何新检验；
* 重试回读返回原判且不重复扣额；
* 撤单只改状态，额度流水不回补。
"""
import hashlib
import json
from typing import Any
from uuid import UUID

from psycopg.errors import UniqueViolation

from src.database import pool
from src.domain import walkthrough as wt
from src.errors import Problem
from src.models import audit, walkthrough as store


def _checksum(pairs: list[dict[str, Any]]) -> str:
    return hashlib.sha256(
        json.dumps(pairs, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _json_safe_report(report: dict[str, Any]) -> dict[str, Any]:
    json.dumps(report, allow_nan=False)
    return report


# ------------------------------------------------------------- serialization ----

def session_view(row: dict[str, Any]) -> dict[str, Any]:
    budget = float(row["alpha_budget"])
    consumed = float(row["alpha_consumed"])
    return {
        "id": str(row["id"]),
        "name": row.get("name") or "",
        "alpha_budget": round(budget, 6),
        "alpha_per_test": row["alpha_per_test"],
        "planned_batches": row["planned_batches"],
        "alpha_consumed": round(consumed, 6),
        "alpha_remaining": wt.remaining_alpha(budget, consumed),
        "status": row["status"],
        "request_key": row.get("request_key"),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "closed_at": row["closed_at"].isoformat() if row.get("closed_at") else None,
        "inspection_count": int(row.get("inspection_count") or 0),
    }


def batch_view(row: dict[str, Any], *, pairs: list[dict[str, Any]] | None = None,
               inspection: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "checksum": row["checksum"],
        "pair_count": row["pair_count"],
        "model_version": row["model_version"],
        "status": row["status"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "opened_at": row["opened_at"].isoformat() if row.get("opened_at") else None,
        "consumed_by_inspection_id": (
            str(row["consumed_by_inspection_id"]) if row.get("consumed_by_inspection_id") else None
        ),
        **({"pairs": pairs} if pairs is not None else {}),
        **({"inspection": inspection} if inspection is not None else {}),
    }


def inspection_view(row: dict[str, Any], *, replayed: bool = False, charged: bool = False) -> dict[str, Any]:
    report = row["report"] if isinstance(row["report"], dict) else json.loads(row["report"])
    return {
        "id": str(row["id"]),
        "session_id": str(row["session_id"]),
        "kind": row["kind"],
        "mode": row["mode"],
        "status": row["status"],
        "alpha": float(row["alpha"]),
        "alpha_charged": float(row["alpha_charged"]),
        "decision": row["decision"],
        "verdict": row["verdict"],
        "significant": bool(row["significant"]),
        "batch_ids": list(row.get("batch_ids") or []),
        "note": row.get("note"),
        "replayed": bool(replayed),
        "charged": bool(charged),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "cancelled_at": row["cancelled_at"].isoformat() if row.get("cancelled_at") else None,
        "cancel_reason": row.get("cancel_reason"),
        "report": report,
    }


# ------------------------------------------------------------------ sessions ----

def create_session(data, actor_id: str, header_key: str | None = None) -> dict[str, Any]:
    request_key = data.request_key or header_key
    try:
        wt.validate_budget(data.alpha_budget)
        if data.alpha_per_test is not None:
            wt.validate_alpha(data.alpha_per_test, field="alpha_per_test")
            if data.alpha_per_test > data.alpha_budget + 1e-12:
                raise wt.WalkthroughError("alpha_per_test cannot exceed alpha_budget.")
    except wt.WalkthroughError as exc:
        raise Problem(422, "invalid_budget", str(exc)) from None

    with pool.connection() as conn:
        row, created = store.insert_session(conn, data, actor_id, request_key)
        if row is None:
            raise Problem(409, "session_key_conflict", "The idempotency key is bound to another session.")
        if created:
            audit.record(conn, actor_id, "walk.session.created", row["id"], {
                "alpha_budget": float(row["alpha_budget"]),
                "alpha_per_test": row["alpha_per_test"],
                "planned_batches": row["planned_batches"],
            })
        count = conn.execute(
            "SELECT count(*) AS c FROM walk_inspections WHERE session_id=%s", (row["id"],)
        ).fetchone()["c"]
    view = session_view({**row, "inspection_count": count})
    view["created"] = created
    return view


def list_sessions(limit: int, offset: int) -> list[dict[str, Any]]:
    with pool.connection() as conn:
        rows = store.list_sessions(conn, limit, offset)
    return [session_view(row) for row in rows]


def get_session(session_id: UUID) -> dict[str, Any]:
    with pool.connection() as conn:
        row = store.get_session(conn, session_id)
        if row is None:
            raise Problem(404, "walk_session_missing", "False-stop budget session was not found.")
        count = conn.execute(
            "SELECT count(*) AS c FROM walk_inspections WHERE session_id=%s", (session_id,)
        ).fetchone()["c"]
    return session_view({**row, "inspection_count": count})


def cancel_session(session_id: UUID, actor_id: str, reason: str) -> dict[str, Any]:
    with pool.connection() as conn:
        row = store.get_session(conn, session_id, lock=True)
        if row is None:
            raise Problem(404, "walk_session_missing", "False-stop budget session was not found.")
        updated = store.cancel_session(conn, session_id, reason or "operator_cancel")
        if updated is None:
            # 已撤/已关：幂等回读，额度流水原样保留（撤单不退额度）。
            updated = store.get_session(conn, session_id)
            action = "walk.session.cancel_replayed"
        else:
            audit.record(conn, actor_id, "walk.session.cancelled", session_id, {
                "alpha_consumed": float(updated["alpha_consumed"]),
                "refunded_alpha": 0.0,
                "reason": (reason or "")[:300],
            })
            action = "walk.session.cancelled"
        count = conn.execute(
            "SELECT count(*) AS c FROM walk_inspections WHERE session_id=%s", (session_id,)
        ).fetchone()["c"]
    view = session_view({**updated, "inspection_count": count})
    view["refunded_alpha"] = 0.0
    view["audit_action"] = action
    return view


# ------------------------------------------------------------------- batches ----

def seal_batch(data, actor_id: str) -> dict[str, Any]:
    try:
        if data.readings:
            pairs = wt.normalize_reading_rows(data.readings)
        else:
            pairs = wt.normalize_pairs(data.pairs)
    except wt.WalkthroughError as exc:
        raise Problem(422, "invalid_paired_readings", str(exc)) from None

    if data.model_version != wt.APPROVED_MODEL_VERSION:
        # 只允许使用已获批并冻结的模型版本；客户端不能自带校正系数。
        raise Problem(422, "unapproved_model",
                      f"Only the approved model {wt.APPROVED_MODEL_VERSION!r} is accepted.")

    checksum = _checksum(pairs)
    payload = {"pairs": pairs}
    with pool.connection() as conn:
        row, created = store.insert_batch(
            conn, data.name, checksum, len(pairs), data.model_version, payload, actor_id
        )
        if not created:
            if row["checksum"] != checksum:
                raise Problem(409, "batch_name_conflict",
                               "That batch name already seals different paired readings.")
        if created:
            audit.record(conn, actor_id, "walk.batch.sealed", row["id"], {
                "pair_count": len(pairs), "checksum": checksum, "model_version": data.model_version,
            })
    return batch_view(row)


def list_batches(limit: int, offset: int, status: str | None = None) -> list[dict[str, Any]]:
    with pool.connection() as conn:
        rows = store.list_batches(conn, limit, offset, status)
    return [batch_view(row) for row in rows]


def get_batch(batch_id: UUID) -> dict[str, Any]:
    with pool.connection() as conn:
        row = store.get_batch(conn, batch_id)
        if row is None:
            raise Problem(404, "walk_batch_missing", "Sealed walkthrough batch was not found.")
        inspection = None
        if row.get("consumed_by_inspection_id"):
            insp = store.get_inspection(conn, row["consumed_by_inspection_id"])
            if insp is not None:
                inspection = inspection_view(insp)
    return batch_view(row, pairs=row["payload"]["pairs"], inspection=inspection)


# --------------------------------------------------------------- inspections ----

def _resolve_verdict(batch_rows: list[dict[str, Any]], ordered_ids: list[UUID], alpha: float):
    by_id = {str(row["id"]): row for row in batch_rows}
    ordered = [by_id[str(bid)] for bid in ordered_ids]
    if len(ordered) == 1:
        verdict = wt.early_judgment(ordered[0]["payload"]["pairs"], alpha)
        kind, mode = "single", "early_single_batch"
    else:
        batches = [
            {"id": str(row["id"]), "name": row["name"], "pairs": row["payload"]["pairs"]}
            for row in ordered
        ]
        verdict = wt.pooled_judgment(batches, alpha)
        kind, mode = "pooled", "pooled_return_venue"
    return verdict, kind, mode


def create_inspection(data, actor_id: str, header_key: str | None = None) -> dict[str, Any]:
    batch_ids = [str(b) for b in data.normalized_batch_ids()]
    if not batch_ids:
        raise Problem(422, "missing_batch", "Provide batch_id or batch_ids to unseal.")
    request_key = data.request_key or header_key

    try:
        with pool.connection() as conn:
            # 1) 锁住目标批次行，串行化同一批的并发揭封。
            batch_rows = store.lock_batches(conn, batch_ids)
            found_ids = {str(row["id"]) for row in batch_rows}
            missing = [bid for bid in batch_ids if bid not in found_ids]
            if missing:
                raise Problem(404, "walk_batch_missing",
                              f"Sealed batch not found: {', '.join(missing[:3])}")

            # 2) 已有检验：精确同集 → 回读原判（不扣额）；部分重叠 → 拒绝拼新检验。
            existing = store.find_inspections_for_batches(conn, batch_ids)
            exact = next((row for row in existing if set(row["batch_ids"]) == set(batch_ids)), None)
            if exact is not None:
                return inspection_view(exact, replayed=True, charged=False)
            if existing:
                raise Problem(
                    409, "batch_already_opened",
                    "These batches include readings already unsealed in another inspection; "
                    "opened readings cannot be spliced into a new test.",
                )

            # 3) 先定额度：会话必须存在且仍开放。
            session = store.get_session(conn, data.session_id, lock=True)
            if session is None:
                raise Problem(404, "walk_session_missing",
                               "Set the night false-stop budget (session) before unsealing a batch.")
            if session["status"] != "open":
                raise Problem(409, "session_not_open",
                             f"Budget session is {session['status']}; no new unseal is allowed.")

            alpha = wt.resolve_test_alpha(
                explicit=data.alpha,
                budget=float(session["alpha_budget"]),
                alpha_per_test=session["alpha_per_test"],
                planned_batches=session["planned_batches"],
            )
            try:
                wt.charge_alpha(float(session["alpha_budget"]),
                                float(session["alpha_consumed"]), alpha)
            except wt.AlphaBudgetExhausted as exc:
                raise Problem(409, "false_stop_budget_exhausted", str(exc)) from None

            # 4) 用获批模型做余差符号检验。
            verdict, kind, mode = _resolve_verdict(batch_rows, [UUID(b) for b in batch_ids], alpha)
            _json_safe_report(verdict)

            # 5) 落检验单、批次账本、扣额流水与累计额度（同一事务）。
            inspection = store.insert_inspection(
                conn,
                session_id=data.session_id,
                kind=kind,
                mode=mode,
                alpha=alpha,
                decision=verdict["decision"],
                verdict=verdict["verdict"],
                significant=verdict["significant"],
                report=verdict,
                request_key=request_key,
                actor_id=actor_id,
                note=data.note,
            )
            store.insert_links(conn, inspection["id"], [UUID(b) for b in batch_ids])
            store.mark_batches_opened(conn, inspection["id"], [UUID(b) for b in batch_ids])
            store.add_charge(conn, data.session_id, inspection["id"], alpha)
            store.add_consumed(conn, data.session_id, alpha)
            audit.record(conn, actor_id, "walk.inspection.judged", inspection["id"], {
                "session_id": str(data.session_id),
                "batch_ids": batch_ids,
                "kind": kind,
                "alpha": alpha,
                "decision": verdict["decision"],
                "significant": verdict["significant"],
                "negative_count": verdict["sign_test"]["negative_count"],
                "p_value": verdict["sign_test"]["p_value_one_sided"],
                "replayed": False,
            })
            full = store.get_inspection(conn, inspection["id"])
    except UniqueViolation:
        # 行锁协议下通常不可达；兜底：并发赢家已提交时回读原判。
        with pool.connection() as conn:
            rows = store.find_inspections_for_batches(conn, batch_ids)
            exact = next((row for row in rows if set(row["batch_ids"]) == set(batch_ids)), None)
        if exact is not None:
            return inspection_view(exact, replayed=True, charged=False)
        raise Problem(409, "batch_concurrent_judgment",
                      "The batch is being unsealed concurrently; retry to read the original verdict.") from None

    return inspection_view(full, replayed=False, charged=True)


def list_inspections(limit: int, offset: int, session_id: UUID | None = None) -> list[dict[str, Any]]:
    with pool.connection() as conn:
        rows = store.list_inspections(conn, limit, offset, session_id)
    return [inspection_view(row) for row in rows]


def get_inspection(inspection_id: UUID) -> dict[str, Any]:
    with pool.connection() as conn:
        row = store.get_inspection(conn, inspection_id)
    if row is None:
        raise Problem(404, "walk_inspection_missing", "Walkthrough inspection verdict was not found.")
    return inspection_view(row)


def cancel_inspection(inspection_id: UUID, actor_id: str, reason: str) -> dict[str, Any]:
    with pool.connection() as conn:
        row = store.get_inspection(conn, inspection_id)
        if row is None:
            raise Problem(404, "walk_inspection_missing", "Walkthrough inspection verdict was not found.")
        updated = store.cancel_inspection(conn, inspection_id, reason or "operator_cancel")
        if updated is None:
            current = store.get_inspection(conn, inspection_id)
            view = inspection_view(current, replayed=True, charged=True)
            view["cancel_replayed"] = True
            return view
        audit.record(conn, actor_id, "walk.inspection.cancelled", inspection_id, {
            "reason": (reason or "")[:300],
            "alpha_charged": float(updated["alpha_charged"]),
            "refunded_alpha": 0.0,
            "decision_remains": updated["decision"],
        })
        full = store.get_inspection(conn, inspection_id)
    view = inspection_view(full, replayed=False, charged=True)
    view["cancelled"] = True
    return view
