"""装载走台演示：三个角色账号（由 seed_demo 负责）+ 四批确定性前后区配对读数。

用法（在 backend/ 下）：
    DATABASE_URL=postgresql://lab:lab@localhost:5432/lab \
    JWT_SECRET=... DEMO_PASSWORD=Local-theater-2026! \
    /opt/solo2611/python/bin/python -m scripts.seed_walkthrough_demo

重复执行幂等：同名同内容返回同一批次。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config import settings  # noqa: E402
from src.database import migrate, pool  # noqa: E402
from src.domain.walkthrough_fixture import demo_batches  # noqa: E402
from src.models import users  # noqa: E402
from src.schemas.walkthrough import BatchSealInput  # noqa: E402
from src.security import password_digest  # noqa: E402
from src.services import walkthrough as service  # noqa: E402

DEMO_PASSWORD = "Local-theater-2026!"


def seed():
    password = settings.demo_password or DEMO_PASSWORD
    if len(password) < 12:
        raise RuntimeError("DEMO_PASSWORD must contain at least 12 characters.")
    migrate()
    with pool.connection() as conn:
        for role in ("analyst", "reviewer", "reader"):
            if users.by_username(conn, role) is None:
                users.insert(conn, role, role, password_digest(password))
        analyst = users.by_username(conn, "analyst")
        actor_id = analyst["id"] if analyst else None

    sealed = []
    for batch in demo_batches():
        data = BatchSealInput(name=batch["name"], pairs=batch["pairs"])
        view = service.seal_batch(data, actor_id)
        sealed.append({"name": view["name"], "id": view["id"],
                       "pair_count": view["pair_count"], "checksum": view["checksum"],
                       "status": view["status"]})
    return {"users": ["analyst", "reviewer", "reader"], "batches": sealed}


if __name__ == "__main__":
    pool.open(wait=True)
    try:
        print(json.dumps(seed(), ensure_ascii=False, indent=2))
    finally:
        pool.close()
