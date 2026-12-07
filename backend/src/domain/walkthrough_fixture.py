"""走台演示用的确定性前后区配对读数。

数据由获批模型的系数反向生成：健康批次的余差围绕 0；变差批次给后区叠加固定
清晰度损失（dB，负值）。种子固定，保证演示与测试可复现。
"""
from __future__ import annotations

import numpy as np

from src.domain.walkthrough import APPROVED_MODEL

SEED = 261107


def _pair(rng: np.random.Generator, index: int, *, rear_loss_db: float,
          noise_sigma: float = 0.32) -> dict:
    front_decay = float(rng.uniform(0.7, 2.2))
    rear_decay = float(rng.uniform(0.8, 2.4))
    front_clarity = APPROVED_MODEL.predicted_clarity("front", front_decay) + float(
        rng.normal(0.0, noise_sigma))
    rear_clarity = (
        APPROVED_MODEL.predicted_clarity("rear", rear_decay)
        + rear_loss_db
        + float(rng.normal(0.0, noise_sigma))
    )
    return {
        "pair_id": f"WP-{index:04d}",
        "front": {
            "decay_s": round(front_decay, 3),
            "clarity_db": round(front_clarity, 3),
        },
        "rear": {
            "decay_s": round(rear_decay, 3),
            "clarity_db": round(rear_clarity, 3),
        },
    }


def health_batch(name: str = "walk-demo-healthy", pairs: int = 16, seed: int = SEED) -> dict:
    """余差无系统偏移：符号大致对半，检验不应叫停。"""
    rng = np.random.default_rng(seed)
    return {"name": name,
            "pairs": [_pair(rng, i + 1, rear_loss_db=0.0, noise_sigma=0.58) for i in range(pairs)],
            "expect": "continue"}


def degraded_batch(name: str = "walk-demo-rear-degraded", pairs: int = 14,
                   loss_db: float = -2.4, seed: int = SEED + 1) -> dict:
    """后区明显变差：绝大多数余差为负，单批即应显著叫停。"""
    rng = np.random.default_rng(seed)
    return {"name": name,
            "pairs": [_pair(rng, i + 1, rear_loss_db=loss_db, noise_sigma=0.58) for i in range(pairs)],
            "expect": "stop"}


def small_drop_batch(name: str = "walk-demo-small-drop-a", pairs: int = 24,
                     loss_db: float = -0.35, seed: int = SEED + 2) -> dict:
    """小落差批次：单批符号检验通常不显著，与姊妹批合批后更易测出。"""
    rng = np.random.default_rng(seed)
    return {"name": name,
            "pairs": [_pair(rng, i + 1, rear_loss_db=loss_db, noise_sigma=0.58) for i in range(pairs)],
            "expect": "borderline"}


def small_drop_batch_b(name: str = "walk-demo-small-drop-b", pairs: int = 24,
                        loss_db: float = -0.35, seed: int = SEED + 3) -> dict:
    rng = np.random.default_rng(seed)
    return {"name": name,
            "pairs": [_pair(rng, i + 1, rear_loss_db=loss_db, noise_sigma=0.58) for i in range(pairs)],
            "expect": "borderline"}


def demo_batches() -> list[dict]:
    return [
        health_batch(),
        degraded_batch(),
        small_drop_batch(),
        small_drop_batch_b(),
    ]
