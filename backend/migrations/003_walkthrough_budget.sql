-- 走台前后区配对读数：夜场误停额度、封存批次、拆封检验与扣额流水。
-- 设计要点（对应交接规则）：
-- 1. walk_batches 一旦写入即封存：payload 为规范化配对读数，checksum 冻结内容。
-- 2. walk_inspection_batches.batch_id 上的 UNIQUE 保证每批读数至多进入一次检验：
--    已拆封的读数不能再拼进新检验；两班并发揭同一批时由行锁 + 该唯一约束只判一次。
-- 3. walk_budget_charges 为 append-only 扣额流水，inspection_id 唯一使重试回读
--    绝不重复扣额；撤单/取消只改状态，不删流水、不回补 alpha_consumed。
-- 4. walk_sessions 的 CHECK(alpha_consumed <= alpha_budget) 是整晚 <=5% 的硬底。

CREATE TABLE IF NOT EXISTS walk_sessions (
    id uuid PRIMARY KEY,
    name text NOT NULL DEFAULT '',
    alpha_budget double precision NOT NULL DEFAULT 0.05
        CHECK (alpha_budget > 0 AND alpha_budget <= 0.05),
    alpha_per_test double precision
        CHECK (alpha_per_test IS NULL OR (alpha_per_test > 0 AND alpha_per_test <= 0.05)),
    planned_batches integer
        CHECK (planned_batches IS NULL OR (planned_batches >= 1 AND planned_batches <= 5000)),
    alpha_consumed double precision NOT NULL DEFAULT 0
        CHECK (alpha_consumed >= 0 AND alpha_consumed <= alpha_budget + 1e-9),
    status text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'closed', 'cancelled')),
    request_key text,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    UNIQUE (created_by, request_key)
);

CREATE TABLE IF NOT EXISTS walk_inspections (
    id uuid PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES walk_sessions(id),
    kind text NOT NULL DEFAULT 'single' CHECK (kind IN ('single', 'pooled')),
    mode text NOT NULL DEFAULT 'early_single_batch'
        CHECK (mode IN ('early_single_batch', 'pooled_return_venue')),
    status text NOT NULL DEFAULT 'completed'
        CHECK (status IN ('completed', 'cancelled')),
    alpha double precision NOT NULL CHECK (alpha > 0 AND alpha <= 0.05),
    alpha_charged double precision NOT NULL CHECK (alpha_charged > 0 AND alpha_charged <= 0.05),
    decision text NOT NULL CHECK (decision IN ('stop', 'continue')),
    verdict text NOT NULL CHECK (verdict IN ('rear_degraded', 'within_expected')),
    significant boolean NOT NULL,
    report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    request_key text,
    created_by uuid REFERENCES users(id),
    note text,
    created_at timestamptz NOT NULL DEFAULT now(),
    cancelled_at timestamptz,
    cancel_reason text,
    UNIQUE (created_by, request_key)
);

CREATE TABLE IF NOT EXISTS walk_batches (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    checksum char(64) NOT NULL,
    pair_count integer NOT NULL CHECK (pair_count BETWEEN 1 AND 2000),
    model_version text NOT NULL DEFAULT 'approved-clarity-v1',
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    status text NOT NULL DEFAULT 'sealed'
        CHECK (status IN ('sealed', 'opened', 'cancelled')),
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    opened_at timestamptz,
    consumed_by_inspection_id uuid REFERENCES walk_inspections(id)
);

CREATE TABLE IF NOT EXISTS walk_inspection_batches (
    inspection_id uuid NOT NULL REFERENCES walk_inspections(id) ON DELETE RESTRICT,
    batch_id uuid NOT NULL REFERENCES walk_batches(id),
    position integer NOT NULL CHECK (position >= 0),
    PRIMARY KEY (inspection_id, batch_id),
    -- 每批只能被一次检验拆封使用（单批揭判与合批共用同一条账本）。
    UNIQUE (batch_id)
);

CREATE TABLE IF NOT EXISTS walk_budget_charges (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id uuid NOT NULL REFERENCES walk_sessions(id),
    inspection_id uuid NOT NULL UNIQUE REFERENCES walk_inspections(id),
    alpha_charged double precision NOT NULL CHECK (alpha_charged > 0),
    reason text NOT NULL DEFAULT 'unseal_judgment',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS walk_sessions_recent ON walk_sessions(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS walk_batches_recent ON walk_batches(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS walk_batches_status ON walk_batches(status, created_at DESC);
CREATE INDEX IF NOT EXISTS walk_inspections_session ON walk_inspections(session_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS walk_inspections_recent ON walk_inspections(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS walk_links_inspection ON walk_inspection_batches(inspection_id, position);
CREATE INDEX IF NOT EXISTS walk_charges_session ON walk_budget_charges(session_id, id DESC);
