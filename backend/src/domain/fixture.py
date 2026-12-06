"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    zone = (i * 7) % 4
    decay = rng.uniform(0.7, 2.25)
    clarity = 13.1 - zone * 2.7 - (1.8 + 0.35 * zone) * decay + rng.normal(0.0, 0.58)
    return {"seat_zone": ("front", "center", "rear", "balcony")[zone], "decay_s": decay, "clarity_db": clarity}


def sample_rows():
    rng = np.random.default_rng(757)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"theater-se-{i + 1:03d}", **values})
    return rows
