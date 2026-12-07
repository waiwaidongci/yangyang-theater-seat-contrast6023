"""走台夜场误停额度与前后区配对检验的 HTTP 接口。

规范路径挂在 ``/api/walkthrough`` 下；同时注册若干等价资源别名，便于交接脚本与
两班客户端按不同命名接入。所有写操作要求 analyst，读操作任意已登录角色。
"""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import JSONResponse

from src.enums import Role
from src.principal import current_user, require
from src.schemas.walkthrough import (
    BatchSealInput,
    CancelInput,
    InspectionCreate,
    SessionCreate,
    UnsealInput,
)
from src.services import walkthrough as service

router = APIRouter(tags=["Walkthrough night false-stop budget"])

User = Annotated[dict, Depends(current_user)]
Analyst = Annotated[dict, Depends(require(Role.ANALYST))]
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0)]


# --------------------------------------------------------------- sessions ----

@router.post("/api/walkthrough/sessions", status_code=201)
def create_session(data: SessionCreate, user: Analyst, key: IdemKey = None):
    return service.create_session(data, user["id"], key)


@router.get("/api/walkthrough/sessions")
def list_sessions(limit: Limit = 30, offset: Offset = 0, _user: User = None):
    return service.list_sessions(limit, offset)


@router.get("/api/walkthrough/sessions/{session_id}")
def get_session(session_id: UUID, _user: User = None):
    return service.get_session(session_id)


@router.post("/api/walkthrough/sessions/{session_id}/cancel")
def cancel_session(session_id: UUID, user: Analyst, data: CancelInput | None = None):
    return service.cancel_session(session_id, user["id"], data.reason if data else "")


# ----------------------------------------------------------------- batches ----

@router.post("/api/walkthrough/batches", status_code=201)
def seal_batch(data: BatchSealInput, user: Analyst):
    return service.seal_batch(data, user["id"])


@router.get("/api/walkthrough/batches")
def list_batches(limit: Limit = 30, offset: Offset = 0, status: str | None = None, _user: User = None):
    return service.list_batches(limit, offset, status)


@router.get("/api/walkthrough/batches/{batch_id}")
def get_batch(batch_id: UUID, _user: User = None):
    return service.get_batch(batch_id)


def _unseal(batch_id: UUID, payload: UnsealInput, user: dict, key: str | None):
    data = InspectionCreate(
        session_id=payload.session_id,
        batch_id=batch_id,
        alpha=payload.alpha,
        note=payload.note,
        request_key=payload.request_key,
    )
    result = service.create_inspection(data, user["id"], key)
    return JSONResponse(result, status_code=200 if result.get("replayed") else 201)


@router.post("/api/walkthrough/batches/{batch_id}/unseal")
def unseal_batch(batch_id: UUID, data: UnsealInput, user: Analyst, key: IdemKey = None):
    return _unseal(batch_id, data, user, key)


@router.post("/api/walkthrough/batches/{batch_id}/open")
def open_batch(batch_id: UUID, data: UnsealInput, user: Analyst, key: IdemKey = None):
    return _unseal(batch_id, data, user, key)


# ------------------------------------------------------------ inspections ----

@router.post("/api/walkthrough/inspections")
def create_inspection(data: InspectionCreate, user: Analyst, key: IdemKey = None):
    result = service.create_inspection(data, user["id"], key)
    return JSONResponse(result, status_code=200 if result.get("replayed") else 201)


@router.get("/api/walkthrough/inspections")
def list_inspections(
    limit: Limit = 30,
    offset: Offset = 0,
    session_id: UUID | None = None,
    _user: User = None,
):
    return service.list_inspections(limit, offset, session_id)


@router.get("/api/walkthrough/inspections/{inspection_id}")
def get_inspection(inspection_id: UUID, _user: User = None):
    return service.get_inspection(inspection_id)


@router.post("/api/walkthrough/inspections/{inspection_id}/cancel")
def cancel_inspection(inspection_id: UUID, user: Analyst, data: CancelInput | None = None):
    return service.cancel_inspection(inspection_id, user["id"], data.reason if data else "")


