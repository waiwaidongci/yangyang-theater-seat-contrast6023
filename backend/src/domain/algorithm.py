"""Encode successive seat-zone contrasts and their reverberation interactions."""
from collections import Counter

import numpy as np
from scipy.linalg import helmert
from sklearn.linear_model import Ridge

from src.domain.numeric import matrix, number


ZONES = ("front", "center", "rear", "balcony")
INDEX = {zone: i for i, zone in enumerate(ZONES)}
CONTRASTS = ("center_vs_front", "rear_vs_front_center", "balcony_vs_floor")


def evaluate(rows, params):
    unknown = sorted({row["seat_zone"] for row in rows} - set(INDEX))
    if unknown:
        raise ValueError(f"Unknown seat zones: {', '.join(unknown[:5])}.")
    zones = [row["seat_zone"] for row in rows]
    counts = Counter(zones)
    observed_zones = [zone for zone in ZONES if counts[zone] > 0]
    if len(observed_zones) < 2:
        raise ValueError("Provide clarity measurements from at least two distinct seat zones.")
    # Set positive contrast toward the newly introduced zone.
    coding = -helmert(len(ZONES)).T
    seat_matrix = coding[[INDEX[zone] for zone in zones]]
    decay, clarity = matrix(rows, ("decay_s", "clarity_db")).T
    # Center at the batch median, so zone gaps describe an actual reference decay time.
    baseline_decay = np.median(decay)
    centered_decay = decay - baseline_decay
    inputs = np.column_stack([seat_matrix, centered_decay, seat_matrix * centered_decay[:, None]])
    model = Ridge(alpha=0.25).fit(inputs, clarity)
    fitted = model.predict(inputs)
    zone_baselines = model.intercept_ + coding @ model.coef_[:len(CONTRASTS)]
    differences = {}
    for i, zone in enumerate(ZONES):
        previous = [zone_baselines[j] for j in range(i) if counts[ZONES[j]] > 0]
        differences[zone] = zone_baselines[i] - np.mean(previous) if previous else 0.0
    errors = clarity - fitted
    review_gap = max(1.6, float(2.75 * np.median(np.abs(errors - np.median(errors)))))
    records = []
    for i, row in enumerate(rows):
        zone = row["seat_zone"]
        records.append({
            "id": row["id"], "seat_zone": zone, "zone_mean_gap_db": number(differences[zone]),
            **dict(zip(CONTRASTS, map(number, seat_matrix[i]))),
            **{f"{key}_decay": number(value * centered_decay[i])
               for key, value in zip(CONTRASTS, seat_matrix[i])},
            "clarity_residual_db": number(errors[i]),
            "review": bool(counts[zone] < params.minimum_zone_size or abs(errors[i]) > review_gap),
        })
    return {
        "metrics": {
            "supported_zone_share": number(sum(counts[z] >= params.minimum_zone_size for z in ZONES) / len(ZONES)),
            "clarity_fit_mae_db": number(np.mean(np.abs(errors))),
        },
        "diagnostics": {
            "zone_order": list(ZONES), "zone_counts": {zone: counts[zone] for zone in ZONES},
            "contrast_weights": {zone: dict(zip(CONTRASTS, map(number, coding[i]))) for i, zone in enumerate(ZONES)},
            "baseline_decay_seconds": number(baseline_decay),
            "reference_clarity_by_zone": {zone: number(zone_baselines[INDEX[zone]]) for zone in observed_zones},
            "review_residual_db": number(review_gap), "minimum_zone_size": params.minimum_zone_size,
        },
        "records": records,
    }
