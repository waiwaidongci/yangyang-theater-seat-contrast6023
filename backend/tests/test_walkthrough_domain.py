"""走台余差检验与误停额度的纯领域测试（无需 PostgreSQL/Redis）。"""
import pytest
from pydantic import ValidationError

from src.domain import sealing, walk_check
from src.domain.walkthrough import (
    APPROVED_MODEL,
    NIGHT_FALSE_STOP_CAP,
    AlphaBudgetExhausted,
    BudgetLedger,
    WalkthroughError,
    charge_alpha,
    judge_pairs,
    normalize_pairs,
    normalize_reading_rows,
    pair_residual,
    pooled_judgment,
    resolve_test_alpha,
    sign_test,
    validate_alpha,
    validate_budget,
)
from src.domain.walkthrough_fixture import demo_batches


def _pair(pid, fd, fc, rd, rc):
    return {"pair_id": pid,
            "front": {"decay_s": fd, "clarity_db": fc},
            "rear": {"decay_s": rd, "clarity_db": rc}}


# ------------------------------------------------------------- correction ----

def test_approved_model_gap_is_removed_from_residual():
    # 同一混响 1.0s：模型预期前区 13.1-1.8=11.3，后区 7.7-2.5=5.2，
    # 即“应有”的后-前差为 -6.1 dB。
    pair = _pair("P1", 1.0, 11.3, 1.0, 4.2)  # 后区实测低 1 dB
    detail = pair_residual(pair, APPROVED_MODEL)
    assert detail["expected_rear_minus_front_db"] == pytest.approx(-6.1, abs=1e-6)
    assert detail["observed_rear_minus_front_db"] == pytest.approx(-7.1, abs=1e-6)
    assert detail["residual_db"] == pytest.approx(-1.0, abs=1e-6)
    assert detail["sign"] == "negative"


def test_residual_zero_sign_is_tie():
    pair = _pair("P1", 1.0, 11.3, 1.0, 5.2)  # 与模型完全一致
    detail = pair_residual(pair)
    assert detail["residual_db"] == 0
    assert detail["sign"] == "zero"


def test_reverberation_difference_matters():
    # 后区混响更长时，模型本来就预期后区更差；扣掉这部分后余差归零不算变差。
    # front decay 0.7 -> 11.84；rear decay 2.4 -> 1.7；expected gap = -10.14。
    pair = _pair("P1", 0.7, 11.84, 2.4, 1.7)
    detail = pair_residual(pair)
    assert detail["expected_rear_minus_front_db"] == pytest.approx(-10.14, abs=1e-6)
    assert detail["residual_db"] == pytest.approx(0.0, abs=1e-6)
    verdict = judge_pairs([pair], alpha=0.05)
    assert verdict["significant"] is False and verdict["decision"] == "continue"


# ---------------------------------------------------------------- sign test ----

def test_sign_test_all_negative_is_highly_significant():
    residuals = [-1.0] * 10
    result = sign_test(residuals, 0.05)
    # 单侧 P = 2^-10 ≈ 0.0009766
    assert result.negative_count == 10
    assert result.n_nonzero == 10
    # p 值按 6 位小数发布，故用 1e-6 容差。
    assert result.p_value_one_sided == pytest.approx(2 ** -10, abs=1e-6)
    assert result.significant is True
    assert result.critical_negative == 9


def test_sign_test_balanced_is_not_significant():
    residuals = [-0.1] * 8 + [0.1] * 8
    result = sign_test(residuals, 0.05)
    assert result.negative_count == 8 and result.positive_count == 8
    # 单侧上尾 P(Bin(16,.5) >= 8) = (1 + C(16,8)/2^16 的对称中心) ≈ 0.598。
    assert result.p_value_one_sided == pytest.approx(0.59819, abs=1e-4)
    assert result.p_value_one_sided > 0.05
    assert result.significant is False
    assert result.critical_negative == 12


