"""封存批次拆封检验的领域入口（命名别名模块）。

规范实现位于 :mod:`src.domain.walkthrough`；本模块把同一套纯规则以
“封存/拆封（sealing）”术语再导出，便于按交接语言引用。
"""
from src.domain.walkthrough import (  # noqa: F401
    APPROVED_MODEL,
    APPROVED_MODEL_VERSION,
    DEFAULT_ALPHA_BUDGET,
    DEFAULT_TEST_ALPHA,
    NIGHT_FALSE_STOP_CAP,
    AlphaBudgetExhausted,
    BudgetLedger,
    SignTestResult,
    WalkthroughError,
    ZoneClarityModel,
    charge_alpha,
    compute_residuals,
    early_judgment,
    judge_pairs,
    normalize_pair,
    normalize_pairs,
    normalize_reading_rows,
    pair_residual,
    pooled_judgment,
    remaining_alpha,
    resolve_test_alpha,
    sign_test,
    validate_alpha,
    validate_budget,
)

# 动词化别名。
unseal_and_judge = judge_pairs
open_sealed_batch = judge_pairs
sealed_batch_verdict = judge_pairs