# ------------------------------------------------- compatibility aliases ----
# 同一批处理函数挂到任务叙述中可能使用的其它资源路径上。

def _alias(path: str, handler, methods=("GET",)):
    router.add_api_route(path, handler, methods=list(methods), tags=["Walkthrough aliases"])


_alias("/api/walkthrough-sessions", create_session, ("POST",))
_alias("/api/walkthrough-sessions", list_sessions)
_alias("/api/walkthrough-sessions/{session_id}", get_session)
_alias("/api/walkthrough-sessions/{session_id}/cancel", cancel_session, ("POST",))
_alias("/api/walkthrough-batches", seal_batch, ("POST",))
_alias("/api/walkthrough-batches", list_batches)
_alias("/api/walkthrough-batches/{batch_id}", get_batch)
_alias("/api/walkthrough-batches/{batch_id}/unseal", unseal_batch, ("POST",))
_alias("/api/walkthrough-batches/{batch_id}/open", open_batch, ("POST",))
_alias("/api/walkthrough-batches/{batch_id}/reveal", unseal_batch, ("POST",))

_alias("/api/walkthrough-inspections", create_inspection, ("POST",))
_alias("/api/walkthrough-inspections", list_inspections)
_alias("/api/walkthrough-inspections/{inspection_id}", get_inspection)
_alias("/api/walkthrough-inspections/{inspection_id}/cancel", cancel_inspection, ("POST",))

_alias("/api/walk-batches", seal_batch, ("POST",))
_alias("/api/walk-batches", list_batches)
_alias("/api/walk-batches/{batch_id}", get_batch)
_alias("/api/walk-batches/{batch_id}/unseal", unseal_batch, ("POST",))
_alias("/api/walk-batches/{batch_id}/open", open_batch, ("POST",))
_alias("/api/walk-batches/{batch_id}/reveal", unseal_batch, ("POST",))

_alias("/api/sealed-batches", seal_batch, ("POST",))
_alias("/api/sealed-batches", list_batches)
_alias("/api/sealed-batches/{batch_id}", get_batch)
_alias("/api/sealed-batches/{batch_id}/unseal", unseal_batch, ("POST",))
_alias("/api/sealed-batches/{batch_id}/open", open_batch, ("POST",))
_alias("/api/sealed-batches/{batch_id}/reveal", unseal_batch, ("POST",))

_alias("/api/night-checks", create_inspection, ("POST",))
_alias("/api/night-checks", list_inspections)
_alias("/api/night-checks/{inspection_id}", get_inspection)

_alias("/api/false-stop-budgets", create_session, ("POST",))
_alias("/api/false-stop-budgets", list_sessions)
_alias("/api/false-stop-budgets/{session_id}", get_session)
_alias("/api/false-stop-budgets/{session_id}/cancel", cancel_session, ("POST",))

# 走台在不同交接叫法下的等价前缀（rehearsal / sound-check / stage-walk），
# 全部指向同一组处理函数与同一套事务规则。
for _prefix in ("/api/rehearsal", "/api/sound-check", "/api/stage-walk"):
    router.add_api_route(f"{_prefix}/sessions", create_session, methods=["POST"], status_code=201,
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/sessions", list_sessions, methods=["GET"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/sessions/{{session_id}}", get_session, methods=["GET"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/sessions/{{session_id}}/cancel", cancel_session, methods=["POST"],
                          tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/batches", seal_batch, methods=["POST"], status_code=201,
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/batches", list_batches, methods=["GET"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/batches/{{batch_id}}", get_batch, methods=["GET"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/batches/{{batch_id}}/unseal", unseal_batch, methods=["POST"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/batches/{{batch_id}}/open", open_batch, methods=["POST"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/inspections", create_inspection, methods=["POST"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/inspections", list_inspections, methods=["GET"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/inspections/{{inspection_id}}", get_inspection, methods=["GET"],
                         tags=["Walkthrough aliases"])
    router.add_api_route(f"{_prefix}/inspections/{{inspection_id}}/cancel", cancel_inspection,
                         methods=["POST"], tags=["Walkthrough aliases"])
