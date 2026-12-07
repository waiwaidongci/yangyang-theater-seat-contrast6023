"""走台夜场额度、封存批次与检验单的 PostgreSQL 读写。"""
from uuid import uuid4

from psycopg.types.json import Jsonb

SESSION_SUMMARY = (
    "id, name, alpha_budget, alpha_per_test, planned_batches, alpha_consumed, "
    "status, request_key, created_by, created_at, closed_at"
)

BATCH_SUMMARY = (
    "id, name, checksum, pair_count, model_version, status, created_by, "
    "created_at, opened_at, consumed_by_inspection_id"
)

INSPECTION_SUMMARY = (
    "id, session_id, kind, mode, status, alpha, alpha_charged, decision, verdict, "
    "significant, report, request_key, created_by, note, created_at, cancelled_at, cancel_reason"
)


# ---------------------------------------------------------------- sessions ----

def insert_session(conn, data, actor_id, request_key=None):
    request_key = request_key or data.request_key
    row = conn.execute(
        f"""INSERT INTO walk_sessions
            (id, name, alpha_budget, alpha_per_test, planned_batches, request_key, created_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (created_by, request_key) DO NOTHING
            RETURNING {SESSION_SUMMARY}""",
        (uuid4(), data.name or "", data.alpha_budget, data.alpha_per_test,
         data.planned_batches, request_key, actor_id),
    ).fetchone()
    if row is not None:
        return row, True
    if request_key is not None:
        return conn.execute(
            f"SELECT {SESSION_SUMMARY} FROM walk_sessions WHERE created_by=%s AND request_key=%s",
            (actor_id, request_key),
        ).fetchone(), False
    # request_key 为 NULL 时冲突不可能来自该唯一约束；兜底按名称返回最近一条。
    return conn.execute(
        f"SELECT {SESSION_SUMMARY} FROM walk_sessions WHERE created_by=%s "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (actor_id,),
    ).fetchone(), False


def get_session(conn, session_id, lock=False):
    tail = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {SESSION_SUMMARY} FROM walk_sessions WHERE id=%s{tail}", (session_id,)
    ).fetchone()


def list_sessions(conn, limit, offset):
    return conn.execute(
        f"""SELECT s.{('id')}, {', '.join('s.' + c for c in SESSION_SUMMARY.split(', ') if c != 'id')},
                   (SELECT count(*) FROM walk_inspections i WHERE i.session_id=s.id) AS inspection_count
            FROM walk_sessions s ORDER BY s.created_at DESC, s.id DESC LIMIT %s OFFSET %s""",
        (limit, offset),
    ).fetchall()


def cancel_session(conn, session_id, reason):
    return conn.execute(
        """UPDATE walk_sessions SET status='cancelled', closed_at=now()
           WHERE id=%s AND status='open' RETURNING """ + SESSION_SUMMARY,
        (session_id,),
    ).fetchone()


def add_consumed(conn, session_id, alpha):
    """累计扣额；CHECK(alpha_consumed <= alpha_budget) 提供并发硬底。"""
    return conn.execute(
        "UPDATE walk_sessions SET alpha_consumed=alpha_consumed+%s "
        "WHERE id=%s RETURNING alpha_consumed, alpha_budget",
        (alpha, session_id),
    ).fetchone()


# ----------------------------------------------------------------- batches ----

def insert_batch(conn, name, checksum, pair_count, model_version, payload, actor_id):
    row = conn.execute(
        f"""INSERT INTO walk_batches
            (id, name, checksum, pair_count, model_version, payload, created_by)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(name) DO NOTHING RETURNING {BATCH_SUMMARY}""",
        (uuid4(), name, checksum, pair_count, model_version, Jsonb(payload), actor_id),
    ).fetchone()
    if row is not None:
        return row, True
    return conn.execute(
        f"SELECT {BATCH_SUMMARY}, payload FROM walk_batches WHERE name=%s", (name,)
    ).fetchone(), False


def get_batch(conn, batch_id, lock=False):
    tail = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {BATCH_SUMMARY}, payload FROM walk_batches WHERE id=%s{tail}", (batch_id,)
    ).fetchone()


def lock_batches(conn, batch_ids):
    return conn.execute(
        f"SELECT {BATCH_SUMMARY}, payload FROM walk_batches WHERE id = ANY(%s) "
        "ORDER BY created_at, id FOR UPDATE",
        (list(batch_ids),),
    ).fetchall()


