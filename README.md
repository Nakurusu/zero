# Zero — AI 学习陪伴对话服务

Zero 是一个面向学习陪伴场景的后端对话服务：学生在话题下与教学 Agent 进行持续多轮对话，Agent 每轮可检索学习材料、出题、判答、讲解；服务提供流式输出、对话持久化、并发与故障一致性、可插拔教学策略，以及可重复的行为评估。

- 设计说明：[docs/design-notes.md](docs/design-notes.md)
- 决策记录（含候选与取舍）：[docs/decisions.md](docs/decisions.md)
- 需求清单：[docs/requirements.md](docs/requirements.md)
- 评估报告（两策略对比与差异分析）：[eval/REPORT.md](eval/REPORT.md)

## 特性

- **流式 + 断线友好**：SSE 增量推送；断连不取消生成，后台跑完落库，重连/重读可见完整或带标记的部分回复。
- **轮次一等实体**：一条用户消息及其模型调用、工具调用、回复、执行状态全部关联到同一 turn；完整审计可查。
- **并发与一致性**：每对话整轮串行、请求幂等、忙时 409+Retry-After；重启孤儿回收 + fencing 防"死而复生"写入。
- **可插拔教学策略**：策略为纯规划器（指令/上下文/允许工具），注册表 + 版本管理 + 故障回退；新增策略不改存储/HTTP/执行器。
- **工具调用**：材料查询 + 结构化行为工具（出题/讲解/判答），真实模型 tool-call 闭环。
- **可重复评估**：固定用例 + 版本化检查项，直读审计出逐轮记录与策略对比表；每 run 状态隔离。
- **RAG 检索增强**：原文→切块→嵌入→版本化索引→混合检索进上下文/工具；擦除 purge、租户隔离、跨 worker 版本校验、评估共享快照（P0 已实现，见下）。

## 架构图

![架构图](docs/architecture.png)

> 图源码：[docs/architecture.mmd](docs/architecture.mmd)（唯一来源；改图后重渲染 PNG/SVG）。

**图注**

- **表结构**：messages / turns / model_calls / tool_calls / turn_context / learning_state / materials / worker_liveness / eval_runs 等，见 `src/agent/storage/schema.sql` 与 `docs/decisions.md`。
- **取消**：显式 cancel 端点写 cancel_requested，owner 轮询中止 → interrupted(user_cancel)；断连不取消、后台继续至 completed。
- **恢复**：instance UUID + 心跳新鲜度回收 stale-owner 的 running 轮次 → interrupted，区分全量与滚动重启、不误杀兄弟进程；回收后 stale owner 写入被 fencing 拒绝。
- **评估**：eval_runs 以 run_id + seed_manifest_hash 标记运行，直读审计生成逐轮记录与策略对比表。
- **并发**：每对话至多一个 running（部分唯一索引）；同 client_msg_id 幂等去重，重试返回已有轮次。
- **RAG**：①装载候选含检索（Retriever 读索引，租户+版本校验）；③工具可反应式检索；后台索引构建（documents→chunk→embed→原子换版）写索引；索引为派生可重建，擦除 purge+换版。

---

## 快速开始

### 目录结构

```
src/agent/            服务代码（config/storage/slot/recovery/context/strategies/tools/executor/channel/model_client/api）
seeds/seed.json       预置用户/话题/材料片段/题库/学习状态（版本化种子）
scripts/              init_db.py（种子载入）、smoke_model.py（API 冒烟）、demo.py（端到端演示）、capture_tool_example.py（工具闭环证据）
tests/                自动化测试（存储层 + 真实 API）
eval/                 cases.json / checks.json / harness.py / runs/（运行归档）/ REPORT.md / evidence/
docs/                 设计说明、决策记录、需求清单、架构图
```

### 环境准备

Python ≥ 3.11。

```bash
pip install -r requirements.txt   # 锁定版本依赖
pip install -e . --no-deps        # 安装本包（agent）
```

### 模型 API 配置

```bash
cp .env.example .env              # 填入 API_KEY（勿提交 .env）
```

默认模型 `deepseek-v4.1-flash`，端点 `https://maas.qianwenaiapi.com/compatible-mode/v1`（OpenAI 兼容）。可经环境变量覆盖：`AGENT_MODEL`、`AGENT_BASE_URL`、`AGENT_TEMPERATURE`、`AGENT_MAX_TOKENS`、`AGENT_TOP_P`、`AGENT_DB_PATH` 等（全量默认值见 `src/agent/config.py`）。评估的模型/参数一致性由单一配置源保证并随 run 记录。

### 启动

