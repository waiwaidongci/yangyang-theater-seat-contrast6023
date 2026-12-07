"""走台功能的接线/契约测试：路由、工作流清单与迁移文本（无需数据库）。"""
from pathlib import Path

import pytest

from src.app import app
from src.routes.ops import workflow

BACKEND = Path(__file__).resolve().parents[1]


def _routes():
    paths = {}
    for route in app.routes:
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None)
        if methods and path:
            paths.setdefault(path, set()).update(methods)
    return paths


def test_canonical_walkthrough_routes_registered():
    paths = _routes()
    assert {"POST", "GET"} <= paths["/api/walkthrough/sessions"]
    assert "GET" in paths["/api/walkthrough/sessions/{session_id}"]
    assert "POST" in paths["/api/walkthrough/sessions/{session_id}/cancel"]
    assert {"POST", "GET"} <= paths["/api/walkthrough/batches"]
    assert "GET" in paths["/api/walkthrough/batches/{batch_id}"]
    assert "POST" in paths["/api/walkthrough/batches/{batch_id}/unseal"]
    assert {"POST", "GET"} <= paths["/api/walkthrough/inspections"]
    assert "GET" in paths["/api/walkthrough/inspections/{inspection_id}"]
    assert "POST" in paths["/api/walkthrough/inspections/{inspection_id}/cancel"]


def test_compatibility_alias_routes_registered():
    paths = _routes()
    for path in (
        "/api/walkthrough-sessions",
        "/api/walkthrough-batches",
        "/api/walkthrough-inspections",
        "/api/walk-batches",
        "/api/sealed-batches",
        "/api/false-stop-budgets",
        "/api/night-checks",
    ):
        assert path in paths, f"missing alias route {path}"
    assert "POST" in paths["/api/walkthrough-batches/{batch_id}/unseal"]
    assert "POST" in paths["/api/sealed-batches/{batch_id}/open"]


def test_workflow_manifest_advertises_walkthrough_contract():
    manifest = workflow()
    block = manifest["walkthrough"]
    assert block["false_stop_cap"] == 0.05
    assert block["endpoints"]["sessions"] == "/api/walkthrough/sessions"
    assert block["endpoints"]["unseal"] == "/api/walkthrough/batches/{batch_id}/unseal"
    assert "sign test" in block["test"]
    assert "residual" in block["correction"]
    assert "idempotency" in block and "不重复扣额" in block["idempotency"]
    assert "properties" in block["session_input_schema"]
    assert "alpha_budget" in block["session_input_schema"]["properties"]
    assert "pairs" in block["batch_input_schema"]["properties"]


def test_migration_003_enforces_seal_ledger_and_budget_cap():
    sql = (BACKEND / "migrations" / "003_walkthrough_budget.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS walk_sessions" in sql
    assert "CREATE TABLE IF NOT EXISTS walk_batches" in sql
    assert "CREATE TABLE IF NOT EXISTS walk_inspections" in sql
    assert "CREATE TABLE IF NOT EXISTS walk_inspection_batches" in sql
    assert "CREATE TABLE IF NOT EXISTS walk_budget_charges" in sql
    # 每批至多进入一次检验（并发揭同一批只判一次的数据库硬保证）。
    assert "UNIQUE (batch_id)" in sql
    # 整晚误停额度硬上限 5% 与累计不超支。
    assert "alpha_budget double precision NOT NULL DEFAULT 0.05" in sql
    assert "alpha_budget > 0 AND alpha_budget <= 0.05" in sql
    assert "alpha_consumed <= alpha_budget" in sql
    # 扣额流水与检验一一对应（重试回读不重复扣额）。
    assert "inspection_id uuid NOT NULL UNIQUE REFERENCES walk_inspections(id)" in sql


def test_domain_modules_importable_under_alternate_names():
    from src.domain import sealing, walk_check, walkthrough  # noqa: F401
    assert callable(walkthrough.judge_pairs)
    assert callable(sealing.unseal_and_judge)
    assert callable(walk_check.night_check)


@pytest.mark.parametrize("path", [
    "/api/walkthrough/sessions",
    "/api/walkthrough/batches",
    "/api/walkthrough/inspections",
])
def test_routes_require_authentication_when_called_without_token(path):
    # 轻量 ASGI 冒烟：未带令牌应被 401 拦截（不触达数据库）。
    from fastapi.testclient import TestClient

    client = TestClient(app)
    response = client.get(path)
    assert response.status_code == 401