def list_batches(conn, limit, offset, status=None):
    if status:
        rows = conn.execute(
            f"SELECT {BATCH_SUMMARY} FROM walk_batches WHERE status=%s "
            "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (status, limit, offset),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT {BATCH_SUMMARY} FROM walk_batches "
            "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    return rows


def mark_batches_opened(conn, inspection_id, batch_ids):
    return conn.execute(
        """UPDATE walk_batches SET status='opened', opened_at=now(),
               consumed_by_inspection_id=%s
           WHERE id = ANY(%s) RETURNING id""",
        (inspection_id, list(batch_ids)),
    ).fetchall()


# ------------------------------------------------------------- inspections ----

def insert_inspection(conn, *, session_id, kind, mode, alpha, decision, verdict,
                      significant, report, request_key, actor_id, note):
    return conn.execute(
        f"""INSERT INTO walk_inspections
            (id, session_id, kind, mode, status, alpha, alpha_charged, decision, verdict,
             significant, report, request_key, created_by, note)
            VALUES (%s,%s,%s,%s,'completed',%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING {INSPECTION_SUMMARY}""",
        (uuid4(), session_id, kind, mode, alpha, alpha, decision, verdict,
         significant, Jsonb(report), request_key, actor_id, note),
    ).fetchone()


def insert_links(conn, inspection_id, batch_ids):
    rows = [(inspection_id, bid, position) for position, bid in enumerate(batch_ids)]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO walk_inspection_batches(inspection_id, batch_id, position) VALUES (%s,%s,%s)",
            rows,
        )


def add_charge(conn, session_id, inspection_id, alpha):
    conn.execute(
        """INSERT INTO walk_budget_charges(session_id, inspection_id, alpha_charged, reason)
           VALUES (%s,%s,%s,'unseal_judgment')""",
        (session_id, inspection_id, alpha),
    )


def get_inspection(conn, inspection_id):
    row = conn.execute(
        f"SELECT {INSPECTION_SUMMARY} FROM walk_inspections WHERE id=%s", (inspection_id,)
    ).fetchone()
    if row is None:
        return None
    links = conn.execute(
        "SELECT batch_id, position FROM walk_inspection_batches WHERE inspection_id=%s ORDER BY position",
        (inspection_id,),
    ).fetchall()
    row["batch_ids"] = [str(link["batch_id"]) for link in links]
    return row


def find_inspections_for_batches(conn, batch_ids):
    """返回涉及给定批次集合中任一批的检验（含其完整批次有序列表）。"""
    rows = conn.execute(
        f"""SELECT i.{', i.'.join(INSPECTION_SUMMARY.split(', '))}
            FROM walk_inspections i
            JOIN walk_inspection_batches b ON b.inspection_id = i.id
            WHERE b.batch_id = ANY(%s)
            GROUP BY i.id""",
        (list(batch_ids),),
    ).fetchall()
    result = []
    for row in rows:
        links = conn.execute(
            "SELECT batch_id FROM walk_inspection_batches WHERE inspection_id=%s ORDER BY position",
            (row["id"],),
        ).fetchall()
        row["batch_ids"] = [str(link["batch_id"]) for link in links]
        result.append(row)
    return result


def list_inspections(conn, limit, offset, session_id=None):
    if session_id:
        rows = conn.execute(
            f"SELECT {INSPECTION_SUMMARY} FROM walk_inspections WHERE session_id=%s "
            "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (session_id, limit, offset),
        ).fetchall()
    else:
        rows = conn.execute(
            f"SELECT {INSPECTION_SUMMARY} FROM walk_inspections "
            "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    for row in rows:
        links = conn.execute(
            "SELECT batch_id FROM walk_inspection_batches WHERE inspection_id=%s ORDER BY position",
            (row["id"],),
        ).fetchall()
        row["batch_ids"] = [str(link["batch_id"]) for link in links]
    return rows


def cancel_inspection(conn, inspection_id, reason):
    return conn.execute(
        f"""UPDATE walk_inspections SET status='cancelled', cancelled_at=now(), cancel_reason=%s
            WHERE id=%s AND status='completed' RETURNING {INSPECTION_SUMMARY}""",
        (reason[:600], inspection_id),
    ).fetchone()
