"""Handoff criterion for 巡演座位分区对比."""


RULE = {"metric": 'supported_zone_share', "operator": '>=', "threshold": 0.8,
        "success_action": 'publish_seat_zone_contrasts', "fallback_action": 'remeasure_sparse_seating_zones'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
