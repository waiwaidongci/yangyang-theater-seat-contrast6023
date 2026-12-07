#!/usr/bin/env python3
"""走台误停额度链路的真实 HTTP + PostgreSQL 端到端核验。

用法（先启动 Compose 或本机 uvicorn + Postgres/Redis）：

    E2E_BASE_URL=http://127.0.0.1:19276 \
    E2E_PG_DSN='postgresql://lab:local-lab-only@127.0.0.1:17776/lab' \
      /opt/solo2611/python/bin/python scripts/verify_walkthrough_flow.py

不带 E2E_PG_DSN 时只做 HTTP 断言（并发“只判一次”仍由响应幂等与回读验证）。
脚本自带确定性夹具，所有名称带运行后缀，可重复执行。

批次消费规划（每批至多进入一次检验）：
  H  健康批      -> 会话 A 单批早检，继续
  D  强变差批    -> 会话 A 单批早检，叫停，随后撤检验单（不退额）
  CX 并发批     -> 8 线程（含第二班账号）并发揭同一批，只判一次、只扣一次
  CY 预留批      -> 两次被额度/状态守卫拒绝，始终保持 sealed
  CH 健康批      -> 会话 B 走 /api/walk-batches 别名路径早检
  SA+SB 小落差批 -> 会话 C 合批检验，单批都不显著、合批显著（返场合批）
"""
from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.domain.walkthrough_fixture import (  # noqa: E402
    SEED,
    degraded_batch,
    health_batch,
    small_drop_batch,
)

BASE_URL = os.getenv("E2E_BASE_URL", "http://127.0.0.1:19276").rstrip("/")
PG_DSN = os.getenv("E2E_PG_DSN")
PASSWORD = os.getenv("E2E_DEMO_PASSWORD", "Local-theater-2026!")
RUN = uuid.uuid4().hex[:8]

checks: list[dict] = []
checks_lock = threading.Lock()


def check(name: str, ok: bool, detail: str = "") -> bool:
    with checks_lock:
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:500]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not ok else ""))
    return bool(ok)


def login(client: httpx.Client, username: str) -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, f"login {username} failed: {r.status_code} {r.text[:300]}"
    return r.json()["access_token"]


def auth_client(token: str) -> httpx.Client:
    return httpx.Client(base_url=BASE_URL, timeout=30,
                        headers={"Authorization": f"Bearer {token}"})


