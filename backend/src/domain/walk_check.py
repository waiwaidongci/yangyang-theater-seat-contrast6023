"""走台余差检验的另一命名入口（night walk check 别名模块）。"""
from src.domain.walkthrough import (  # noqa: F401
    APPROVED_MODEL,
    APPROVED_MODEL_VERSION,
    DEFAULT_ALPHA_BUDGET,
    NIGHT_FALSE_STOP_CAP,
    AlphaBudgetExhausted,
    BudgetLedger,
    WalkthroughError,
    charge_alpha,
    compute_residuals,
    judge_pairs,
    pooled_judgment,
    resolve_test_alpha,
    sign_test,
    validate_budget,
)

night_check = judge_pairs
check_walk_batch = judge_pairs
false_stop_budget = BudgetLedger