```bash
python scripts/init_db.py                          # 初始化+种子（幂等），打印 seed_manifest_hash
uvicorn agent.asgi:app --host 127.0.0.1 --port 8000   # 开发单进程
gunicorn agent.asgi:app -c gunicorn.conf.py        # 多进程形态（workers=2，UvicornWorker）
```

交互式接口文档：`http://127.0.0.1:8000/docs`（OpenAPI）。

## HTTP API

| 接口 | 说明 |
|---|---|
| `POST /conversations` | 建会话（topic_id/user_id/strategy_name/strategy_version） |
| `PATCH /conversations/{id}/strategy` | 切换策略（注册表内 name@version） |
| `POST /conversations/{id}/messages` | 提交用户消息，SSE 流式返回；`client_msg_id` 幂等；对话忙等待超时 → **409 conversation_busy + Retry-After** |
| `GET /conversations/{id}/messages` | 完整历史：messages + turns 两块（轮次状态/planned/actual/fallback/token/耗时/工具数），按 msg_seq 确定顺序 |
| `GET /conversations/{id}/turns/{turn_id}` | 单轮完整审计（plan_doc/model_calls/tool_calls/turn_context） |
| `POST /conversations/{id}/turns/{turn_id}/cancel` | 显式取消（仅 running 有效，终态 no-op） |
| `GET /healthz` | 存活与 instance UUID |

SSE 事件：`turn_started` / `delta` / `tool` / 终止事件 `done`（completed）、`error`（failed+error_code）、`interrupted`（+reason）。

### 断线与故障语义

- **断连不取消生成**：生成是脱离请求的后台任务，SSE 只是订阅者；断开仅退订，轮次跑完 → `completed`，完整回复落库。
- **部分回复**：生成中节流（~500ms）UPDATE assistant 占位行，`is_partial=true`；完成同事务置最终内容 + `is_partial=false`。
- **重读历史**：running 轮次返回 partial（打标），completed 返回完整。同 `client_msg_id` 重试：终态→回放；本进程 running→实时订阅；跨 worker running→DB 轮询流（重连不丢视图，但无跨 worker 实时增量，见限制）。
- **显式取消**：cancel 端点写 DB 标志，owner 在 chunk 间检查中止 → `interrupted(user_cancel)`，保留 partial。
- **重启**：instance UUID + 心跳新鲜度回收孤儿 running → `interrupted(process_restart)`，保留 partial、释放槽；滚动重启不误杀兄弟进程。**fencing**：回收后 stale owner 的一切写入（终态/刷盘/审计）被条件写拒绝，不会复活轮次。
- **锁竞争**：SQLite 写锁冲突按 busy 处理（槽等待）或退避重试，重试耗尽标 `db_busy`，不误报内部错误。

## RAG（检索增强生成）

**P0 已实现**（设计见 [docs/rag-design.md](docs/rag-design.md)，任务 #18–25）：

- **单一权威**：`documents`(原文元数据) → `chunks`(UUID 主键 + `UNIQUE(doc,chunker_version,seq)`，旧版本保留供历史引用)；legacy material_snippets 已移除。
- **嵌入**：`EmbedderClient` seam，默认 OpenAI-compat API（`AGENT_EMBED_MODEL`/`AGENT_EMBED_DIM`），float32 LE + L2 归一（cosine≡点积）、维度不一致拒绝入库。
- **索引**：`index_meta`(版本/状态) + `index_entries`(成员表)；单事务原子换版；`index_builds` 记 embed_status/进度，**可续跑**（已 embed 跳过）；旧版本保留到无在途 pin 再 GC。
- **检索**：`Retriever` = 归一化向量点积(numpy) + 关键词/子串，RRF 融合；**租户=topic_id** 全程 scoped；每查询读 DB ready 版本、缓存按 (topic,version) 失效（跨 worker 不偏斜）；在途轮次 pin 版本；`retrieval_events` 审计。
- **集成**：executor 装载候选经 Retriever（两策略同池保 E2）；`query_material` 轮中反应式检索；plan/turn_context 存 **chunk 纯引用**；无 ready index 降级关键词 + `retrieval_degraded`（**评估强制 ready 禁降级**）。
- **擦除**：删 doc = tombstone + **purge 派生**(chunks/embeddings/entries 全版本) + 触发重建 bump index_version；删话题级联 + cancel 在途；历史引用解析为空。
- **评估**：`scripts/make_eval_snapshot.py` 构建一次 → `eval/harness.py --snapshot` 两跑拷贝同快照（同 index_version、不重 embed）；检查含 retrieval_hit/grounding + recall@k。

```bash
python scripts/make_eval_snapshot.py --out eval/snapshot.db   # 构建共享索引快照（真实嵌入）
python eval/harness.py --snapshot eval/snapshot.db            # 从快照跑评估
```

**P1 留 seam（未实现，只留接口/配置口）**：