def main() -> int:
    anon = httpx.Client(base_url=BASE_URL, timeout=30)

    # ---- 0. 认证与清单 -------------------------------------------------------
    r = anon.get("/api/walkthrough/sessions")
    check("anonymous sessions list rejected 401", r.status_code == 401, r.status_code)

    analyst_token = login(anon, "analyst")
    reviewer_token = login(anon, "reviewer")
    reader_token = login(anon, "reader")
    analyst = auth_client(analyst_token)
    reviewer = auth_client(reviewer_token)
    reader = auth_client(reader_token)
    check("three demo roles can log in", bool(analyst_token and reviewer_token and reader_token))

    r = anon.get("/api/workflow")
    block = r.json().get("walkthrough", {})
    check("workflow advertises walkthrough contract",
          r.status_code == 200 and block.get("false_stop_cap") == 0.05
          and block.get("endpoints", {}).get("unseal", "").endswith("/unseal"),
          str(block.get("false_stop_cap")))

    # 可选：直接建第二个班的分析员，模拟两班并发（不同账号、同一批）。
    shift2_token = None
    shift2_user = f"shift2-{RUN}"
    pg = None
    if PG_DSN:
        try:
            import psycopg
            from src.security import password_digest

            pg = psycopg.connect(PG_DSN, autocommit=True)
            pg.execute(
                "INSERT INTO users(id, username, role, password_hash) VALUES (%s,%s,'analyst',%s) "
                "ON CONFLICT(username) DO NOTHING",
                (str(uuid.uuid4()), shift2_user, password_digest(PASSWORD)),
            )
            shift2_token = login(anon, shift2_user)
            check("second-shift analyst seeded and logged in", bool(shift2_token))
        except Exception as exc:  # noqa: BLE001
            check("second-shift analyst setup", False, repr(exc))
    shift2 = auth_client(shift2_token) if shift2_token else None

    # ---- 1. 先定额度，再拆封 ------------------------------------------------
    r = analyst.post("/api/walkthrough/sessions",
                     json={"name": f"e2e-wt-A-{RUN}", "alpha_budget": 0.05})
    check("create budget session A 201", r.status_code == 201, r.text[:300])
    sid_a = r.json()["id"]
    check("session A starts with full remaining budget",
          r.json()["alpha_consumed"] == 0 and r.json()["alpha_remaining"] == 0.05, r.text[:200])

    r = analyst.post("/api/walkthrough/sessions", json={"name": f"bad-{RUN}", "alpha_budget": 0.06})
    check("budget above 5% rejected 422", r.status_code == 422, r.status_code)

    r = analyst.post("/api/walkthrough/inspections",
                     json={"session_id": str(uuid.uuid4()), "batch_id": str(uuid.uuid4())})
    check("unseal with unknown session/batch -> 404 (budget/batch must exist first)",
          r.status_code == 404, r.text[:200])

    # ---- 2. 封存八批独立配对读数 -------------------------------------------
    specs = [
        ("H", health_batch(f"e2e-h-{RUN}", seed=SEED)),
        ("D", degraded_batch(f"e2e-d-{RUN}", seed=SEED + 1)),
        ("SA", small_drop_batch(f"e2e-sa-{RUN}", seed=SEED + 2)),
        ("SB", small_drop_batch(f"e2e-sb-{RUN}", seed=SEED + 3)),
        ("CX", health_batch(f"e2e-cx-{RUN}", pairs=12, seed=SEED + 6)),
        ("CY", health_batch(f"e2e-cy-{RUN}", pairs=12, seed=SEED + 7)),
        ("CH", health_batch(f"e2e-ch-{RUN}", pairs=12, seed=SEED + 8)),
        ("SC", small_drop_batch(f"e2e-sc-{RUN}", seed=SEED + 4)),
    ]
    batches: dict[str, str] = {}
    for tag, spec in specs:
        r = analyst.post("/api/walkthrough/batches",
                          json={"name": spec["name"], "pairs": spec["pairs"]})
        ok = r.status_code == 201 and len(r.json().get("checksum", "")) == 64
        check(f"seal batch {tag}", ok, r.text[:200])
        batches[tag] = r.json()["id"]
    h, d, sa, sb, cx, cy, ch, _sc = (batches[t] for t in ("H", "D", "SA", "SB", "CX", "CY", "CH", "SC"))

    # 批次真实存在但额度单不存在：必须先定额度再拆封。
    r = analyst.post("/api/walkthrough/inspections",
                     json={"session_id": str(uuid.uuid4()), "batch_id": cy})
    check("real batch + missing budget session -> 404 walk_session_missing",
          r.status_code == 404 and r.json().get("code") == "walk_session_missing", r.text[:200])
    r = analyst.get(f"/api/walkthrough/batches/{cy}")
    check("failed session lookup leaves batch sealed",
          r.json()["status"] == "sealed", r.text[:150])

    r1 = analyst.post("/api/walkthrough/batches",
                      json={"name": specs[0][1]["name"], "pairs": specs[0][1]["pairs"]})
    check("duplicate seal same content returns same batch",
          r1.status_code == 201 and r1.json()["id"] == h, r1.text[:200])
    mutated = [dict(specs[0][1]["pairs"][0],
                    rear=dict(specs[0][1]["pairs"][0]["rear"], clarity_db=1.0))]
    r2 = analyst.post("/api/walkthrough/batches",
                      json={"name": specs[0][1]["name"], "pairs": mutated})
    check("same name different content -> 409", r2.status_code == 409, r2.text[:200])

    # ---- 3. 单批早检：健康放行、强变差叫停、扣额记账 ------------------------
    r = analyst.post(f"/api/walkthrough/batches/{h}/unseal",
                     json={"session_id": sid_a, "alpha": 0.01})
    check("healthy batch early check -> continue 201",
          r.status_code == 201 and r.json()["decision"] == "continue"
          and r.json()["replayed"] is False and r.json()["charged"] is True, r.text[:300])

    r = analyst.post(f"/api/walkthrough/batches/{d}/unseal",
                     json={"session_id": sid_a, "alpha": 0.01})
    d_verdict = r.json()
    check("degraded batch early check -> stop",
          r.status_code == 201 and d_verdict["decision"] == "stop"
          and d_verdict["significant"] is True
          and d_verdict["report"]["sign_test"]["negative_count"] == 14, r.text[:300])
    did = d_verdict["id"]

    r = analyst.get(f"/api/walkthrough/sessions/{sid_a}")
    check("session A consumed 0.02 after two charges",
          r.json()["alpha_consumed"] == 0.02 and r.json()["alpha_remaining"] == 0.03, r.text[:200])

    # 重试回读原判：同体 POST 检验集合 → 200 回放，不重复扣额。
    r = analyst.post("/api/walkthrough/inspections",
                     json={"session_id": sid_a, "batch_id": d, "alpha": 0.01})
    check("retry same inspection replays original 200",
          r.status_code == 200 and r.json()["id"] == did and r.json()["replayed"] is True
          and r.json()["charged"] is False, r.text[:300])
    r = analyst.get(f"/api/walkthrough/inspections/{did}")
    check("GET verdict reads original decision",
          r.status_code == 200 and r.json()["decision"] == "stop", r.text[:200])
    r = analyst.get(f"/api/walkthrough/sessions/{sid_a}")
    check("retry did not charge budget again (still 0.02)",
          r.json()["alpha_consumed"] == 0.02, r.text[:200])

    # ---- 4. 两班并发揭同一批：只判一次、只扣一次 ---------------------------
    barrier = threading.Barrier(8)
    race_results: list[httpx.Response] = []
    race_lock = threading.Lock()

    def race(i: int):
        # 奇数线程使用第二班账号；所有请求挂同一额度单 A，保证扣额可确定性核对。
        client = shift2 if (i % 2 == 1 and shift2 is not None) else analyst
        barrier.wait()
        resp = client.post(f"/api/walkthrough/batches/{cx}/unseal",
                           json={"session_id": sid_a, "alpha": 0.01})
        with race_lock:
            race_results.append(resp)

    with ThreadPoolExecutor(max_workers=8) as pool_exec:
        list(pool_exec.map(race, range(8)))

    good = [r for r in race_results if r.status_code in (200, 201)]
    ids = {r.json().get("id") for r in good}
    replayed = [r.json().get("replayed") for r in good]
    check("all 8 concurrent unseals returned 2xx", len(good) == 8,
          [(r.status_code, r.text[:120]) for r in race_results if r.status_code not in (200, 201)])
    check("concurrent same-batch unseal yields exactly one verdict id", len(ids) == 1, str(ids))
    check("exactly one first judgment and seven replays",
          replayed.count(False) == 1 and replayed.count(True) == 7, str(replayed))
    winner = next(r.json() for r in good if r.json().get("replayed") is False)
    check("concurrent verdict is a real sign-test result",
          winner["decision"] in ("stop", "continue") and winner["report"]["pair_count"] == 12,
          winner.get("decision", ""))
    consumed_a = analyst.get(f"/api/walkthrough/sessions/{sid_a}").json()["alpha_consumed"]
    check("race charged exactly one additional alpha (A=0.03)",
          abs(consumed_a - 0.03) < 1e-9, f"consumed_a={consumed_a}")

    # 已拆封读数不能拼进新检验。
    r = analyst.post("/api/walkthrough/inspections",
                     json={"session_id": sid_a, "batch_ids": [cx, sa], "alpha": 0.01})
    check("splicing opened batch into new test -> 409",
          r.status_code == 409 and r.json().get("code") == "batch_already_opened", r.text[:250])
    r = analyst.post(f"/api/walkthrough/batches/{cx}/unseal",
                     json={"session_id": sid_a, "alpha": 0.01})
    check("repeat unseal of opened batch returns original verdict",
          r.status_code == 200 and r.json()["id"] == winner["id"] and r.json()["replayed"] is True,
          r.text[:250])

    # ---- 5. 撤单不退额度 -----------------------------------------------------
    r = analyst.post(f"/api/walkthrough/inspections/{did}/cancel", json={"reason": "e2e cancel order"})
    check("cancel inspection order 200", r.status_code == 200 and r.json()["status"] == "cancelled",
          r.text[:250])
    r = analyst.get(f"/api/walkthrough/inspections/{did}")
    check("cancelled order keeps original verdict readable",
          r.status_code == 200 and r.json()["decision"] == "stop" and r.json()["status"] == "cancelled",
          r.text[:200])
    consumed_after_cancel = analyst.get(f"/api/walkthrough/sessions/{sid_a}").json()["alpha_consumed"]
    check("cancelling inspection does not refund budget", consumed_after_cancel == consumed_a,
          f"{consumed_a} -> {consumed_after_cancel}")

    r = analyst.post(f"/api/walkthrough/sessions/{sid_a}/cancel", json={"reason": "night over"})
    check("cancel session (budget order) returns no refund",
          r.status_code == 200 and r.json()["status"] == "cancelled"
          and r.json().get("refunded_alpha") == 0.0 and r.json()["alpha_consumed"] == consumed_a,
          r.text[:250])
    r = analyst.post(f"/api/walkthrough/batches/{cy}/unseal",
                     json={"session_id": sid_a, "alpha": 0.01})
    check("unseal on cancelled session -> 409",
          r.status_code == 409 and r.json().get("code") == "session_not_open", r.text[:200])

    # ---- 6. 别名路径 + 新额度单 ---------------------------------------------
    r = analyst.post("/api/walkthrough/sessions",
                     json={"name": f"e2e-wt-B-{RUN}", "alpha_budget": 0.05})
    sid_b = r.json()["id"]
    r = analyst.post(f"/api/walk-batches/{ch}/unseal",
                     json={"session_id": sid_b, "alpha": 0.01})
    check("alias path /api/walk-batches unseals healthy CH -> continue",
          r.status_code == 201 and r.json()["decision"] == "continue"
          and r.json()["replayed"] is False, r.text[:300])
    consumed_b = analyst.get(f"/api/walkthrough/sessions/{sid_b}").json()["alpha_consumed"]
    check("session B consumed exactly 0.01", abs(consumed_b - 0.01) < 1e-9, str(consumed_b))

    # ---- 7. 返场合批：两个小落差批单批不显著、合批显著 ------------------------
    r = analyst.post("/api/walkthrough/sessions",
                     json={"name": f"e2e-wt-C-{RUN}", "alpha_budget": 0.05})
    sid_c = r.json()["id"]
    r = analyst.post("/api/walkthrough/inspections",
                     json={"session_id": sid_c, "batch_ids": [sa, sb], "alpha": 0.05,
                           "mode": "pooled_return_venue"})
    pooled = r.json()
    check("pooled small-drop batches -> stop (power gain)",
          r.status_code == 201 and pooled["decision"] == "stop" and pooled["significant"] is True
          and pooled["kind"] == "pooled" and pooled["report"]["pair_count"] == 48
          and pooled["report"]["sign_test"]["p_value_one_sided"] <= 0.05, r.text[:400])
    pid = pooled["id"]
    r = analyst.post("/api/walkthrough/inspections",
                     json={"session_id": sid_c, "batch_ids": [sa, sb], "alpha": 0.05})
    check("pooled retry replays same verdict",
          r.status_code == 200 and r.json()["id"] == pid and r.json()["replayed"] is True,
          r.text[:200])
    r = analyst.post(f"/api/walkthrough/inspections/{pid}/cancel", json={"reason": "pooled cancel"})
    check("pooled inspection cancel keeps charge",
          r.status_code == 200 and r.json()["status"] == "cancelled", r.text[:200])
    consumed_c = analyst.get(f"/api/walkthrough/sessions/{sid_c}").json()["alpha_consumed"]
    check("session C consumed exactly 0.05 once", consumed_c == 0.05, str(consumed_c))

    # 额度封顶：再揭新批必被拒，且批次保持封存（失败事务回滚）。
    r = analyst.post(f"/api/walkthrough/batches/{cy}/unseal",
                     json={"session_id": sid_c, "alpha": 0.01})
    check("budget cap blocks further unseal -> 409 exhausted",
          r.status_code == 409 and r.json().get("code") == "false_stop_budget_exhausted", r.text[:250])
    r = analyst.get(f"/api/walkthrough/batches/{cy}")
    check("rejected batch remains sealed", r.json()["status"] == "sealed"
          and r.json()["consumed_by_inspection_id"] is None, r.text[:200])

    # ---- 8. 角色权限 ---------------------------------------------------------
    r = reader.get("/api/walkthrough/sessions")
    check("reader can list sessions", r.status_code == 200, r.status_code)
    r = reader.post("/api/walkthrough/sessions", json={"name": f"reader-{RUN}"})
    check("reader cannot create session -> 403", r.status_code == 403, r.status_code)
    r = reviewer.get("/api/walkthrough/inspections")
    check("reviewer can list inspections", r.status_code == 200, r.status_code)
    r = reviewer.post("/api/walkthrough/batches",
                      json={"name": f"rev-{RUN}-xx", "pairs": specs[0][1]["pairs"]})
    check("reviewer cannot seal batches -> 403", r.status_code == 403, r.status_code)
    r = anon.get("/api/walkthrough/inspections")
    check("anonymous inspections list -> 401", r.status_code == 401, r.status_code)

    # ---- 9. 直接 PostgreSQL 账本断言 ----------------------------------------
    if pg is not None:
        try:
            cx_links = pg.execute(
                "SELECT count(*) FROM walk_inspection_batches WHERE batch_id=%s", (cx,)).fetchone()[0]
            check("PG: CX has exactly one inspection link", cx_links == 1, cx_links)
            charges = pg.execute(
                "SELECT count(*) FROM walk_budget_charges WHERE inspection_id=%s",
                (winner["id"],)).fetchone()[0]
            check("PG: race inspection has exactly one charge", charges == 1, charges)
            over = pg.execute(
                "SELECT count(*) FROM walk_sessions WHERE name LIKE %s "
                "AND alpha_consumed > alpha_budget + 1e-9",
                (f"e2e-wt-%-{RUN}",)).fetchone()[0]
            check("PG: no session exceeds its budget cap", over == 0, over)
            unused = pg.execute(
                "SELECT count(*) FROM walk_batches WHERE id=%s AND status='sealed'", (cy,)).fetchone()[0]
            check("PG: budget-rejected CY stays sealed", unused == 1, unused)
            audits = pg.execute(
                "SELECT count(*) FROM audit_events WHERE action LIKE 'walk.%'").fetchone()[0]
            check("PG: walkthrough audit events recorded", audits >= 6, audits)
            idx = pg.execute(
                "SELECT count(*) FROM pg_indexes WHERE tablename='walk_inspection_batches' "
                "AND indexdef LIKE '%UNIQUE%batch_id%'").fetchone()[0]
            check("PG: unique(batch_id) ledger index present", idx >= 1, idx)
            replay_charges = pg.execute(
                "SELECT count(*) FROM walk_budget_charges WHERE inspection_id=%s", (pid,)).fetchone()[0]
            check("PG: pooled inspection has exactly one charge despite retries/cancel",
                  replay_charges == 1, replay_charges)
        except Exception as exc:  # noqa: BLE001
            check("PG ledger assertions", False, repr(exc))
        finally:
            pg.close()

    analyst.close(); reviewer.close(); reader.close(); anon.close()
    if shift2 is not None:
        shift2.close()

    passed = sum(1 for c in checks if c["ok"])
    summary = {"run": RUN, "base_url": BASE_URL, "total": len(checks),
               "passed": passed, "failed": len(checks) - passed, "checks": checks}
    out = Path(__file__).resolve().parents[1] / "walkthrough_e2e_results.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nWALKTHROUGH E2E: {passed}/{len(checks)} passed; report -> {out}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
