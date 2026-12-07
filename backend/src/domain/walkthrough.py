"""走台前后区配对读数的余差检验与整晚误停额度（alpha 预算）。

业务规则（巡演声场联调组走台交接）：

* 每批封存相互独立的前区/后区配对读数（``front`` / ``rear`` 两条同对记录，
  各自带实测混响 ``decay_s`` 与清晰度 ``clarity_db``）。
* 使用**获批模型**扣除实测混响下前后区“本应存在”的清晰度差，得到每对的余差。
  余差为负表示后区清晰度低于获批模型的预期，即后区变差的方向。
* 按余差符号做单侧二项符号检验（sign test）：负号过多才显著，显著才叫停检修。
* 整晚所有检验使用的显著性水平之和不得超过夜场误停额度（默认且上限 0.05），
  这是 Bonferroni 族系错误率保证：``sum(alpha_i) <= 0.05`` 时整晚至少一次
  误停的概率不超过 5%。额度在拆封前先定；扣减是 append-only 流水，撤单不退、
  重试回读不重复扣。

本模块全部为纯函数/不可变数据，不依赖 PostgreSQL 或 Redis，可直接单测。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from scipy.stats import binom

from src.domain.numeric import number

#: 整晚误停概率上限（题面硬约束：不超过 5%）。
NIGHT_FALSE_STOP_CAP = 0.05
#: 未显式给额度时，夜场默认申报的误停额度。
DEFAULT_ALPHA_BUDGET = 0.05
#: 单次检验允许申报的最大显著性水平（不可能超过整晚额度上限）。
MAX_TEST_ALPHA = 0.05
#: 未声明分批数、也未给每检切片时，单次揭批使用的保守默认水平。
DEFAULT_TEST_ALPHA = 0.01
#: 获批模型版本（团队验收并冻结的混响校正模型）。
APPROVED_MODEL_VERSION = "approved-clarity-v1"

FRONT = "front"
REAR = "rear"
ZONES = (FRONT, REAR)

#: 叫停 / 继续的规范取值。
DECISION_STOP = "stop"
DECISION_CONTINUE = "continue"
VERDICT_DEGRADED = "rear_degraded"
VERDICT_WITHIN = "within_expected"

SIGN_NEGATIVE = "negative"
SIGN_POSITIVE = "positive"
SIGN_ZERO = "zero"


class WalkthroughError(ValueError):
    """走台检验输入或额度不满足契约。"""


class AlphaBudgetExhausted(WalkthroughError):
    """本次夜场额度不足以支付所申报的检验水平。"""

    def __init__(self, budget: float, consumed: float, requested: float):
        self.budget = round(float(budget), 6)
        self.consumed = round(float(consumed), 6)
        self.requested = round(float(requested), 6)
        self.remaining = round(max(0.0, self.budget - self.consumed), 6)
        super().__init__(
            f"False-stop budget exhausted: budget={self.budget:.4f}, "
            f"consumed={self.consumed:.4f}, requested={self.requested:.4f}, "
            f"remaining={self.remaining:.4f}."
        )


@dataclass(frozen=True)
class ZoneClarityModel:
    """获批的单区线性清晰度模型：``clarity = intercept + decay_slope * decay_s``。

    系数来自项目验收的 v25 合成声场关系（与 Helmert/混响拟合所恢复的
    前区/后区主效应和混响交互一致），作为走台检验的冻结基准，不随批次重拟合。
    """

    version: str
    coefficients: Mapping[str, tuple[float, float]]

    def predicted_clarity(self, zone: str, decay_s: float) -> float:
        if zone not in self.coefficients:
            raise WalkthroughError(f"Approved model has no coefficients for zone {zone!r}.")
        intercept, slope = self.coefficients[zone]
        return float(intercept) + float(slope) * float(decay_s)

    def expected_rear_minus_front(self, front_decay: float, rear_decay: float) -> float:
        """实测混响下“应有”的后区−前区清晰度差（dB）。"""
        return (
            self.predicted_clarity(REAR, rear_decay)
            - self.predicted_clarity(FRONT, front_decay)
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "formula": "clarity_db = intercept_db + decay_slope_db_per_s * decay_s",
            "zones": {
                zone: {"intercept_db": number(intercept), "decay_slope_db_per_s": number(slope)}
                for zone, (intercept, slope) in self.coefficients.items()
            },
        }


#: 获批模型：前区 13.10 − 1.80·decay；后区 7.70 − 2.50·decay。
APPROVED_MODEL = ZoneClarityModel(
    version=APPROVED_MODEL_VERSION,
    coefficients={
        FRONT: (13.1, -1.8),
        "center": (10.4, -2.15),
        REAR: (7.7, -2.5),
        "balcony": (5.0, -2.85),
    },
)


def validate_alpha(value: Any, *, field: str = "alpha", cap: float = MAX_TEST_ALPHA) -> float:
    """校验显著性水平：有限实数且 ``0 < alpha <= cap``。"""
    try:
        alpha = float(value)
    except (TypeError, ValueError) as exc:
        raise WalkthroughError(f"{field} must be a number.") from exc
    if not math.isfinite(alpha) or alpha <= 0 or alpha > cap + 1e-12:
        raise WalkthroughError(f"{field} must be in (0, {cap:g}].")
    return round(alpha, 6)


def validate_budget(value: Any = DEFAULT_ALPHA_BUDGET) -> float:
    """夜场误停额度：正数且不得超过整晚 5% 的硬上限。"""
    return validate_alpha(value, field="alpha_budget", cap=NIGHT_FALSE_STOP_CAP)


def equal_slice(budget: float, planned_batches: int) -> float:
    """把整晚额度按计划批次数等分（Bonferroni 切片）。"""
    if not isinstance(planned_batches, int) or isinstance(planned_batches, bool) or planned_batches < 1:
        raise WalkthroughError("planned_batches must be a positive integer.")
    return round(validate_budget(budget) / planned_batches, 6)


def resolve_test_alpha(
    *,
    explicit: float | None = None,
    budget: float = DEFAULT_ALPHA_BUDGET,
    alpha_per_test: float | None = None,
    planned_batches: int | None = None,
    default: float = DEFAULT_TEST_ALPHA,
) -> float:
    """决定本次检验使用的单侧显著性水平。

    优先级：请求显式 ``alpha`` > 夜场固定每检切片 ``alpha_per_test`` >
    ``budget / planned_batches`` 等分 > 保守默认 ``0.01``。
    """
    if explicit is not None:
        return validate_alpha(explicit, field="alpha")
    if alpha_per_test is not None:
        return validate_alpha(alpha_per_test, field="alpha_per_test")
    if planned_batches:
        return equal_slice(budget, planned_batches)
    return validate_alpha(default, field="default_alpha")


def charge_alpha(budget: float, consumed: float, alpha: float) -> float:
    """登记一次扣额后的累计已用水平；超额度时抛 :class:`AlphaBudgetExhausted`。"""
    budget = validate_budget(budget)
    consumed = max(0.0, float(consumed))
    alpha = validate_alpha(alpha)
    new_consumed = round(consumed + alpha, 6)
    if new_consumed > budget + 1e-9:
        raise AlphaBudgetExhausted(budget, consumed, alpha)
    return new_consumed


def remaining_alpha(budget: float, consumed: float) -> float:
    return round(max(0.0, validate_budget(budget) - max(0.0, float(consumed))), 6)


class BudgetLedger:
    """夜场误停额度的纯内存流水账本（持久层 ``walk_budget_charges`` 与其对应）。

    扣额只增不减：撤单不退款、重试回读不再扣（重试由持久层按检验唯一键回放）。
    """

    def __init__(self, budget: float = DEFAULT_ALPHA_BUDGET, consumed: float = 0.0):
        self.budget = validate_budget(budget)
        self.consumed = round(max(0.0, float(consumed)), 6)
        if self.consumed > self.budget + 1e-9:
            raise AlphaBudgetExhausted(self.budget, 0.0, self.consumed)
        self.charges: list[dict[str, Any]] = []

    @property
    def remaining(self) -> float:
        return remaining_alpha(self.budget, self.consumed)

    def charge(self, alpha: float, *, reason: str = "unseal_judgment",
               inspection_id: str | None = None) -> dict[str, Any]:
        alpha = validate_alpha(alpha)
        new_consumed = charge_alpha(self.budget, self.consumed, alpha)
        self.consumed = new_consumed
        entry = {"alpha_charged": alpha, "consumed_after": self.consumed,
                 "remaining_after": self.remaining, "reason": reason,
                 "inspection_id": inspection_id}
        self.charges.append(entry)
        return entry

    def can_charge(self, alpha: float) -> bool:
        try:
            validate_alpha(alpha)
            return self.consumed + alpha <= self.budget + 1e-9
        except WalkthroughError:
            return False


# 预算语义别名。
allocate_alpha = resolve_test_alpha
spend_alpha = charge_alpha
new_budget_ledger = BudgetLedger


# ---------------------------------------------------------------------------
# 配对读数与余差
# ---------------------------------------------------------------------------


def _reading(value: Mapping[str, Any], role: str) -> tuple[float, float]:
    """从一条前/后区读数取 ``(decay_s, clarity_db)``，兼容常见别名。"""
    decay = value.get("decay_s", value.get("decay", value.get("rt60", value.get("reverb_s"))))
    clarity = value.get("clarity_db", value.get("clarity", value.get("c80_db", value.get("clarity"))))
    if decay is None or clarity is None:
        raise WalkthroughError(f"{role} reading requires decay_s and clarity_db.")
    decay_f = float(decay)
    clarity_f = float(clarity)
    if not math.isfinite(decay_f) or not math.isfinite(clarity_f):
        raise WalkthroughError(f"{role} reading must be finite.")
    if not (0.1 <= decay_f <= 8):
        raise WalkthroughError(f"{role} decay_s must be within 0.1–8 seconds.")
    if not (-30 <= clarity_f <= 40):
        raise WalkthroughError(f"{role} clarity_db must be within -30–40 dB.")
    return decay_f, clarity_f


def normalize_pair(pair: Mapping[str, Any], index: int = 0) -> dict[str, Any]:
    """把多种配对入参形态规范化为 ``{pair_id, front:{...}, rear:{...}}``。

    支持：

    * 规范嵌套形态 ``{"pair_id": "P1", "front": {"decay_s":..,"clarity_db":..},
      "rear": {...}}``；
    * 扁平形态 ``front_decay_s/front_clarity_db/rear_decay_s/rear_clarity_db``
      （也接受 ``front_decay`` / ``front_clarity`` 等别名）；
    * 两条分区记录形态由 :func:`normalize_reading_rows` 先行配对。
    """
    pair_id = str(pair.get("pair_id", pair.get("id", f"P{index + 1:03d}")))
    if not pair_id or len(pair_id) > 48:
        raise WalkthroughError(f"pair_id at position {index} must be 1–48 characters.")

    front = pair.get(FRONT)
    rear = pair.get(REAR)
    if isinstance(front, Mapping) and isinstance(rear, Mapping):
        fd, fc = _reading(front, "front")
        rd, rc = _reading(rear, "rear")
    else:
        def pick(prefix: str, *names: str) -> Any:
            for name in names:
                if f"{prefix}_{name}" in pair:
                    return pair[f"{prefix}_{name}"]
            return None

        fd_v = pick(FRONT, "decay_s", "decay", "rt60", "reverb_s")
        fc_v = pick(FRONT, "clarity_db", "clarity", "c80_db")
        rd_v = pick(REAR, "decay_s", "decay", "rt60", "reverb_s")
        rc_v = pick(REAR, "clarity_db", "clarity", "c80_db")
        if None in (fd_v, fc_v, rd_v, rc_v):
            raise WalkthroughError(
                f"Pair {pair_id!r} must provide nested front/rear readings or flat "
                "front_decay_s/front_clarity_db/rear_decay_s/rear_clarity_db."
            )
        fd, fc = _reading({"decay_s": fd_v, "clarity_db": fc_v}, "front")
        rd, rc = _reading({"decay_s": rd_v, "clarity_db": rc_v}, "rear")

    return {
        "pair_id": pair_id,
        FRONT: {"decay_s": number(fd), "clarity_db": number(fc)},
        REAR: {"decay_s": number(rd), "clarity_db": number(rc)},
    }


def normalize_pairs(pairs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    if not pairs:
        raise WalkthroughError("At least one front/rear paired reading is required.")
    normalized = [normalize_pair(pair, i) for i, pair in enumerate(pairs)]
    ids = [pair["pair_id"] for pair in normalized]
    if len(set(ids)) != len(ids):
        raise WalkthroughError("pair_id must be unique within a sealed batch.")
    return normalized


def normalize_reading_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """把复用观测表字段的分区行（``pair_id`` + ``seat_zone``）配成对。"""
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        pair_id = str(row.get("pair_id") or row.get("id"))
        zone = str(row.get("seat_zone", row.get("zone", ""))).strip().lower()
        if zone not in ZONES:
            raise WalkthroughError(f"Paired readings only support seat_zone 'front'/'rear', got {zone!r}.")
        decay, clarity = _reading(row, zone)
        bucket = grouped.setdefault(pair_id, {"pair_id": pair_id})
        if zone in bucket:
            raise WalkthroughError(f"Pair {pair_id!r} has duplicate {zone} readings.")
        bucket[zone] = {"decay_s": number(decay), "clarity_db": number(clarity)}
    pairs = []
    for pair_id, bucket in grouped.items():
        if FRONT not in bucket or REAR not in bucket:
            raise WalkthroughError(f"Pair {pair_id!r} must contain both a front and a rear reading.")
        pairs.append(bucket)
    return normalize_pairs(pairs)


def pair_residual(pair: Mapping[str, Any], model: ZoneClarityModel = APPROVED_MODEL) -> dict[str, Any]:
    """计算单对余差与符号。

    ``residual_db = (实测后−前清晰度差) − 获批模型在实测混响下的应有差``。
    负值意味着后区相对前区比模型预期更差。
    """
    front = pair[FRONT]
    rear = pair[REAR]
    observed_gap = float(rear["clarity_db"]) - float(front["clarity_db"])
    expected_gap = model.expected_rear_minus_front(
        float(front["decay_s"]), float(rear["decay_s"])
    )
    residual = observed_gap - expected_gap
    residual_r = number(residual)
    if residual_r < 0:
        sign = SIGN_NEGATIVE
    elif residual_r > 0:
        sign = SIGN_POSITIVE
    else:
        sign = SIGN_ZERO
    return {
        "pair_id": pair["pair_id"],
        "front_decay_s": number(front["decay_s"]),
        "rear_decay_s": number(rear["decay_s"]),
        "front_clarity_db": number(front["clarity_db"]),
        "rear_clarity_db": number(rear["clarity_db"]),
        "observed_rear_minus_front_db": number(observed_gap),
        "expected_rear_minus_front_db": number(expected_gap),
        "residual_db": residual_r,
        "sign": sign,
    }


def residual_signs(residuals: Sequence[Mapping[str, Any] | float]) -> list[int]:
    """把余差（字典或数值）转成符号序列：负=−1，零=0，正=+1。"""
    signs = []
    for item in residuals:
        value = item["residual_db"] if isinstance(item, Mapping) else item
        value = float(value)
        signs.append(-1 if value < 0 else (1 if value > 0 else 0))
    return signs


# ---------------------------------------------------------------------------
# 符号检验与裁决
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SignTestResult:
    n_pairs: int
    n_nonzero: int
    negative_count: int
    positive_count: int
    zero_count: int
    p_value_one_sided: float
    p_value_two_sided: float
    critical_negative: int
    significant: bool
    alpha: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "test": "binomial_sign_test",
            "method": "exact_binomial_sign_test",
            "alternative": "rear_worse_more_negative_residuals",
            "alpha": self.alpha,
            "n_pairs": self.n_pairs,
            "n_nonzero": self.n_nonzero,
            "negative_count": self.negative_count,
            "positive_count": self.positive_count,
            "zero_count": self.zero_count,
            "statistic_negative": self.negative_count,
            "p_value": self.p_value_one_sided,
            "p_value_one_sided": self.p_value_one_sided,
            "p_value_two_sided": self.p_value_two_sided,
            "critical_negative": self.critical_negative,
            "critical_count": self.critical_negative,
            "significant": self.significant,
        }


def sign_test(
    residuals: Sequence[float | Mapping[str, Any]],
    alpha: float = DEFAULT_TEST_ALPHA,
    *,
    model: ZoneClarityModel | None = None,
) -> SignTestResult:
    """对余差做单侧符号检验。

    原假设 H0：余差正负等概率（后区没有系统性变差）。负号过多支持“后区变差”。
    精确单侧 p = P(Bin(n_nonzero, 0.5) >= n_negative)；零余差按符号检验惯例剔除。
    """
    alpha = validate_alpha(alpha, field="alpha")
    signs = residual_signs(residuals)
    n_pairs = len(signs)
    neg = sum(1 for s in signs if s < 0)
    pos = sum(1 for s in signs if s > 0)
    zero = sum(1 for s in signs if s == 0)
    n_nonzero = neg + pos

    if n_nonzero == 0:
        p_one = 1.0
        p_two = 1.0
        critical = n_nonzero + 1  # 不可能达到
        significant = False
    else:
        # 负号计数 k 越大越支持后区变差。
        p_one = float(binom.sf(neg - 1, n_nonzero, 0.5))
        # 双侧：取尾部概率的两倍（截断到 1），与 binomtest 双侧一致的保守口径。
        p_two = min(1.0, 2.0 * min(p_one, float(binom.cdf(neg, n_nonzero, 0.5))))
        critical = next(
            (k for k in range(0, n_nonzero + 1)
             if float(binom.sf(k - 1, n_nonzero, 0.5)) <= alpha + 1e-12),
            n_nonzero + 1,
        )
        significant = p_one <= alpha + 1e-12 or neg >= critical

    return SignTestResult(
        n_pairs=n_pairs, n_nonzero=n_nonzero, negative_count=neg, positive_count=pos,
        zero_count=zero, p_value_one_sided=number(p_one), p_value_two_sided=number(p_two),
        critical_negative=critical, significant=bool(significant), alpha=alpha,
    )


def _paired_t_diagnostic(residual_values: Sequence[float]) -> dict[str, Any]:
    """配对 t 检验仅作诊断（裁决以余差符号检验为准）。"""
    n = len(residual_values)
    if n < 2:
        return {"t_statistic": None, "p_value_one_sided": None, "mean_residual_db": None,
                "median_residual_db": None, "std_residual_db": None}
    mean = sum(residual_values) / n
    var = sum((v - mean) ** 2 for v in residual_values) / (n - 1)
    std = math.sqrt(var)
    median = float(sorted(residual_values)[n // 2]) if n % 2 else (
        (sorted(residual_values)[n // 2 - 1] + sorted(residual_values)[n // 2]) / 2)
    if std == 0:
        t_stat = 0.0 if mean == 0 else -math.inf if mean < 0 else math.inf
        p_one = 1.0 if mean >= 0 else 0.0
    else:
        t_stat = mean / (std / math.sqrt(n))
        # 单侧 H1：均值余差 < 0（后区变差）。
        from scipy.stats import t as t_dist
        p_one = float(t_dist.cdf(t_stat, df=n - 1))
    return {
        "t_statistic": number(t_stat) if math.isfinite(t_stat) else None,
        "p_value_one_sided": number(p_one),
        "mean_residual_db": number(mean),
        "median_residual_db": number(median),
        "std_residual_db": number(std),
    }


def judge_pairs(
    pairs: Sequence[Mapping[str, Any]],
    alpha: float = DEFAULT_TEST_ALPHA,
    *,
    model: ZoneClarityModel = APPROVED_MODEL,
    batch_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """封存配对读数 → 余差明细 + 符号检验 + 叫停/继续裁决（纯函数）。"""
    normalized = normalize_pairs(pairs)
    detailed = [pair_residual(pair, model) for pair in normalized]
    test = sign_test(detailed, alpha, model=model)
    values = [item["residual_db"] for item in detailed]
    diagnostic = _paired_t_diagnostic(values)

    significant = test.significant
    decision = DECISION_STOP if significant else DECISION_CONTINUE
    verdict = VERDICT_DEGRADED if significant else VERDICT_WITHIN
    return {
        "schema": "walkthrough.verdict.v1",
        "model_version": model.version,
        "model": model.as_dict(),
        "alpha": test.alpha,
        "alpha_allocation": test.alpha,
        "test": "paired_residual_sign_test",
        "decision": decision,
        "verdict": verdict,
        "outcome": "halt_and_repair_before_teardown" if significant else "continue_walkthrough",
        "action": "call_stop_repair_rear_zone" if significant else "no_stop_continue",
        "should_stop": significant,
        "stop": significant,
        "significant": significant,
        "decision_label_zh": "显著：叫停并检修后区" if significant else "不显著：继续走台",
        "direction": "negative_residual_rear_worse",
        "batch_ids": [str(b) for b in (batch_ids or [])],
        "batch_count": len(set(str(b) for b in (batch_ids or []))) or 1,
        "pair_count": test.n_pairs,
        "residuals": detailed,
        "sign_test": test.as_dict(),
        "statistics": diagnostic,
        "threshold_rule": (
            f"one-sided exact sign test p={test.p_value_one_sided} <= alpha={test.alpha} "
            f"(negative={test.negative_count}, critical>={test.critical_negative})"
        ),
        "family_wise_note": (
            "Each inspection charges its declared alpha to the night false-stop budget; "
            "sum of charged alphas <= budget <= 0.05 keeps the all-night false-stop "
            "probability at or below 5% (Bonferroni)."
        ),
    }


# 语义别名：方便以不同术语引用同一核心入口。
evaluate_pairs = judge_pairs
inspect_pairs = judge_pairs
check_rear_degradation = judge_pairs
evaluate_walk_batch = judge_pairs
analyze_pairs = judge_pairs
analyze_batch = judge_pairs
test_rear_zone = judge_pairs
rear_degradation_verdict = judge_pairs
run_sign_test = sign_test
significance_test = sign_test
binomial_sign_test = sign_test


def compute_residuals(pairs: Sequence[Mapping[str, Any]], model: ZoneClarityModel = APPROVED_MODEL) -> list[dict[str, Any]]:
    """规范化配对并逐条计算余差。"""
    return [pair_residual(pair, model) for pair in normalize_pairs(pairs)]


def pooled_judgment(
    batches: Sequence[Mapping[str, Any]],
    alpha: float = DEFAULT_TEST_ALPHA,
    *,
    model: ZoneClarityModel = APPROVED_MODEL,
) -> dict[str, Any]:
    """合批检验：把多个**尚未拆封**批次的配对余差合并后做一次符号检验。

    合批增加配对数，对小落差更有检出力（返场合批场景）。调用方负责保证这些批次
    此前没有被任何检验用过（账本唯一约束在持久层强制）。
    """
    all_pairs: list[dict[str, Any]] = []
    batch_ids: list[str] = []
    per_batch = []
    for batch in batches:
        batch_id = str(batch.get("id", batch.get("batch_id", "")))
        raw_pairs = batch.get("pairs", batch.get("normalized_pairs", []))
        normalized = normalize_pairs(raw_pairs)
        details = [pair_residual(pair, model) for pair in normalized]
        bt = sign_test(details, alpha)
        per_batch.append({
            "batch_id": batch_id,
            "name": batch.get("name"),
            "pair_count": len(details),
            "negative_count": bt.negative_count,
            "positive_count": bt.positive_count,
            "zero_count": bt.zero_count,
            "mean_residual_db": _paired_t_diagnostic([d["residual_db"] for d in details])["mean_residual_db"],
        })
        for pair in normalized:
            tagged = dict(pair)
            tagged["batch_id"] = batch_id
            # 合批后 pair_id 只在批内唯一；加批次前缀保证合并列表内唯一可追溯。
            tagged["source_pair_id"] = pair["pair_id"]
            tagged["pair_id"] = f"{batch_id}-{pair['pair_id']}"[:48]
            all_pairs.append(tagged)
        if batch_id:
            batch_ids.append(batch_id)
    verdict = judge_pairs(all_pairs, alpha, model=model, batch_ids=batch_ids)
    verdict["mode"] = "pooled"
    verdict["per_batch"] = per_batch
    return verdict


def early_judgment(pairs: Sequence[Mapping[str, Any]], alpha: float = DEFAULT_TEST_ALPHA,
                    *, model: ZoneClarityModel = APPROVED_MODEL) -> dict[str, Any]:
    """拆台前单批即揭即判（早检，赶得上检修）。"""
    verdict = judge_pairs(pairs, alpha, model=model)
    verdict["mode"] = "early_single_batch"
    return verdict
