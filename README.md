# 巡演座位分区对比

巡演团队的三人声场联调组的纯后端工作流。卸车后按座区登记语音清晰度，前沿、中场、后沿和侧楼层各有缺席测点。原表以任意基准区比较，基线一换差值命名就错，房间衰减对后区的作用又被主效应掩盖。交接 Helmert 座区对比、混响交互项、各区与前序座区的平均差和稀疏测点复核名单。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            巡演座位分区对比的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现Helmert 对比编码
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18276/healthz
curl --fail http://127.0.0.1:18276/api/workflow
```

直接访问 API 使用端口 19276，通过网关使用 18276，PostgreSQL 映射至 17776。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `tour-venue-speech-v25.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-theater-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/seat-speech-probes` 定位 `tour-venue-speech-v25.csv`。自有批次通过 `POST /api/seat-speech-probes` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 Helmert 对比编码 指标 `supported_zone_share`。门槛为 ≥ 0.8，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18276/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-theater-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/seating-contrasts` 发布巡演座位分区对比的交接结果，主字段为 `zone_mean_gap_db`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。可通过 `fields=id,zone_mean_gap_db` 选择交付字段。
按 `seat_zone` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 走台前后区配对余差检验与整晚误停额度

走台（装台后联调）期间，每批读数以**独立封存的前区/后区配对**形式登记：同一对 `pair_id` 各有一条 `front` 与一条 `rear` 读数，各自带实测混响 `decay_s` 与清晰度 `clarity_db`。系统用**已获批模型**（`approved-clarity-v1`，冻结的分区线性混响校正：前区 `13.10−1.80·decay`、后区 `7.70−2.50·decay`）扣除实测混响下前后区“本应存在”的清晰度差：

```text
余差 r = (实测后−前清晰度差) − 模型在两个实测 decay 下的应有后−前差
r < 0 表示后区比获批预期更差（后区变差方向）
```

对一批配对的余差符号做**单侧精确二项符号检验**（零余差按惯例剔除）：负号过多且 `p ≤ 本次分配 α` 才判定 `decision=stop`（叫停、拆台前检修）；否则 `continue`。小落差单批可能不显著，把若干**尚未拆封**批次的配对合并做一次合批检验（`batch_ids`，`mode=pooled_return_venue`）可提高检出力——演示数据中两个各 24 对、损失 −0.35 dB 的小落差批单批 p=0.076/0.154 均不显著，合批 48 对后 p≈0.030 显著。

### 额度与生命周期（对应交接硬规则）

- **先定额度再拆封**：`POST /api/walkthrough/sessions` 申报本次夜场误停额度 `alpha_budget`（默认 0.05，硬上限 5%；可选 `alpha_per_test` 或 `planned_batches` 自动等分切片）。没有开放中的额度单不能揭批。
- **整晚误停 ≤ 5%**：每次检验把所用 α 记入 append-only 流水 `walk_budget_charges`，`walk_sessions.alpha_consumed` 事务内累加并有 `CHECK(alpha_consumed <= alpha_budget)` 硬约束；各次 α 之和 ≤ 额度即 Bonferroni 族系保证。
- **每批封存独立**：`POST /api/walkthrough/batches` 登记配对（支持嵌套 `front/rear`、扁平 `front_decay_s/...`、或复用 `seat_zone+pair_id` 行三种形态与常见字段别名），规范化后计算 SHA-256 封存；同名同内容返回同一批次，同名异内容 409。
- **两班并发揭同一批只判一次**：揭批在单事务内对批次行 `FOR UPDATE` 加锁，`walk_inspection_batches.batch_id` 上的 `UNIQUE` 账本兜底；并发/重试得到同一检验单与同一原判，仅一次 201/`charged=true`，其余 200/`replayed=true`。
- **拆过的读数不能再拼进新检验**：批次一旦进入检验即置 `opened` 并绑定检验单；把已拆封批次与新批一起提交合批返回 `409 batch_already_opened`。
- **撤单不退额度、重试回读不重复扣额**：`POST /api/walkthrough/inspections/{id}/cancel` 与 `POST /api/walkthrough/sessions/{id}/cancel` 只改状态并留审计，不删扣额流水、不回补 `alpha_consumed`；`GET /api/walkthrough/inspections/{id}` 随时回读冻结原判，重复揭封回放不新增扣额。