| 项 | seam | 现状 |
|---|---|---|
| 上传 + PDF/DOCX 解析 | ingestion pipeline | P0 预置走同管线；上传 API/解析未做 |
| 重排 rerank | Retriever 融合后插槽 | 未做（top-k 后策略预选≤3） |
| BM25 | Retriever 关键词路 | 现为子串/keyword_score；分词器定了再上 |
| sqlite-vec / pgvector / 外部向量库 | Retriever + Repo | 现为 numpy 暴力；换实现只改注入 |
| 索引队列/独立索引服务 | indexer/start_build_thread | 现为后台线程；规模化换队列 |
| 饱和指标/分页 | API/observability | 未做 |

## 测试

```bash
python -m pytest tests                     # 全部（含真实 API，需 API_KEY；无密钥自动 skip）
python -m pytest tests -m "not real_api"   # 纯存储/逻辑（无需密钥）
python -m pytest tests -m real_api         # 真实 API 验收
```

| 场景 | 测试 | 验证层 |
|---|---|---|
| 持久化与重启 | `test_real_api.py::test_t1_restart_persistence_and_orphan` | **真实服务进程 kill→重启**（completed 持久 + 孤儿回收） |
| 流式中断 | `test_real_api.py::test_t2_disconnect_background_continue` | 真实 API，断连→后台继续→completed |
| 并发写入 | `test_storage.py::test_t3_two_processes / _two_connections_race` | 两进程 + 两独立连接（存储层） |
| 策略切换/回退 | `test_real_api.py::test_t4_*` + `test_strategies.py` | 故障注入 app（仅注册 API 扩展）+ 单元 |
| 评估重复 | `test_eval_t5.py::test_t5_repeatable_eval` | harness 同配置两跑（真实 API） |

另有 fencing 拒绝、幂等、owner 感知回收、上下文窗口、工具判定等单元/存储测试。

## 评估与演示

```bash
python scripts/demo.py                    # 带旁白的端到端演示（独立临时 DB+服务，真实 API）
python eval/harness.py                    # 一次完整评估（4 用例×2 策略×3 轮，独立 DB+服务+臂用户）
python eval/harness.py --case case-1      # 小子集
python scripts/capture_tool_example.py    # 复跑工具调用闭环证据
```

运行归档于 `eval/runs/`（逐轮记录/检查/汇总/对比表），跨 run 分析见 [eval/REPORT.md](eval/REPORT.md)。真实工具调用闭环证据见 `eval/evidence/`。

## 主要设计取舍

详见 `docs/decisions.md`（每项含候选、放弃原因与后果）。摘要：

- **SQLite(WAL) + 部分唯一索引抢槽** 而非 PostgreSQL advisory lock：零外部依赖、开箱即跑；短事务抢槽、生成在事务外；PG 留作规模演进（并发原语 DB 无关，迁移不返工）。
- **策略 = 纯规划器**（无 IO/时钟/随机），只产出可序列化 TurnPlan；注册表 name→version→factory，新增策略零改动存储/HTTP/执行器；回退仅包裹 plan 构建+校验阶段。
- **审计即评估数据源**：model_calls/tool_calls（call_seq 统一单调）+ plan 文档 + turn_context 纯引用；评估直读 DB，执行与评估共用一套记录。
- **上下文纯引用**（删除指向空，擦除优先于复现）；完整历史 ≠ 模型上下文（token 预算+条数兜底、轮原子、排除 partial）。
- **可检验行为做成工具调用**（ask_question/provide_explanation/judge_answer），检查断言结构化记录而非自由文本启发式。
- **评估状态隔离**：每 run 独立 DB+服务实例，两臂独立用户（同预置学习状态）；seed_manifest_hash 证同种子。
- **fencing + owner 感知恢复**：心跳新鲜度区分全量/滚动重启；回收后 stale 写入全拒；心跳独立线程抗事件循环饱和。

## 已知限制

- 跨 worker 重连无实时增量（生成任务与订阅队列在 owning worker 内存）；重连=GET/轮询流。演进：DB 轮询→PG NOTIFY/Redis Streams→独立生成层。
- 行为检查依赖模型遵循指令调用工具；评估中少数失败源于"正文讲解未调工具"与"答案键精确匹配误判半答案/异措辞"（REPORT.md 第 3、5 节）。演进：LLM-as-judge、更宽答案键。
- SQLite 单机单写者；大规模需先换 PG 共享权威状态；当前无全局准入/队列削峰与饱和指标（高峰止血已做：锁错退避、心跳 off-loop、缓冲淘汰、重试 jitter）。
- 未做分页、删除接口、文件上传解析、生产级认证；学习状态为静态预置 digest（judge_answer 追加 answer_events，digest 不更新），更新逻辑留作演进。
