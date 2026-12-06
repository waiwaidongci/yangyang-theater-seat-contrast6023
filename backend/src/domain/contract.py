"""Input contract for 巡演座位分区对比."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-theater-seat-contrast'
TITLE = '巡演座位分区对比'
METHOD = 'Helmert 对比编码'
TEAM = '巡演团队的三人声场联调组'
WORKFLOW = '卸车后按座区登记语音清晰度，前沿、中场、后沿和侧楼层各有缺席测点。原表以任意基准区比较，基线一换差值命名就错，房间衰减对后区的作用又被主效应掩盖。'
DOWNSTREAM = '交接 Helmert 座区对比、混响交互项、各区与前序座区的平均差和稀疏测点复核名单。'
RESOURCE = 'seat-speech-probes'
SAMPLE_FILE = 'tour-venue-speech-v25.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'zone_mean_gap_db'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    seat_zone: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    decay_s: float = Field(ge=0.1, le=8)
    clarity_db: float = Field(ge=-30, le=40)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    minimum_zone_size: int = Field(8, ge=3, le=30)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