### 接口速览（均需登录；写操作需 analyst，读操作任意角色）

| 方法与路径 | 说明 |
|---|---|
| `POST /api/walkthrough/sessions` | 定本次误停额度（支持 `Idempotency-Key`） |
| `GET /api/walkthrough/sessions` / `/{id}` | 额度单列表/详情（含 `alpha_consumed`、`alpha_remaining`） |
| `POST /api/walkthrough/sessions/{id}/cancel` | 撤额度单（不退额） |
| `POST /api/walkthrough/batches` | 封存一批前后区配对读数（201，返回 `checksum`） |
| `GET /api/walkthrough/batches` / `/{id}` | 批次列表/详情（详情含配对与关联检验） |
| `POST /api/walkthrough/batches/{id}/unseal` | 揭一批并立即裁决（body：`session_id`、可选 `alpha`） |
| `POST /api/walkthrough/inspections` | 单批或 `batch_ids` 合批检验（同一事务扣额） |
| `GET /api/walkthrough/inspections` / `/{id}` | 检验单列表/回读原判（报告含逐对余差、符号检验与 p 值） |
| `POST /api/walkthrough/inspections/{id}/cancel` | 撤检验单（原判保留、额度不退） |

等价别名路径：`/api/walkthrough-sessions`、`/api/walkthrough-batches`（含 `/{id}/open`、`/{id}/reveal`）、`/api/walkthrough-inspections`、`/api/walk-batches`、`/api/sealed-batches`、`/api/false-stop-budgets`、`/api/night-checks`。`GET /api/workflow` 的 `walkthrough` 块发布完整契约与请求 JSON Schema。

```bash
TOKEN=$(curl -s http://127.0.0.1:18276/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-theater-2026!"}' | jq -r .access_token)

# 1) 先定整晚 5% 额度
SID=$(curl -s -X POST http://127.0.0.1:18276/api/walkthrough/sessions \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"2026-12-07 走台晚班","alpha_budget":0.05}' | jq -r .id)

# 2) 封存配对批（pairs 见 backend/src/domain/walkthrough_fixture.py）
BID=$(curl -s -X POST http://127.0.0.1:18276/api/walkthrough/batches \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"walk-batch-07","pairs":[{"pair_id":"P1","front":{"decay_s":1.0,"clarity_db":11.3},"rear":{"decay_s":1.0,"clarity_db":3.0}}]}' | jq -r .id)

# 3) 拆封即判（alpha 为本次检验分配的水平；省略时取每检切片/默认 0.01）
curl -s -X POST http://127.0.0.1:18276/api/walkthrough/batches/$BID/unseal \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"session_id\":\"$SID\",\"alpha\":0.05}" | jq '.decision, .report.sign_test'
```

纯规则/契约测试无需数据库：`cd backend && /opt/solo2611/python/bin/python -m pytest tests -q`（新增 `tests/test_walkthrough_domain.py`、`tests/test_walkthrough_contract.py`）。确定性演示批次可用 `python -m scripts.seed_walkthrough_demo` 装载；58 项真实 HTTP + PostgreSQL 端到端核验（含 8 线程两班并发、额度封顶、撤单/重试、合批检出力与账本断言）见 `scripts/verify_walkthrough_flow.py`，结果快照在 `backend/walkthrough_e2e_results.json`。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `seat_zone` | 类别字符串 |
| `decay_s` | 0.1–8 |
| `clarity_db` | -30–40 |

调优字段为 `minimum_zone_size`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- 走台误停额度子系统：`domain/walkthrough.py`（获批模型校正、符号检验、额度账本）、`domain/walkthrough_fixture.py`（确定性演示批）、`routes/walkthrough.py`（含别名路径）、`schemas/walkthrough.py`、`services/walkthrough.py`、`models/walkthrough.py`、`migrations/003_walkthrough_budget.sql`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