def test_sign_test_drops_zero_ties():
    result = sign_test([-1.0, -1.0, 0.0, +1.0], 0.05)
    assert result.zero_count == 1 and result.n_nonzero == 3
    # Binomial(3, .5) P(X>=2) = 0.5
    assert result.p_value_one_sided == pytest.approx(0.5, abs=1e-9)
    assert result.significant is False


def test_sign_test_alpha_threshold_changes_decision():
    # n=12、10 负：单侧 p=P(Bin(12,.5)>=10)=79/4096≈0.0193。
    # α=0.01 不显著（临界 11），α=0.05 显著（临界 10）；任何 α 都不得超过 5% 上限。
    residuals = [-1.0] * 10 + [1.0] * 2
    assert sign_test(residuals, 0.01).significant is False
    assert sign_test(residuals, 0.05).significant is True
    with pytest.raises(WalkthroughError):
        sign_test(residuals, 0.10)


def test_judge_maps_significant_to_stop_and_chinese_label():
    verdict = judge_pairs([_pair(f"P{i}", 1.0, 12.0, 1.0, 2.0) for i in range(12)], 0.05)
    # 这些配对后区比模型预期低很多 -> 全负。
    assert verdict["significant"] is True
    assert verdict["decision"] == "stop"
    assert verdict["verdict"] == "rear_degraded"
    assert verdict["should_stop"] is True and verdict["stop"] is True
    assert "叫停" in verdict["decision_label_zh"]
    assert len(verdict["residuals"]) == 12
    assert all(item["sign"] == "negative" for item in verdict["residuals"])


# ------------------------------------------------------------------- budget ----

def test_budget_cap_is_five_percent():
    assert validate_budget(0.05) == 0.05
    with pytest.raises(WalkthroughError):
        validate_budget(0.0501)
    with pytest.raises(WalkthroughError):
        validate_budget(0)
    with pytest.raises(WalkthroughError):
        validate_alpha(-0.1)
    assert NIGHT_FALSE_STOP_CAP == 0.05


def test_charge_accumulates_and_rejects_overrun():
    assert charge_alpha(0.05, 0.03, 0.01) == 0.04
    with pytest.raises(AlphaBudgetExhausted) as exc:
        charge_alpha(0.05, 0.04, 0.02)
    assert exc.value.remaining == pytest.approx(0.01, abs=1e-9)


def test_budget_ledger_is_append_only_and_non_refundable():
    ledger = BudgetLedger(0.05)
    ledger.charge(0.02, inspection_id="i1")
    ledger.charge(0.01, inspection_id="i2")
    assert ledger.consumed == pytest.approx(0.03)
    assert ledger.remaining == pytest.approx(0.02)
    assert len(ledger.charges) == 2
    assert ledger.can_charge(0.02) is True
    assert ledger.can_charge(0.021) is False
    with pytest.raises(AlphaBudgetExhausted):
        ledger.charge(0.021)
    # 撤单不退额：账本没有任何退款操作，已扣金额保持。
    assert ledger.consumed == pytest.approx(0.03)


def test_resolve_alpha_precedence_and_equal_slice():
    assert resolve_test_alpha(explicit=0.02) == 0.02
    assert resolve_test_alpha(alpha_per_test=0.0125) == 0.0125
    assert resolve_test_alpha(budget=0.05, planned_batches=4) == pytest.approx(0.0125)
    assert resolve_test_alpha() == 0.01


# ------------------------------------------------------------- normalization ----

def test_pair_input_accepts_nested_and_flat_shapes():
    nested = normalize_pairs([_pair("A", 1.0, 10.0, 1.2, 6.0)])
    flat = normalize_pairs([{
        "pair_id": "B",
        "front_decay_s": 1.0, "front_clarity_db": 10.0,
        "rear_decay_s": 1.2, "rear_clarity_db": 6.0,
    }])
    assert nested[0]["front"]["clarity_db"] == 10.0
    assert flat[0]["rear"]["decay_s"] == 1.2


def test_reading_rows_are_paired_by_pair_id():
    rows = [
        {"id": "r1", "pair_id": "P1", "seat_zone": "front", "decay_s": 1.0, "clarity_db": 11.0},
        {"id": "r2", "pair_id": "P1", "seat_zone": "rear", "decay_s": 1.1, "clarity_db": 5.0},
        {"id": "r3", "pair_id": "P2", "seat_zone": "front", "decay_s": 0.8, "clarity_db": 12.0},
        {"id": "r4", "pair_id": "P2", "seat_zone": "rear", "decay_s": 1.4, "clarity_db": 4.0},
    ]
    pairs = normalize_reading_rows(rows)
    assert {p["pair_id"] for p in pairs} == {"P1", "P2"}


def test_duplicate_pair_id_and_missing_zone_rejected():
    with pytest.raises(WalkthroughError):
        normalize_pairs([_pair("DUP", 1, 10, 1, 5), _pair("DUP", 1, 10, 1, 5)])
    with pytest.raises(WalkthroughError):
        normalize_reading_rows([
            {"id": "r1", "pair_id": "P1", "seat_zone": "front", "decay_s": 1.0, "clarity_db": 11.0},
        ])
    with pytest.raises(WalkthroughError):
        normalize_pairs([_pair("P1", 99.0, 10, 1, 5)])  # decay out of range


# ------------------------------------------------------------ fixture story ----

def test_demo_fixture_tells_the_operational_story():
    batches = {b["name"]: b for b in demo_batches()}
    healthy = judge_pairs(batches["walk-demo-healthy"]["pairs"], 0.05)
    degraded = judge_pairs(batches["walk-demo-rear-degraded"]["pairs"], 0.05)
    drop_a = judge_pairs(batches["walk-demo-small-drop-a"]["pairs"], 0.05)
    drop_b = judge_pairs(batches["walk-demo-small-drop-b"]["pairs"], 0.05)

    assert healthy["decision"] == "continue"
    assert degraded["decision"] == "stop"
    assert degraded["sign_test"]["p_value_one_sided"] < 0.001
    # 小落差单批不显著（早期揭批可能漏报）……
    assert drop_a["significant"] is False
    assert drop_b["significant"] is False

    # ……返场合批后配对数增加，小落差被检出。
    pooled = pooled_judgment([
        {"id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "name": "a",
         "pairs": batches["walk-demo-small-drop-a"]["pairs"]},
        {"id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "name": "b",
         "pairs": batches["walk-demo-small-drop-b"]["pairs"]},
    ], 0.05)
    assert pooled["mode"] == "pooled"
    assert pooled["pair_count"] == 48
    assert pooled["significant"] is True
    assert pooled["decision"] == "stop"
    assert pooled["sign_test"]["p_value_one_sided"] <= 0.05


def test_alias_modules_expose_same_core():
    assert sealing.judge_pairs is judge_pairs
    assert walk_check.judge_pairs is judge_pairs
    assert sealing.sign_test is sign_test


def test_schema_aliases_and_bounds():
    from src.schemas.walkthrough import InspectionCreate, SessionCreate

    session = SessionCreate.model_validate({"budget": 0.05, "batch_count": 5})
    assert session.alpha_budget == 0.05 and session.planned_batches == 5
    with pytest.raises(ValidationError):
        SessionCreate.model_validate({"alpha_budget": 0.06})
    inspection = InspectionCreate.model_validate({
        "session": "00000000-0000-0000-0000-000000000001",
        "batch_ids": [
            "00000000-0000-0000-0000-000000000002",
            "00000000-0000-0000-0000-000000000003",
            "00000000-0000-0000-0000-000000000002",
        ],
        "significance": 0.01,
    })
    ids = inspection.normalized_batch_ids()
    assert len(ids) == 2  # 重复引用去重
    assert inspection.alpha == 0.01
    with pytest.raises(ValidationError):
        InspectionCreate.model_validate({
            "session_id": "00000000-0000-0000-0000-000000000001",
            "batch_id": "00000000-0000-0000-0000-000000000002",
            "alpha": 0.5,
        })
