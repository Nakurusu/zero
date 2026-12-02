# Zero 设计决策记录（Decision Log）

> 用途：记录题目一/题目二的关键设计决策，作为有效思考证据。
> 规则：
> 1. **用户主导**：助手提供候选方案与全面利弊分析，由用户拍板。
> 2. **先决策后动手**：所有关键决策完成后才进入实现。
> 3. **放弃必留因**：每个被放弃的候选方案必须写明清晰原因。
> 4. **上游优先**：会约束其他决策的决策优先讨论（见依赖排序）。
> 5. **可追溯**：每个决策标注影响的需求 ID（见 requirements.md）与下游决策。
> 6. **后果完备**：比较每个候选方案时，必须枚举该方案引发的**全部后果**（尤其部署/并发/故障/扩展后果），不只列通用利弊；共性后果与差异后果都要标明，不得只给推荐项的后果。
>
> 状态枚举：`待决策` / `讨论中` / `已决策` / `已实现验证`

---

## 一、决策依赖与优先级排序

排序原则：被多个下游依赖、且改变其可选方案的决策优先。

| 顺序 | 决策 | 上游依赖 | 约束的下游 | 状态 |
|---|---|---|---|---|
| 1 | **D0 技术栈与数据库**（语言/框架/DB/部署） | 无（最上游） | D3 并发原语、D2 恢复与流式承载、D1/D4 持久化接口、部署形态 | 已决策 |
| 2 | **D4 权威源分层** | D0 | D1 表设计、D3 锁基底、D8 审计存储、删除逻辑 | 已决策 |
| 3 | **D1 轮次模型与状态机** | D4, D0 | D2 状态/部分态、D3 seq 与 running 槽、D6/D8 审计字段 | 已决策 |
| 4 | **D2 断线语义** | D1 | D3 槽位归属与持有期、D1 部分落库/interrupted、执行器任务模型 | 已决策 |
| 5 | **D3 并发串行化** | D0, D1, D2 | 消息有序/不丢不重、重试幂等机制 | 已决策 |
| 6 | **D-model 模型 API 供应商/模型** | 独立（集成层） | 执行器模型循环、工具协议(B7)、流式分块格式(A1)、token 计量(D8/E3) | 已决策 |
| 7 | **D5 策略职责边界（纯规划器）** | D1 | D6 注册内容、D7 调用方、执行器契约、回退阶段(B6) | 已决策 |
| 8 | **D6 注册表 + 版本化配置** | D5, D1 | 切换/回滚、planned vs actual 审计 | 已决策 |
| 9 | **D7 上下文构建器** | D5, D4 | 完整历史 vs 模型上下文分离、长对话/大材料处理(B8) | 已决策 |
| 10 | **D8 审计 schema = 评估数据源** | D1, D5, D6, 执行器 | 评估数据契约（token/耗时/工具次数/策略版本/检查项） | 已决策 |

### 依赖 rationale（为什么是这个顺序）

- **D0 最先**：数据库决定 D3 能用的并发原语（SQLite 部分唯一索引 vs PostgreSQL advisory lock），决定 D2 重启恢复/部分刷盘/跨进程扇出的实现方式；框架决定流式与后台任务的承载（async vs sync）。几乎全部实现决策受它约束。
- **D4 先于 D1**：先确立"DB 为消息/轮次/审计/学习状态唯一权威、材料原文权威+派生可重建"，才能定表结构与锁基底。原则性强、候选少，快速定。
- **D1 先于 D2/D3**：turn 实体与状态机是骨架，D2 的 interrupted/部分态、D3 的 seq 分配与 running 槽、D6/D8 的审计字段都挂在它上面。
- **D2 先于 D3**：断线后"后台继续"还是"取消"决定执行器任务模型，进而决定 D3 的槽位由谁持有、持有多久（后台任务持有 vs 请求持有）。顺序反了会返工。
- **D-model 独立**：不改变模块架构，但约束执行器实现细节；须在编码执行器前定，线性流程中放在并发之后、策略之前。
- **D5→D6→D7 簇**：策略边界决定注册什么、上下文构建器由谁调用；相对独立于 D2/D3 并发簇，可在其后集中讨论。
- **D8 最后**：审计 schema 是 D1/D5/D6/执行器的产物汇总，最后固化评估数据契约。

> 注：D5/D6/D7（策略簇）与 D2/D3（执行/并发簇）彼此弱耦合，必要时可并行讨论；本表给出线性主序。

---

## 二、单个决策的记录格式

```
## Dx 标题
状态：...
影响需求：A?/B?/...
上游：...  下游：...

### 背景与约束
（验收项、业务设定、工期/部署约束）

### 候选方案与利弊
方案 A：利 / 弊 / 适配性
方案 B：利 / 弊 / 适配性
...

### 选定方案
（用户拍板结果 + 日期）

### 放弃方案及原因
- 方案 B：原因……
- 方案 C：原因……

### 对下游的影响
（给后续决策的约束/接口）
```

---

## D0 技术栈与数据库

状态：已决策（2026-11-21）
影响需求：C4（多进程）、A1/A3（流式/持久化）、D2/D3 实现基底、H2/H8（评审可运行）
上游：无  下游：D1/D2/D3/D4

### 背景与约束
- 题目推荐 Python；初期**单机多进程**部署；T3 并发验收需两进程或两独立 DB 连接。
- 工期约 1 天实现；评审需能 clone 即跑（H8）；密钥走环境变量（H3）。
- 服务为 IO 密集（模型流式调用），非 CPU 密集。

### 候选方案与利弊

#### 语言
| 候选 | 利 | 弊 |
|---|---|---|
| **Python** | 作业推荐；模型 SDK 生态最全（openai/anthropic/dashscope）；asyncio 原生流式+后台任务；pydantic 校验；开发快 | GIL 下 CPU 密集弱（本服务 IO 密集，无影响）；多进程靠 uvicorn workers |
| Node/TS | 异步/流式天然 | 偏离推荐；模型 SDK 生态略逊；评审熟悉度成本 |
| Go | 并发强、单二进制部署 | AI SDK 生态弱、代码量大、1 天工期风险高 |

#### Web 框架
| 候选 | 利 | 弊 |
|---|---|---|
| **FastAPI** | 原生 async；StreamingResponse/SSE 友好；pydantic 校验；依赖注入利于策略/存储解耦；自动 OpenAPI 文档（评审友好） | 相对新但已成熟 |
| Flask | 简单熟悉 | 同步为主；流式+后台任务+并发需线程/异步 hacks；D2 后台继续方案实现别扭 |
| Django | ORM/admin 全 | 过重；异步流式不顺手；本题不需要全套 |
| aiohttp | 轻量 async | 结构化/校验/文档需自建，脚手架成本高于 FastAPI |

#### 数据库（关键轴，直接决定 D3/D2 实现）
| 候选 | 利 | 弊 | 对 D3/D2 的适配 |
|---|---|---|---|
| **SQLite(WAL)** | 零外部依赖、评审即跑；单文件易备份/重启测试；WAL 多进程读+串行写；支持部分唯一索引；事务原子 | 写并发全库串行（本题规模小无碍）；无 advisory lock；无 LISTEN/NOTIFY；跨机共享弱（初期单机 OK） | D3 用部分唯一索引 `(conversation_id) WHERE status='running'` 抢槽+轮询；D2 后台任务在接收进程内，他进程 GET 读 DB；重启扫 running 恢复 |
| **PostgreSQL** | advisory lock（会话级、崩溃自动释放）；MVCC 写并发强；LISTEN/NOTIFY 跨进程事件；JSONB 审计灵活；生产真实感；50× 演进自然 | 需额外服务（docker/brew）；评审环境+README 成本；连接池管理；工期分心 | D3 用 `pg_advisory_lock`（会话级、持锁专用连接，崩溃自动释放）；D2 恢复同理 |
| MySQL | 常见 | advisory lock 用 GET_LOCK 语义略异；相比 PG 无独特优势；同样需服务 | 与 PG 类似但无优势 |

#### 部署形态
| 候选 | 利 | 弊 |
|---|---|---|
| **uvicorn 多 worker（多进程）** | 符合题目"单机多进程"；共享 DB；T3 可用两进程验证 | 每进程独立事件循环，后台任务/流式扇出限本进程（跨进程靠 DB） |
| 单进程多 async | 简单 | 不符合多进程验收语境 |

### 推荐组合（供用户拍板，非最终）
Python + FastAPI + **SQLite(WAL)** + uvicorn 多 worker。
核心权衡轴：**SQLite（工期/评审友好）vs PostgreSQL（并发原语优雅/生产感）**——两者都能满足验收，差别在 D3 锁机制与部署成本。PostgreSQL 可作为题目一 50× 演进答案。

### 深入答疑：SQLite 写串行 vs advisory lock（思考证据）

**SQLite 写串行不会卡 T3**，前提：写事务短小、模型生成在事务外。
- 区分两种串行：SQLite 写锁=全库、仅写事务期间（毫秒）；每对话整轮串行=单对话、整轮生成（数秒），后者是 D3 设计意图（验收要求第二轮看到第一轮结果），与 DB 无关，PG 持锁整轮等待时长相同。
- 正确边界：短事务抢槽+落库用户消息+分配 seq → COMMIT 释放写锁 → 事务外流式生成（节流短事务刷部分）→ 短事务提交回复+completed 释放槽。
- 真正会卡的是设计错误：整轮包在一个事务里（全库写锁占数十秒）、未开 WAL、未设 busy_timeout。
- 真实差异仅在规模：SQLite 全库写串行限制跨对话写吞吐；PG MVCC 并行写。T3 仅 2 请求、初期小规模无碍，属 50× 演进点。

**advisory lock（会话级）优雅在 5 点**：①阻塞等待非轮询；②崩溃随连接断开自动释放（无需租约/清理）；③对话级隔离非全库；④持锁期间可做短事务、无需长事务（对比 FOR UPDATE 行锁需开长事务）；⑤无需额外互斥表。
- 代价：钉住一个池连接整轮（规模下池压力）；bigint key 可能碰撞（hashtextextended/双 int32 缓解）；归还连接前须确保 unlock；需 PG 服务。
- 净结论：两者都过 T3；advisory lock 红利主要在规模/省锁代码场景，本题边际红利有限；SQLite 抢槽额外代码（部分唯一索引+轮询）量不大，崩溃恢复反正要做。

### 部署方案完整后果分析（后果完备，按候选枚举）

后果检查清单（14 维，每个决策通用）：①进程/循环模型 ②跨 worker 实时扇出 ③停机/崩溃孤儿与恢复 ④SQLite 跨进程协调与写竞争 ⑤D3 抢槽跨进程正确性 ⑥进程监管/优雅重载/滚动重启/回收 ⑦心跳/超时误杀长轮 ⑧资源占用 ⑨T3 测试实现 ⑩评审/部署成本 ⑪水平扩展路径 ⑫sticky 路由 ⑬开发热重载 ⑭可观测性。

- **uvicorn --workers N**：②有（进程内任务/队列+内核分发连接，重连落任意 worker→GET 轮询）；③有（脱离任务不被在途请求 drain，超窗取消/崩溃孤儿→D1 恢复）；④WAL+busy_timeout 短写全库串行；⑤部分唯一索引跨进程原子；⑥监管基础；⑦异步 worker 长生成不阻塞心跳、无误杀；⑩零额外依赖最简；⑪SQLite 单文件锁死单机；⑫无 sticky；⑬reload 孤儿。
- **gunicorn + UvicornWorker**：①②③④⑤⑦⑧⑨⑪⑫⑭ 与 uvicorn **完全相同**；⑥更强（graceful_timeout/滚动重启/max_requests 回收）；③补充：max_requests 回收周期性引入孤儿；⑦补充：异步心跳不被长生成阻塞，不误杀（区别同步 worker）；⑩多一依赖。**净差异仅⑥监管。**
- **单进程 workers=1**：②**消失**（唯一进程，队列对所有重连可见）——唯一消除②的候选；③仍有；④无跨进程竞争；⑥无监管进程死=全停；⑧无法用多核；⑨T3 只能两独立连接、无法验证跨进程锁；**违反 C4 多进程→弃**。
- **多实例+nginx**：②③同 uvicorn；⑫**可 sticky**（ip_hash/cookie）部分缓解②（实例死亡失效）；⑥nginx 健康检查+LB，进程监管仍需 systemd；⑩单机运维过度。
- **docker N 副本**：②③同；④⑪**致命**：多副本共享 SQLite 不可靠（WAL 依赖同机共享内存，跨容器/网络 fs 锁不安全）→**实质强制 PG 或单副本**；⑩评审需 docker 成本最高。

**框架×部署交互（改变⑦）**：Flask + gunicorn 同步 worker → 长流式请求阻塞心跳 → **timeout 误杀长轮**（异步框架无此后果）；Flask 做 D2-A 还需退到线程，②③依旧。

**结论**：②③架构性，存在于所有多进程异步候选，换服务器消不掉；唯一消除②的单进程违反 C4；docker 多副本额外触发④⑪强制 PG；nginx 独有 sticky 部分缓解②但运维过度；uvicorn vs gunicorn 真实差异仅⑥监管；Flask 新增⑦误杀→支持异步框架。

### 选定方案（已决策 2026-11-21，用户确认）
- 语言：**Python**
- 框架：**FastAPI**（async + Depends 注入 + pydantic 校验 + 自动 OpenAPI）
- 数据库：**SQLite(WAL)**；PostgreSQL 作 50× 演进
- 部署：**gunicorn + UvicornWorker -w N**（N=2~4，监管成熟度；参数后果见上表）
- 演进 seams：采纳最小集（3 行为纪律 + Runner/DeltaChannel/Repo/TurnSlot/Recovery/ModelClient 六接口 + DI 配置槽），留槽不造投机实现。

### 放弃方案及原因（已定子项）
**数据库**
- PostgreSQL（初期放弃）：需额外服务、评审环境+README 成本、工期分心；advisory lock 红利在本题单机小规模边际有限。**保留为 50× 演进方案**（MVCC 并发写 + 网络共享状态使能水平扩展 + 读副本）。
- MySQL：相比 PG 无独特优势、同样需服务、GET_LOCK 语义略异。

**部署**
- uvicorn --workers：监管基础，无逐 worker 优雅重载/滚动重启/回收；用户重视监管成熟度故选 gunicorn。注明两者架构后果②③相同，gunicorn 仅⑥更强。
- 单进程 workers=1：违反 C4 多进程设定；虽唯一消除②但不可选。
- 多实例+nginx：单机运维过度；sticky 部分缓解②但实例死亡失效，不值。
- docker N 副本：评审需 docker 成本高；且多副本+SQLite 共享不安全（WAL 跨容器/网络 fs）实质强制 PG，与初期 SQLite 决策冲突。

**语言**
- Node/TS：偏离作业推荐；模型 SDK 生态略逊；评审熟悉度成本。
- Go：AI SDK 生态弱、代码量大、1 天工期风险高。

**框架**
- Flask：同步基因，async 视图每请求新建事件循环、无持久循环→D2-A 脱离任务无法跨请求存活；叠加 gunicorn 同步 worker 长流式阻塞心跳→timeout 误杀长轮（后果⑦）。结构性不匹配。
- Django：过重（ORM/admin/auth 大量用不上）；异步 ORM/流式不顺手；无原生 DI。
- aiohttp：持久循环可行但 DI/校验/文档全自建，脚手架成本高于 FastAPI。
- Starlette（裸）：同 FastAPI 底层但校验/DI/文档自建，无增益。
- Litestar：技术等价但生态/评审熟悉度逊，备选未选。
- Sanic/Quart：非主流增益，生态较小。

### 对下游的影响
- 若 SQLite：D3 采用部分唯一索引抢槽+轮询等待；D2 跨进程扇出用 DB 轮询/同进程订阅。
- 若 PostgreSQL：D3 可采用会话级 advisory lock；D2 可用 LISTEN/NOTIFY。
- 框架定为 FastAPI（async）后，D2 后台任务用 asyncio.Task 承载。

### gunicorn 监管参数后果（选 gunicorn 引入，实现时定参数）
| 参数 | 后果 | 建议默认+理由 |
|---|---|---|
| workers N | N 越大 SQLite 短写竞争略增+内存/FD 增 | N=2~4，≥2 满足多进程与 T3 |
| graceful_timeout(默认30s) | 长生成数十秒可能超窗→孤儿；调大让轮次跑完但拖慢重启 | 60~120s 折中；SIGKILL/崩溃仍孤儿 |
| max_requests(回收) | 回收=重启→杀死脱离生成任务→**周期性孤儿**，与 D2-A 冲突 | **关闭或很高+jitter**，避免误杀活跃轮次 |
| timeout(心跳) | 异步 worker 心跳不被长生成阻塞→长轮不误杀 | 保持默认勿调低 |
| preload_app | asyncio 循环/SQLite 连接不能跨 fork 共享，UvicornWorker 下易出问题 | **不 preload**，每 worker fork 后各自初始化 |
| 应用层 drain 钩子 | lifespan shutdown 停接收后 await 任务注册表(带 deadline)→减少优雅孤儿；服务器无关 | 实现（挂 D1/D2） |

不变：架构后果②③仍在，gunicorn 消不掉；D1 启动恢复强制。

### 50× 演进定位（PostgreSQL 角色，喂 I1 选答）
初期 SQLite 足够：长 IO 轮次+少量毫秒短写，单写者天花板需上千活跃对话才逼近；D3 每对话串行不增加全局竞争；WAL 并发读。
50× 瓶颈排序：①模型 API 并发/限流/成本（外部，PG 不解）②流式长连接/单机并发（fd/内存/loop/NIC）③SQLite 单写者 ceiling+单文件无法跨机共享 ④读负载 ⑤检索。
PG 真实角色（不止写吞吐）：MVCC 并发写去单写者天花板 + **网络化共享权威状态（水平扩展使能器）** + 读副本。PG 必要非充分。
分阶段：服务无状态化+LB（需先换 PG）→ 模型调用队列/限流/缓存 → pgbouncer+读副本 → 按 conversation/user 分片 → 检索独立服务 → 生成任务异步队列与 web 解耦。
设计红利：D3 抢槽机制 DB 无关，SQLite→PG 迁移不变量原样保留（可选 advisory lock 换阻塞等待），不 forcing 并发返工。

### 架构后果②③完善路径（喂 D1/D2/I1，后果完备）

**②跨 worker 扇出**（根因：生成任务+订阅队列在 owning worker 内存）：
- 2A DB 轮询：任意 worker resume-stream 端点轮询 partial+status 推增量。零设施/跨机；延迟=轮询间隔、读负载随并发流增、平滑度受刷盘粒度限。最便宜先做。
- 2B PG LISTEN/NOTIFY：刷部分后 NOTIFY(turn_id,offset)，他 worker LISTEN 回查推流。真推送/复用 PG；依赖 PG、payload≤8000B、LISTEN 钉连接、重连漏通知需 reconcile。迁 PG 时选。
- 2C Redis Streams：XADD 增量、XREAD 订阅。低延迟/解耦/可回放补漏；引 Redis、需回落 DB、保留内存。
- 2D sticky 路由：LB 路由回 owning worker。无 app 改动保平滑；仅 owner 活着有效、死亡/回收失效仍需 DB 回落、共享 socket gunicorn 难 sticky 需多实例+nginx。脆弱部分缓解。
- 2E 独立生成层+共享后端：生成挪任务层(Celery/arq/dramatiq+broker)，web 入队订阅。web/生成独立扩展、同时解③；最大改造、幂等/重试、Q2 过度。50× 终态。
- 阶梯 2A→2B/2C→2E；Q2 不需②完善（GET 满足 G6），记限制+演进。

**③停机/崩溃孤儿**（区分优雅停机可减 vs 崩溃只能检测恢复）：
- 3A drain 钩子：shutdown 停接收→asyncio.wait(任务注册表,deadline)跑完提交。消优雅孤儿/服务器无关；拖慢重启、超窗仍孤儿、不解崩溃、deadline<graceful_timeout。初期就做。
- 3B owner 感知启动恢复：只回收 owner 已死的 running（心跳/租约/instance 存活），标 failed/保留部分/释放槽。**多进程不能 naive 标所有 running（会杀兄弟活跃轮次）**。C3/T1 必需。
- 3C 租约+心跳+reaper：turn 带 owner+lease，心跳续租，原子回收过期。无需重启自动检测；心跳负载/TTL/防双收。3B 生产级。
- 3D 可续跑：孤儿从头重发模型(用持久化 TurnPlan/快照)或带前缀续写。UX 好；浪费 token/不确定、API 普遍不支持流中途续跑、需幂等。P2。
- 3E 持久任务队列：job 入 broker ack/重投，进程死红投。根本解③；至少一次→幂等强制、broker 运维。50× 终态(=2E)。

**关键前移**：用户选 gunicorn 滚动重启 → 3B owner 感知是**初期正确性必需**（否则滚动重启杀兄弟轮次），前移进 D1：turns 带 owner_worker+存活/租约字段，恢复 owner 感知。T1 整服务重启 naive 标记恰好安全，但滚动重启必须 owner 感知。初期用 instance UUID+心跳新鲜度（D8.7）；生产用 3C。

**收敛**：2E=3E 同一动作（独立生成层+持久队列），50× 终态同时解②③。根因同源：生成任务寿命绑定 web 进程内存；外置任务寿命则两后果俱消，代价幂等+设施。

### 面向 2E/3E 移植的预留接口（evolvability seams，喂 G8/B1/D1/D2/D5/D8 与 Q1 模块图）

目标：把"生成任务寿命外置"移植做成局部实现替换而非重写。**光留接口不够**，需 3 条行为纪律 + 接口边界 + 配置接线。

**3 条行为纪律（现在必须遵守）**：
1. 执行器位置无关：executor=(turn_id,plan,deps) 纯执行单元，不依赖 request/FastAPI 上下文/进程内专属状态→可从 web 进程内任务原样搬到队列 worker。
2. TurnPlan/上下文可序列化：纯数据(pydantic/JSON)，不含活对象(连接/闭包/句柄)→队列 job payload 可序列化，兼喂 D8 回放与评估复现。
3. 写入幂等(turn_id 键)：助手消息按 turn_id upsert 非盲 INSERT；用户消息 UNIQUE(conversation_id,client_msg_id)→broker 至少一次红投不重复消息。

**接口边界（现在=接口+进程内实现，未来=换实现）**：
| Seam | 现在 | 未来 | 双重收益（现在就值） |
|---|---|---|---|
| TurnRunner/Scheduler | submit(turn_id,plan)->handle；InProcessRunner(asyncio.Task+注册表) | QueueRunner(broker) | handler 不直接 create_task，派发可换 |
| DeltaChannel | publish/subscribe(turn_id,from_offset)；InProcessChannel(asyncio.Queue) | RedisStream/PGNotify/DBPoll | executor 发增量/SSE 订阅走它，②完善换后端；offset 铺回放 |
| Repositories | Message/Turn/Audit/LearningState Repo；SqliteRepo | PgRepo | DB 迁移局部化；纯存储测试 fake repo(T1/T3) |
| TurnSlot/ConversationLock | acquire/release；部分唯一索引+轮询 | PG advisory lock | D3 机制 DB 无关，迁移不返工 |
| TurnRecovery | reclaim_orphans() owner 感知；启动扫描+instance UUID/心跳 | broker 红投+租约 reaper | 恢复可换；gunicorn 滚动重启本就必需 |
| ModelClient | stream chat+tool calls 接口；openai 兼容 | 换供应商/前置限流·缓存·队列 | D-model 可换；50× 瓶颈#1 限流缓存插此后 |
| 配置/DI 组合根 | config 选实现，FastAPI Depends 接线 | flip config 到 queue/redis/pg | 迁移=配置+新实现 |

**纪律与权衡（避免过度设计）**：只留接口+进程内实现+配置槽，**绝不现在写投机实现**（不引 broker/Redis/PG 依赖、不写队列 worker、不建通用插件框架）。大多数 seam 现在就回本（Repo→可测试、ModelClient→供应商切换、TurnSlot→D3 解耦、DeltaChannel→executor 本就要发增量、Runner→handler 本就要派发）；纯未来的仅配置槽 queue/redis/pg 模式——留槽不造实现。成本=少量间接/样板（turn_id 贯穿抵消）；收益=2E/3E 局部替换。
**最小集**：3 纪律 + Runner/DeltaChannel/Repo/TurnSlot/Recovery/ModelClient 六接口 + DI 配置槽；与 B4 策略扩展同源（接口+注册）。（用户已确认采纳，2026-11-21）
**映射**：接口即 Q1 架构图模块边界；G8 实现指引、B1 位置无关、C2/C3 幂等恢复、D8 可序列化快照、I1 演进落地。前移约束：D1 turns 带 owner+租约/写入幂等；D2 DeltaChannel offset；D5 TurnPlan 可序列化/executor 位置无关。

---

## D4 权威源分层

状态：已决策（2026-11-21）
影响需求：A3/B8/G2/G4/G5、C4、D8；上游 D0；下游 D1/D3/D7/D8

### 背景与约束
- Q1 Q2 要求四类数据各自权威源：①原始材料及解析/检索产物 ②对话消息与轮次状态 ③学习进度/答题记录 ④每轮上下文/策略版本/执行记录。
- C4：DB 为权威，进程内不持权威状态。完整历史 ≠ 模型上下文。Q2 预置材料片段、不做上传解析。
- seams 约束：Repo 接口（SQLite→PG）、上下文/plan 可序列化。

### 子决策 4.1 权威模型（已定 C + append-only 方向，scope 待确认）
| 候选 | 机制 | 利 | 弊/后果 |
|---|---|---|---|
| A 状态表权威 | messages/turns/learning_state 为当前态权威；audit 追加 | 读直接、简单、Q2 友好 | 历史变更需额外审计承载 |
| B 事件溯源 | 追加事件日志为权威，当前态=投影 | 可回放/审计强 | 投影/回放/一致性复杂，Q2 过度 |
| **C 混合（选定基础）** | 当前态用状态表；audit/答题记录追加只读；学习状态由事件更新 | 兼顾直读与可追溯 | 学习状态更新须与答题记录事务一致 |
- 用户追加约束：在 C 基础上**禁止 UPDATE/DELETE，只 append-only**（immutability 原则）。
- **真实张力**：与 D1 轮次状态机（status 是 UPDATE）、D3 running 槽（部分唯一索引依赖改 status）、部分回复刷盘（UPDATE content）冲突；no-delete 与擦除冲突（物理不删⇒擦除靠 crypto-shred+tombstone）。
- 调和：权威业务记录 append-only（turn_events/message_deltas/answer_events/audit/materials）；当前态=派生投影（最新事件/聚合，可重建非权威）；running-slot 锁=可变协调（非业务数据，豁免）；擦除=append tombstone+crypto-shred。
- **实质漂向 B（事件溯源）**：权威=append-only 日志，状态表降为派生投影；代价=投影/派生逻辑+更多行+复杂度↑。
- **scope 已定：乙（分层），2026-11-21**。 framing：这不是"为工期妥协"，而是**界定 append-only 的适用范围**——append-only 适用于天然不可变记录（audit/materials/answer_events）；messages/turns/learning_state 用可变状态表（C 原样，D1/D3 简单）；全量 append-only 作演进。
- 甲（Q2 全量 append-only/事件溯源）已在 4.1 因投影复杂度对 Q2 过度被否；再选甲等于把否掉的方案请回来，决策不一致→维持否。
- 乙后果：D1 轮次 status 可 UPDATE、D3 running 槽部分唯一索引按原设计成立、部分回复可 UPDATE 刷盘；擦除对可变状态表可物理删（Q2），材料/审计走 crypto-shred+tombstone。

### 子决策 4.2 四类数据权威与存放（推荐）
| 数据类 | 权威 | 派生/瞬态 | Q2 落地 | 设计演进 |
|---|---|---|---|---|
| 原始材料 | 原文文件（磁盘/对象存储） | — | 预置片段存 DB（material_snippets）为权威 | 对象存储 |
| 解析/检索产物 | 派生（可由原文重建） | 分块/嵌入/索引 | 无解析，预置片段 | chunk+向量索引流水线 |
| 消息+轮次状态 | DB（messages/turns） | 内存流缓冲瞬态（节流刷盘） | DB | PG |
| 学习进度/答题 | DB（learning_state/answer_events） | — | DB 预置+可选更新 | 事件投影 |
| 每轮上下文/策略/执行 | DB（turn 审计） | — | plan 引用+快照、planned/actual、model/tool calls | — |

### 子决策 4.3 上下文记录方式（已定 B：纯引用，2026-11-21）
| 候选 | 利 | 弊/后果 |
|---|---|---|
| A 全量渲染快照 | 精确可复现 | 体积大；**删除后仍保留被删内容→违反擦除** |
| **B 引用（选定）**：message_ids+snippet_ids+plan_version+窗口参数 | 紧凑；**删除后引用解析为空/tombstone，内容不可复现→符合擦除权** | 删除后该轮上下文不再可复现（期望行为） |
| C 混合（引用+hash+关键 inline） | 删除后关键内容存活 | **inline 保留用户明确要求删除的内容→违反擦除语义，弃** |
- 用户裁决：删除就应让内容指向为空，用户明确要求删除的内容不应可复现→选 B，弃 A/C。
- 机制：audit 只存引用 ID+metadata（策略版本/token/检查）；删除→源内容移除→引用解析为空/tombstone（优雅处理不报错）。
- 后果（完备）：删除后上下文不可复现（复现性让位擦除权）；评估用活数据不受影响；需优雅处理悬空引用。喂 G5/D1/D8。

### 子决策 4.4 Q2 预置材料存放（已定 C + 内容 hash insert-or-ignore + seed_manifest_hash，2026-11-21）
| 候选 | 利 | 弊 |
|---|---|---|
| A DB rows | SQL 工具可查、事务、Repo 一致 | 种子需脚本 |
| B JSON 文件 | 版本化固定用例简单 | 工具读文件不走 Repo、无 SQL 查询 |
| **C JSON 种子→初始化载入 DB（选定）** | 版本化 fixture（E1/E2 复现）+ DB 运行时查询 | 初始化载入步骤 |
- 用户细化：按**内容 hash 做 insert-or-ignore**（非 update，与 4.1 append-only 一致）→重复跑不插重复行（E6 幂等 seeding）。
- **seed_manifest_hash 记元数据表**：E2 控制变量凭据，证明两跑同种子。manifest=预置材料 HMAC ID 集合+用例定义+初始数据版本，规范化排序+canonical 序列化后哈希（确定性）；seed 用固定 HMAC key 保证 ID/hash 跨跑稳定；模型/参数/策略版本另按 run 记录。

### 子决策 4.5 材料存储：内容寻址 + 不可变桶 + 信封加密（已定 (a)，2026-11-21）
- 用户决策：内容寻址 hash 为 key + 不可变桶；调和取 **(a) 加密粉碎**，细化为：
  - **per-user KEK + per-object DEK（信封加密）**：DEK 加密对象，KEK 包裹 DEK，KEK 在 KMS。
  - **内容 ID 用 HMAC（per-user key）而非裸 SHA**：防跨用户指纹关联/存在性泄露；去重退化为用户内。
  - **删除 = 销毁 KEK + 消息侧 tombstone**（存储层密文不可读 + 应用层引用返回空，双层擦除）。
- CAS 价值：更新生成新 HMAC ID、旧对象不变→历史引用恒指向当时确切字节；用户内去重；防篡改。
- 不可变桶价值：WORM/object-lock 对象不被改写/删除→引用恒可解析。
- **必须写明的后果**：
  - KMS 在每次读关键路径（unwrap DEK+解密）→缓存 unwrapped DEK（短 TTL）。
  - 缓存 vs 擦除即时性：缓存 DEK 在 KEK 销毁后仍可解密至 TTL→**短 TTL + 擦除时主动 purge 该用户缓存 DEK**。
  - KMS 降级 **fail-closed**：未缓存读拒绝/工具返回 unavailable，轮次优雅降级；**不 fail-open**（过期密钥会解密已擦除内容）。
  - **KEK 粒度 vs G5 granular 删除**：销毁 KEK=整用户擦除；G5 单对话/话题删除=**销毁相关对象 DEK**（per-object 粒度）；KEK 仅整用户。
  - 共享材料：材料属话题可被多对话引用；删对话=tombstone 其消息/审计引用，不动共享话题材料；删话题才销毁话题材料 DEK。
  - HMAC key per-user，擦除时一并销毁；seed 用固定 key。
  - 不可逆 guardrail：销毁需授权+审计；误销毁=永久损失（宽限期 vs 即时擦除权衡）。
- Q2 简化：预置片段存 DB、ID=HMAC 内容 ID、append-only insert-or-ignore、可物理删；不引真实 KMS/对象存储；信封加密+不可变桶+加密粉碎是迁对象存储的生产设计。
- 检索：初期关键词查预置片段；演进向量索引。
- **已确认（2026-11-21）**：KEK 粒度调和（对话/话题删除用 per-object DEK 销毁、KEK 仅整用户）+ KMS 降级 fail-closed + 擦除缓存失效。用户补两前提：
  - **前提 A：wrapped DEK 存独立可删 key store，不内联进不可变对象元数据**（否则对象不可变连 DEK 锁死、备份删不净）。不可变桶只存密文。
    - critical 补充：整用户擦除（毁 KEK）备份天然无害；**granular 擦除（删 wrapped DEK 记录、KEK 仍活）若 key store 备份保留 wrapped DEK 则可恢复→不干净**。故 DEK 也做 **KMS 托管密钥**，granular 擦除=KMS 调度销毁 DEK，备份失效；KEK/DEK 统一 KMS 销毁机制。代价=per-object KMS 密钥数/成本/配额。（或要求 key store 备份可 purge，运维更难。）
  - **前提 B：擦除缓存失效全集群生效，用 per-user key_epoch 自增让旧缓存自然失效，不只清本进程**。
    - 机制：缓存条目带 (DEK, epoch_at_cache)；读时比对共享存储当前 epoch，不一致→失效→重取（已毁则失败）→fail-closed。epoch 在共享权威存储单调自增，全集群可见。状态式收敛优于 pub/sub 广播（广播会漏）。
    - 后果：擦除延迟由 epoch 检查新鲜度界定（建议读穿透/极短 TTL）；per-user epoch 偏粗（granular 擦除过度失效该用户全部缓存，安全但性能代价，可 per-conversation epoch 细化）；epoch 自增原子+持久，先增 epoch+毁密钥再确认擦除；读路径多一次共享 epoch 读（比 KMS 便宜）；50× 多节点同样适用。

### 推荐汇总
混合权威（状态表+追加审计）；DB 为对话/状态/审计权威；原文权威+派生可重建；上下文=纯引用（删除指向空，4.3=B）；材料=内容寻址 hash+不可变桶（4.5，已定：加密粉碎）；Q2 预置=JSON 种子→DB；演进=对象存储+向量索引。

### 选定方案（已决策 2026-11-21）
- 4.1 权威模型：**C 混合 + append-only 分层（乙）**——audit/materials/answer_events append-only；messages/turns/learning_state 可变状态表；全量 append-only 作演进。界定适用范围，非工期妥协。
- 4.2 分层：DB 为对话/状态/审计权威；原文权威+派生可重建（采纳）。
- 4.3 上下文记录：**B 纯引用**（删除指向空/tombstone、内容不可复现）。
- 4.4 Q2 预置：**C JSON 种子→DB + 内容 hash insert-or-ignore + seed_manifest_hash**（E2 凭据）。
- 4.5 材料存储：**内容寻址 HMAC + 不可变桶 + (a) 信封加密粉碎**（per-user KEK/per-object DEK 均 KMS 托管；删除=KMS 销毁 KEK/DEK+消息 tombstone；wrapped DEK 独立可删 key store；per-user key_epoch 全集群缓存失效；fail-closed 降级）。

### 放弃方案及原因
- 4.1 甲（全量 append-only/事件溯源）：投影/派生复杂度对 Q2 过度→否；选乙是界定 append-only 适用范围，非妥协，维持对甲的否。
- 4.3 A 全量快照 / C 混合 inline：删除后仍保留用户明确要求删除的内容，违反擦除语义/隐私→弃。选 B 纯引用。
- 4.5 (b) governance：擦除依赖特权流程、治理复杂→弃；(c) 版本化+删除标记：版本保留与擦除平衡复杂、真擦除仍需特权 purge→弃。选 (a) 信封加密粉碎（不可变+擦除两全）。
- 4.5 裸 SHA 内容 ID：跨用户指纹关联/存在性泄露→弃，改 per-user HMAC。
- 4.5 DEK 内联不可变元数据：对象不可变锁死 DEK、备份删不净→弃，独立可删 key store + KMS 托管。
- 4.5 仅清本进程缓存：多 worker/节点擦除不即时→弃，per-user key_epoch 全集群收敛失效。

### 对下游的影响
- D1：状态表 schema（messages/turns/learning_state/answer_events/audit）+ owner/租约字段。
- D3：锁基底=DB 状态表。
- D7：上下文构建器输出引用+快照（4.3）。
- D8：审计=追加只读记录，评估直读。

---

## D1 轮次模型与状态机

状态：已决策（2026-11-21）
影响需求：A5/A6/A2/A3、C1/C3、T1/T3；上游 D4(乙)/D0；下游 D2/D3/D6/D8

### 背景与约束
- D4 乙：messages/turns/learning_state 可变状态表（status 可 UPDATE、部分可刷盘）；audit/materials/answer_events append-only。
- D0：SQLite WAL + gunicorn 多 worker；seams：owner/租约、写入幂等、plan 可序列化。
- ③ owner 感知恢复（gunicorn 滚动重启必需）；A5 轮次一等实体；A2 历史确定顺序+轮次状态。

### 子决策 1.1 实体模型（推荐）
- conversations(id, topic_id, user_id, strategy_name/version, created_at)
- turns(id, conversation_id, turn_seq, status, planned_strategy/version, actual_strategy/version, fallback_reason, owner_worker, lease_expires_at, client_msg_id, parent_turn_id, error_code, interrupt_reason, started_at, finished_at)
- messages(id, conversation_id, turn_id, role, content, msg_seq, is_partial, created_at)
- model_calls / tool_calls / turn_audit（append-only，D8 细化字段）
- learning_state（可变）/ answer_events（append-only）
- material_snippets(id=HMAC, topic_id, content)（append-only insert-or-ignore）
- metadata(seed_manifest_hash, schema_version)
- worker_liveness(instance_uuid, last_heartbeat) + running-slot 协调（D3）

### 子决策 1.2 轮次状态机（已定 2026-11-21）
- Q2 实际流转：**running → completed / failed / interrupted**（三者皆终态）。
- schema CHECK 保留 **pending**，注释"预留给 2E 入队未领取"，**Q2 不写入 pending**（抢槽即 running）。
- **interrupted vs failed 是语义不是技术**：failed 带 error_code（模型报错、工具超时）；interrupted 带 reason（drain 超时、用户取消、进程回收）。UI 文案不同→分开。
- **只允许 running → 终态，禁止终态复活**。重试 = 新建 turn 带 parent_turn_id，不在原行改。

### 子决策 1.3 消息顺序与 seq（推荐，D3 细化）
- 每对话单调 turn_seq + msg_seq；抢槽后分配，用户消息与回复相邻→成对不交错（T3）。
- GET 按 msg_seq 排序，带 turn_id+status（A2）。

### 子决策 1.4 部分回复持久化（已定 A + 占位行，2026-11-21）
- 选 **A UPDATE-in-place**（乙可变状态表）。
- **关键：抢槽同一事务内就建 assistant 消息行（空内容）占住 msg_seq**。否则"生成完才插 assistant 行"→中断时库里只有用户消息无回复行→T3 成对有序在失败场景断。占位后中断该行仍在、内容停半截、seq 关系完好。
- 配套三件事：
  1. messages 加 **is_partial**（或 message_status）：生成中 true，最终写完 false。
  2. **上下文构建必须排除 partial 行**（否则下一轮把半截话当历史喂模型——最常见事故）。
  3. GET 可返回 partial 并打标；**审计只记最终版**，半成品不入 append-only 表。

### 子决策 1.5 owner/租约与恢复（已定 甲，2026-11-21）
- 选 **甲 lease/heartbeat**：turns.owner_worker + lease_expires_at；worker_liveness 心跳续租。
- 启动恢复（**instance UUID + 心跳新鲜度，不用 pid**，详见 D8.7）：扫 running，回收 owner instance 心跳过期（now-last_heartbeat>新鲜度 TTL）者→标 interrupted(reason=process_restart)、保留部分（is_partial 行）、释放槽。全量重启=所有旧 instance 心跳过期→全回收；滚动重启=仅被重启 instance 过期，兄弟心跳新鲜不动。检测延迟≤TTL（T1 测试计及）。
- 乙 pid 简化弃（pid 复用风险、跨机不适用）。

### 子决策 1.6 幂等（推荐）
- UNIQUE(conversation_id, client_msg_id) 去重（C2）；assistant 按 turn_id upsert（seam 纪律 3）。

### 选定方案（已决策 2026-11-21）
- 1.1 实体模型：turns/messages/audit/learning_state/answer_events/material_snippets/metadata/worker_liveness（messages 加 is_partial；turns 加 parent_turn_id/error_code/interrupt_reason）。
- 1.2 状态机：running→completed/failed/interrupted；CHECK 预留 pending（2E，Q2 不写）；interrupted(reason) vs failed(error_code) 语义分开；禁终态复活，重试=新 turn+parent_turn_id。
- 1.3 seq：抢槽后分配，用户/回复相邻成对（T3）。
- 1.4 部分回复：A UPDATE-in-place + 抢槽同事务建 assistant 占位行；is_partial 标记；上下文排除 partial；GET 可返 partial 打标、审计只记最终。
- 1.5 owner：甲 lease/heartbeat，owner 感知恢复。
- 1.6 幂等：UNIQUE(conversation_id,client_msg_id)；assistant 按 turn_id upsert。

### 放弃方案及原因
- 1.4 B append deltas：乙已可变状态表，UPDATE 更简；部分回放非 Q2 必需→弃（append-only 审计另记最终）。
- 1.4 生成完才插 assistant 行：中断时缺回复行→T3 失败场景成对有序断→弃，改抢槽同事务占位。
- 1.5 乙 pid 简化：pid 复用风险、跨机不适用→弃，选 lease/heartbeat。
- 1.2 终态复活/原行重试：破坏状态机不可逆与审计→弃，重试=新 turn+parent_turn_id。
- 1.2 Q2 写入 pending：Q2 抢槽即 running，pending 仅 2E 入队语义→CHECK 预留但不写。

### 对下游的影响
- D2：interrupted 态语义、部分落库方式（1.4）。
- D3：running-slot 抢槽 + seq 分配（1.3）。
- D8：model_calls/tool_calls/audit 字段（1.1）。

---

## D2 断线语义

状态：已决策（2026-11-21）
影响需求：A1/A4、T2、G6；上游 D1；下游 D3（槽位归属与持有期）

### 背景与约束
- D1：assistant 占位行 + is_partial + UPDATE 刷盘；interrupted(reason=drain 超时/用户取消/进程回收)；禁终态复活。
- seams：TurnRunner（detached task）、DeltaChannel（publish/subscribe offset）。
- ②跨 worker 扇出受限（进程内队列）；③孤儿恢复（D1 lease）。

### 子决策 2.1 断连行为（已定 A，2026-11-21）
| 候选 | 机制 | 利 | 弊/后果 |
|---|---|---|---|
| **A 后台继续（推荐）** | 生成=detached task，SSE=订阅者；断连取消订阅不取消任务；跑完落库 completed | 贴合关页面重开+多端；T2 断言干净（completed+完整）；不浪费 token | 需任务注册表+drain+孤儿恢复（D1 已备） |
| B 断连即取消 | 断连中止生成，标 interrupted(reason=user_disconnect)，保留部分 | 实现略简、省后续 token | 多端一端断连杀另一端观看；浪费已生成；需区分断连 vs 显式取消 |
- **已定 A**：断连不取消生成；**实际取消需显式取消端点触发**（见 2.6）。与 D1 一致（interrupted 仅 drain/显式取消/回收）。

### 子决策 2.2 部分刷盘（D1 约束）
- 节流 UPDATE assistant 占位行 content，is_partial=true；间隔~500ms 或每 N chunk。
- 完成：content 最终 + is_partial=false + turn completed（同事务）。

### 子决策 2.3 重连视图（D1/②约束）
- GET 历史：running 返回 partial（is_partial 打标）；completed 返回完整。
- 可选 resume-stream 端点（P2，②跨 worker 用 DB 轮询）；Q2 重连=GET。

### 子决策 2.4 完成/失败信号（A1）
- SSE 终止事件：done（completed）/ error（failed+error_code）/ interrupted（+reason）。

### 子决策 2.5 interrupted 触发（D1 已定）
- drain 超时、用户显式取消、进程回收/重启恢复。**断连不触发（A）**。

### 子决策 2.6 显式取消端点（已定，2026-11-21）
- 端点：POST /conversations/{id}/turns/{turn_id}/cancel（仅 running 有效）。
- 机制（跨 worker，②）：取消请求可能落到非 owning worker→**DB 写 cancel_requested 标志**；owning worker 生成循环每 chunk 间检查标志→中止→标 interrupted(reason=user_cancel)、保留 partial、释放槽。DB 中介取消，跨 worker 成立。
- 后果：取消非即时（延迟=检查间隔）；与完成竞态→若已终态则 no-op 返回当前状态（禁终态复活 D1）；幂等；释放槽供下一轮。
- Q2：实现该端点以支撑 interrupted(user_cancel)；T2 测断连（A 下→completed），取消端点另测。

### 选定方案（已决策 2026-11-21）
- 2.1 A 后台继续：断连取消订阅不取消任务，跑完 completed。
- 2.2 节流 UPDATE 占位行（is_partial），完成同事务置 false+completed。
- 2.3 重连=GET（partial 打标/完整）；resume-stream P2。
- 2.4 SSE 终止事件 done/error/interrupted。
- 2.5 interrupted 触发=drain 超时/显式取消/进程回收；断连不触发。
- 2.6 显式取消端点→DB cancel_requested→owner 中止→interrupted(user_cancel)。

### 放弃方案及原因
- 2.1 B 断连即取消：多端一端断连杀另一端观看、浪费已生成、需区分断连 vs 显式取消→弃。选 A 后台继续 + 显式取消端点。

### 对下游的影响
- D3：running 槽由 detached task 持有整轮（非 HTTP 请求），断连不释放槽。

---

## D3 并发串行化

状态：已决策（2026-11-21）
影响需求：C1/C2、T3；上游 D0/D1/D2；下游 —

### 背景与约束
- D0 SQLite WAL + gunicorn 多 worker；D1 抢槽同事务建 user+assistant 占位+seq、lease；D2 槽由 detached task 持有整轮。

### 子决策 3.1 串行化机制（D0/D1 约束，推荐）
- 每对话整轮串行：部分唯一索引 turns(conversation_id) WHERE status='running' → 每对话至多一个 running。
- 抢槽=原子 INSERT turn(running)（短事务）；**同事务建 user msg + assistant 占位 + 分配 turn_seq/msg_seq**（D1 1.4）。
- 冲突→等待（3.2）；完成/中断/回收改终态释放槽。
- 跨进程：SQLite WAL 写串行 + busy_timeout 保证 INSERT 原子；部分唯一索引兜底。
- **先抢槽再落库 user msg**（seq 顺序=执行顺序，成对不交错 T3）。

### 子决策 3.2 等待/超时（已定 A，2026-11-21）
| 候选 | 机制 | 利 | 弊 |
|---|---|---|---|
| **A 轮询等待+超时拒绝（推荐）** | 冲突→poll slot(~150ms)直到空或超时→超时 **409 Conflict**(conversation_busy)+Retry-After | 简单、有界等待 | 超时拒绝需客户端重试 |
| B 无限等待 | poll 直到空 | 不拒绝 | 长轮堆积、请求挂死 |
| C 排队事件 | SSE 先发 queued 后台排队 | UX 好 | 复杂 |
- 推荐 A：poll~150ms，超时~30-60s→**409**，客户端重试（client_msg_id 幂等保不重）。
- **状态码语义（503 不合适，用户质疑成立）**：503=服务器整体不可用/过载（全局），此处是单对话锁竞争、服务器健康→范畴错误；误用触发 LB 健康检查/熔断/监控告警/重试风暴，把健康 per-conversation 忙当服务宕机。**409 Conflict**=资源当前状态冲突（有 running turn），配 error_code=conversation_busy+Retry-After，幂等重试。423 Locked 更字面但 WebDAV obscure；429 速率配额语义不符；408 等客户端超时方向反。

### 子决策 3.3 幂等（D1 约束）
- UNIQUE(conversation_id, client_msg_id)：重试同 client_msg_id→返回已有 turn，不新建。

### 子决策 3.4 槽与 lease（D1 约束）
- 槽=status running 行；lease 过期/owner 死→恢复标终态释放槽（D1 1.5）。

### 选定方案（已决策 2026-11-21）
- 3.1 每对话整轮串行：部分唯一索引 running 槽；抢槽短事务同建 user+assistant 占位+seq；先抢槽再落库 user msg；WAL+busy_timeout 跨进程原子。
- 3.2 A 轮询等待+超时拒绝：poll~150ms，超时~30-60s→409 Conflict(conversation_busy)+Retry-After，幂等重试。
- 3.3 幂等：UNIQUE(conversation_id,client_msg_id)，重试返回已有 turn。
- 3.4 槽=running 行；lease 过期/owner 死→恢复标终态释放槽。

### 放弃方案及原因
- 3.2 B 无限等待：长轮堆积、请求挂死→弃。
- 3.2 C 排队事件：UX 好但复杂，Q2 过度→弃。
- 3.2 拒绝码 503：服务器整体不可用语义，此处单对话锁竞争服务器健康→范畴错误（触发 LB/熔断/告警/重试风暴）→弃，用 409。423 WebDAV obscure、429 速率配额、408 方向反→均弃。

### 对下游的影响
- 执行器：抢槽事务边界（短事务，生成在事务外）；T3 两进程/两连接验证。

---

## D-model 模型 API 供应商/模型

状态：已决策（2026-11-21）
影响需求：B7/A1/D8/E3/E2/H6；上游 独立集成层；下游 执行器实现

### 背景与约束
- 真实模型 API（H6）；≥1 工具的真实 tool call 运行示例（B7）；流式（A1）；token 计量（E3）；评估固定模型+参数（E2）。
- ModelClient seam：executor 依赖接口非具体 SDK→供应商可换、50× 限流/缓存可插此后。

### 子决策 m.1 供应商/模型（待用户：手上哪家密钥）
| 候选 | SDK/协议 | 工具调用 | 流式 | token 字段 |
|---|---|---|---|---|
| OpenAI GPT | openai SDK | tools/function calling | SSE delta.content/tool_calls | usage.prompt/completion_tokens |
| Anthropic Claude | anthropic SDK | tool_use blocks | content_block_delta events | usage.input/output_tokens |
| DashScope Qwen | openai 兼容端点 | 同 OpenAI | 同 OpenAI | 同 OpenAI |
| 其他兼容(DeepSeek/Moonshot/本地) | openai SDK+base_url | 同 OpenAI | 同 OpenAI | 同 OpenAI |
- OpenAI 兼容覆盖最广（DashScope/DeepSeek/Moonshot 走 openai SDK+base_url）。
- **已定（2026-11-21）：DashScope Qwen + OpenAI 兼容端点**（用户密钥为 qwen）。
  - SDK：openai SDK，base_url=https://dashscope.aliyuncs.com/compatible-mode/v1；密钥 env DASHSCOPE_API_KEY（H3 不入库）。
  - 工具调用：OpenAI tools/function calling（qwen3.8-max 支持）；流式 SSE delta.content/delta.tool_calls。
  - token：usage.prompt_tokens/completion_tokens；**流式需 stream_options={include_usage:true} 才返 usage**（E3 计量关键）。
  - 适配器：OpenAICompatAdapter（ModelClient seam 实现），executor 消费归一事件。
- **模型标识+params：固定预设值，可经 env/config 覆盖**（model=qwen3.8-max、temperature=0.7、max_tokens=2048、top_p=0.9）。
- **E2 一致性仍在运行期保证**：评估 harness 读单一 model+params 配置源，对两策略/两次跑施加同一配置，并随 run 记录模型标识+params（可追溯）。E2 要求运行期一致，由单配置源+记录强制。模型须支持 tools（qwen3.8-max 支持 function calling）。

### 子决策 m.2 ModelClient 接口归一（推荐）
- 接口 stream_chat(messages, tools, params) -> AsyncIterator[Delta|ToolCall|Usage]；归一不同供应商 chunk/tool/usage 格式。
- executor 只消费归一事件；适配器封装供应商差异。
- 评估固定 params（temperature/max_tokens/top_p…）随 run 记录（E2）。

### 子决策 m.3 工具协议（B7）
- 预置材料片段查询工具；模型发起 tool call→执行→结果回传→继续生成；适配器翻译供应商 tool 协议。

### 选定方案（已决策 2026-11-21）
- m.1 DashScope Qwen + OpenAI 兼容端点（OpenAICompatAdapter，base_url compatible-mode/v1，DASHSCOPE_API_KEY）；模型标识+params 预设 qwen3.8-max/0.7/2048/0.9，可经配置覆盖；流式 include_usage 取 token。
- m.2 ModelClient seam 归一事件；评估单配置源 + 随 run 记录（E2 运行期一致）。
- m.3 OpenAI tools 协议；预置材料片段查询工具，真实 tool call 循环。

### 放弃方案及原因
- Anthropic 单独适配器：用户无密钥、协议差异大（tool_use/content_block_delta/input_output_tokens）→弃。
- 原生 dashscope SDK：非 OpenAI 兼容、额外协议→弃，用 OpenAI 兼容统一（覆盖最广）。
- 设计期固定模型/params 值：用户选择开发后手动调→弃固定，改预留预设值 + 运行期单配置源强制 E2 一致。

### 对下游的影响
- 执行器模型循环/工具循环按归一事件实现；D8 token 字段按供应商 usage 映射。

---

## D5 策略职责边界（纯规划器）

状态：已决策（2026-11-21）
影响需求：B2/B3/B4/B6、A6；上游 D1；下游 D6/D7/执行器

### 背景与约束
- B2 策略决定：指令/本轮上下文/允许工具。B4 新增策略不改存储/HTTP/执行器。B6 plan 构建阶段异常→默认策略回退；默认也失败→turn failed+信号+保留用户消息。
- seams：TurnPlan 可序列化、executor 位置无关。D1 审计 planned/actual+fallback_reason。

### 子决策 5.1 接口契约（已定 2026-11-21）
- plan(PlanInput) -> TurnPlan。
- PlanInput（executor 装载，纯数据）：user_message、history 候选、learning_state、material_candidates、conversation_meta、**config=窄化 StrategyConfig**（不含 model params）。
- TurnPlan（可序列化纯数据）：instructions、context（选定消息/片段引用+窗口参数）、allowed_tools（⊆注册工具）、**plan_schema_version**（G8 演进）。
- **不含 model params**（E2 控制变量；params 来自独立配置，策略不覆盖）。
- **候选池边界由 config 固定且两策略完全一致**（否则 E2 失效）：history/material 候选池由配置界定、对两策略相同；策略只在同一池上选择/组装差异，allowed_tools 可不同（属策略行为），数据池必须同。

### 子决策 5.2 纯规划器边界（已定 2026-11-21）
- plan() **纯到连时钟/随机/环境变量都不碰**；需要则塞进 PlanInput（now/random_seed/env 派生配置由 executor 注入）。不调模型/不执行工具/不读库/不写库。
- executor 校验 plan（tools⊆注册、引用有效、plan_schema_version 兼容）→跑统一循环。
- 收益：给定 PlanInput 完全确定→可复现/可单测/可序列化（队列 seam）/位置无关；新增策略=新类+注册（B4）。
- 与 5.1 协同：纯+池来自 PlanInput→保证两策略候选池一致（E2）。

### 子决策 5.3 上下文构建器调用方（D7，已定 2026-11-21）
- B2 策略决定上下文→策略.plan() 用 context builder 助手从 PlanInput 候选中选择/组装（窗口/摘要/检索片段）。
- context builder 是策略调用的纯助手（机制：窗口/摘要/检索）；executor 装载候选数据。
- 备选：executor 建上下文、策略只管指令+工具→违反 B2（策略须决定上下文）→弃。

### 子决策 5.4 回退阶段（B6，已定 2026-11-21）
- 回退仅包裹 plan() 构建阶段（含校验失败）：strategy.plan() 异常→catch→default.plan()→记 **fallback_reason（枚举**，如 strategy_plan_error/strategy_validation_error）。
- default.plan() 也异常→turn failed(error_code=strategy_plan_failed)+SSE error 信号+用户消息保留（claim tx 已落库）；fallback_reason 仍记原触发因。
- **执行器阶段失败（模型/工具）不触发策略回退**——属轮次级失败/重试。
- **planned/actual 都落审计**（各带 name+version）+fallback_reason 枚举+plan_schema_version（D1/D8）。

### 子决策 5.5 两策略（B3，已定 2026-11-21）
- 讲解优先 explain-first：先讲解再练习。
- 练习优先 practice-first：首轮提问探掌握，答错再讲解；允许判答案工具。
- 差异仅在 plan() 输出（指令/上下文/工具），公共执行器不变。

### 选定方案（已决策 2026-11-21，五条全锁）
- 5.1 plan(PlanInput)->TurnPlan；config=窄化 StrategyConfig（无 model params）；TurnPlan 含 plan_schema_version；候选池边界 config 固定且两策略一致（E2）。
- 5.2 plan() 纯到不碰时钟/随机/env（需要塞 PlanInput）；executor 校验+统一循环。
- 5.3 策略调用 context builder 纯助手选上下文；executor 装载候选。
- 5.4 回退仅 plan 阶段（含校验失败）；fallback_reason 枚举；default 失败→turn failed+信号+保留用户消息；执行器失败不回退；planned/actual 都落审计。
- 5.5 explain-first / practice-first，差异仅 plan() 输出。

### 放弃方案及原因
- executor 建上下文（策略只管指令+工具）：违反 B2 策略决定上下文→弃。
- model params 入 plan/StrategyConfig：破坏 E2 控制变量→弃，params 独立配置。
- plan() 碰时钟/随机/env：隐藏非确定输入破坏复现/单测→弃，全注入 PlanInput。
- 两策略候选池不一致：E2 混淆（输入数据差异非策略差异）→弃，config 固定同池。
- fallback_reason 自由文本：不可机器汇总→弃，用枚举。
- 执行器阶段失败触发策略回退：混淆轮次失败与策略规划失败→弃，回退仅 plan 阶段。

### 对下游的影响
- D6：注册 name→version→factory；planned/actual 审计。
- D7：context builder 作策略纯助手。
- 执行器：装载 PlanInput→校验 plan→统一循环；回退仅 plan 阶段。

---

## D6 注册表 + 版本化配置

状态：已决策（2026-11-21）
影响需求：B4/B5/B6/G7、A6；上游 D5/D1；下游 D7/执行器/评估

### 背景与约束
- B4 配置/注册切换，新增策略不改存储/HTTP/执行器。B5 版本管理+回滚。B6 默认回退+planned/actual。G7 实验分配（设计 P0/实现 P2）。
- D5 registry name→version→factory；StrategyConfig 窄化；候选池 config 固定两策略同。

### 子决策 6.1 注册表（推荐）
- name → {version → factory}；装饰器/entry 注册；旧版本保留（回滚）。
- 新增策略=实现接口+注册一行（B4）。

### 子决策 6.2 配置源与切换（推荐）
- 每对话 strategy(name,version) 存 conversations（创建/API 设定）；全局默认 config（默认策略+StrategyConfig+候选池边界）。
- 切换=改对话配置或全局默认；评估两策略=两独立对话各设策略（E2）。
- StrategyConfig/候选池边界来自配置，两策略一致（D5/E2）。

### 子决策 6.3 版本回滚（B5，推荐）
- 配置指向 (name,version)；回滚=改配置指旧版本（旧版本仍注册），无需发版。
- plan_schema_version 兼容校验（D5/G8）。

### 子决策 6.4 planned vs actual（推荐）
- planned=turn 开始从配置/分配解析的策略+version；actual=回退后实际；都落审计+fallback_reason 枚举。

### 子决策 6.5 默认策略（已定 explain-first，2026-11-21）
- default = **explain-first**（注册 name+version）；config 指定默认；B6 回退兜底用它。

### 子决策 6.6 实验分配（G7，设计 P0/实现 P2）
- 独立分配模块：stable hash(experiment_id, conversation_id/user_id)→bucket→策略；分配结果写对话；追踪实际策略。
- 稳定分组：同 conversation/user 在同实验恒同桶。Q2 实现 P2（per-conversation 显式配置已够评估）。

### 选定方案（已决策 2026-11-21）
- 6.1 注册表 name→{version→factory}，旧版本保留；新增策略=接口+注册一行（B4）。
- 6.2 每对话 strategy(name,version) 存 conversations + 全局默认 config（默认策略+StrategyConfig+候选池边界，两策略一致）。
- 6.3 回滚=改配置指旧版本（旧版本仍注册），无需发版；plan_schema_version 兼容校验。
- 6.4 planned（配置/分配解析）+actual（回退后）都落审计+fallback_reason 枚举。
- 6.5 default=explain-first。
- 6.6 实验分配：设计 P0（稳定哈希分组+分配写对话+追踪实际），实现 P2（Q2 per-conversation 显式配置够评估）。

### 放弃方案及原因
- 6.5 practice-first 作默认：explain-first 是更稳妥的通用教学兜底→默认选 explain-first，practice-first 作对比策略。
- 6.6 Q2 实现稳定分组：非最小服务必需、per-conversation 配置已够评估→实现 P2，仅设计。
- 回滚需发版/删旧版本：旧版本保留+配置指向即可回滚→弃发版式回滚。

### 对下游的影响
- 执行器：turn 开始解析 planned→plan→回退→actual 落审计。
- 评估：两独立对话各设策略，单配置源同模型/params/候选池（E2）。

---

## D8 审计 schema = 评估数据源

状态：已决策（2026-11-21）
影响需求：A6/A2、E3/E4/E5/E6、T4/T5；上游 D1/D5/D6/D4.3；下游 评估/读 API
（D7 上下文构建器机制仍待决策；D8 上下文引用按 D4.3 纯引用先行定义）

### 背景与约束
- A6 每轮 planned/actual+fallback+status；E3 逐轮执行信息+资源性能+行为检查；E6 run_id 区分两跑；D5.4 planned/actual+fallback_reason 枚举+plan_schema_version；D4.3 引用非内容；D1.4 审计只记最终。
- 闭合缺口1（读 API 审计暴露）+缺口2（重启恢复确定性，D1.5 细化）。

### 子决策 8.1 审计存储结构（已定 2026-11-21：分表 + plan 文档）
- turns（可变状态+审计摘要）：planned/actual_strategy+version、fallback_reason 枚举、plan_schema_version、context_builder_version、status、error_code/interrupt_reason、owner_instance/lease、started/finished_at。
- model_calls（append-only）：turn_id、**call_seq**、model_id、params(JSON)、input_tokens、output_tokens、latency_ms、created_at。
- tool_calls（append-only）：turn_id、**call_seq**、tool_name、args(JSON)、result_ref、latency_ms、was_allowed（⊆plan.allowed_tools）、created_at。
- **call_seq 跨 model/tool 统一单调**，重建轮内交错执行顺序。
- **plan 存文档（JSON）**：instructions+context 引用+allowed_tools+plan_schema_version+context_builder_version；**context 仍纯引用非内容**（D4.3 擦除一致；instructions 是策略产物非用户被删内容，可存）。
- **turn_context 审计=预选+工具取回 snippet refs**（D7.3）：plan 文档存初始预选，执行中工具取回 refs 累积入 turn_context，覆盖模型实际全部上下文（审计完整）。
- 指标分表（评估直读 SQL 汇总）；plan 整体存文档（结构灵活）。弃全 JSON blob（指标不可查询）。

### 子决策 8.2 逐轮指标聚合（E3，推荐）
- input/output_tokens=Σ model_calls；latency=finished-started（或 Σ model latency）；tool_count=count tool_calls。
- 执行信息：case_id/turn_index/model_id/params/strategy_version 随 turn/run 记录。

### 子决策 8.3 run_id 与评估标记（E6，推荐）
- eval_runs(run_id, seed_manifest_hash, model_id, params, strategy_versions, started_at)。
- conversation/turn 标记 eval_run_id+case_id+turn_index。
- 两跑同 seed_manifest_hash 证同种子；run_id 区分；单配置源同 model/params（D-model）。

### 子决策 8.4 行为检查（E4，已定 2026-11-21：可检验行为做成工具调用）
- **可检验行为做成工具调用**：ask_question / provide_explanation / judge_answer 等行为工具注册；策略指令模型发出→行为成为结构化 tool_call 记录，而非自由文本启发式。
- 检查项版本化于 eval config；结果存 eval_check_results(run_id, case_id, turn_index, check_name, passed, detail)。
- 自动检查断言 tool_calls：practice-first 首轮含 ask_question；judge_answer(wrong) 后含 provide_explanation；was_allowed 全 true（只调允许工具）；explain-first 先讲解后练习（工具顺序）。
- 后果：工具集超出 B7 最小材料查询（含行为工具）；策略指令须引导模型调用（影响 D5.5）；依赖模型遵循指令；质量类检查仍启发式/LLM judge P2。

### 子决策 8.5 读 API 审计暴露（闭合缺口1，已定 2026-11-21：messages+turns 两块）
- GET /conversations/{id}/messages 响应拆两块：**messages**［turn_id, msg_seq, role, content, is_partial］+ **turns**［turn_id, status, planned/actual_strategy+version, fallback_reason, error_code/interrupt_reason, 指标］。客户端按 turn_id 关联。
- 分页：messages 分页；turns 块覆盖所返回消息涉及的轮次（支持读完整历史 A2）。
- 可选 GET …/turns/{turn_id}：完整审计（model_calls/tool_calls/plan 文档/指标）。
- T4 读 turns 块验证 planned/actual/fallback；A2 执行状态明确。

### 子决策 8.6 审计只记最终（D1.4）
- assistant 最终版入 messages（is_partial=false）；partial 不入 append-only 审计。
- model_calls/tool_calls 是执行事件随发生追加；turn 终态写审计摘要+最终指标；中断轮次保留已发生事件+interrupted 状态。

### 子决策 8.7 重启恢复确定性（闭合缺口2，已定 2026-11-21：instance UUID + 心跳新鲜度，不用 pid）
- 每 worker 实例一个 **instance UUID**，心跳写 worker_liveness(instance_uuid, last_heartbeat)。**不用 pid**（避 pid 复用/OS 脆弱）。
- 回收 running 轮次其 owner instance 心跳过期（now-last_heartbeat>新鲜度 TTL）。
- **全量 vs 滚动由哪些 owner 心跳过期区分**：全量重启=所有旧 instance 过期→全回收；滚动重启=仅被重启 instance 过期，兄弟新鲜不动。
- 后果：检测延迟≤TTL（T1 测试计及/短 TTL）；instance UUID 稳定身份无 pid 复用问题；跨机适用（UUID 全局唯一）。

### 选定方案（已决策 2026-11-21）
- 8.1 分表（turns/model_calls/tool_calls）+ plan 存文档（context 纯引用）；call_seq 跨 model/tool 统一；context_builder_version。
- 8.2 指标聚合：token=Σmodel_calls、latency=起止差、tool_count=count。
- 8.3 eval_runs(run_id, seed_manifest_hash, model_id, params, strategy_versions)+turn 标记 run_id/case_id/turn_index。
- 8.4 可检验行为做成工具调用（ask_question/provide_explanation/judge_answer）；检查断言 tool_calls；eval_check_results 版本化。
- 8.5 GET 响应 messages+turns 两块；可选 turn 详情端点。
- 8.6 审计只记最终；model/tool 事件随发生追加。
- 8.7 instance UUID+心跳新鲜度区分全量/滚动重启，不用 pid。

### 放弃方案及原因
- 8.1 全 JSON blob：指标不可查询/汇总难→弃，指标分表+plan 文档。
- 8.1 plan 内联 context 内容：违反 D4.3 擦除→弃，plan 文档 context 仍纯引用。
- 8.4 自由文本启发式判行为：不可靠/不可机器确定→弃，可检验行为做成工具调用（结构化断言）；质量类仍启发式/LLM P2。
- 8.5 audit 内嵌每条消息：冗余/耦合→弃，messages+turns 两块按 turn_id 关联。
- 8.7 pid+start_time 判 owner：pid 复用风险/OS 脆弱/跨机不适用→弃，instance UUID+心跳新鲜度。

### 对下游的影响
- 评估脚本直读 model_calls/tool_calls/turns/eval_check_results 生成逐轮记录+对比表（E5）。
- 读 API 契约（8.5）闭合 T4/A2；恢复确定性（8.7）闭合 T1。
- **ripple**：8.4 行为工具→D5.5 两策略 allowed_tools/指令 + B7 工具集（含行为工具）；context_builder_version→D7 上下文构建器版本化。

---

## D7 上下文构建器

状态：已决策（2026-11-21）
影响需求：B8、E2；上游 D5/D4/D1；下游 执行器/评估

### 背景与约束
- B8 完整历史≠模型上下文；长对话/大材料处理；本轮上下文可追溯。
- D5.3 策略.plan() 调用纯助手；D5.2 纯无 IO；D5.1 候选池 config 固定两策略同；D4.3 输出纯引用；D1.4 排除 partial；D8.1 context_builder_version。
- Q2 最小：窗口+预置片段；摘要 P2(I5)；完整检索豁免。

### 子决策 7.1 角色与接口（推荐）
- 纯助手（strategy.plan() 内调用，无 IO）：输入 PlanInput 候选（history/learning_state/material_candidates/config）→输出 context 选择（message_ids+snippet_ids+window_params）入 TurnPlan.context。
- executor 装载候选（DB 读）+按引用渲染实际 prompt 调模型；审计存引用（D4.3/D8.1）。
- 机制：窗口选择/摘要(P2)/材料选择；context_builder_version 标记逻辑版本。

### 子决策 7.2 窗口机制（已定 2026-11-21）
- **token 预算 + 条数兜底**：主按 token 预算选轮，条数硬上限兜底（估算失败/安全帽）。
- **轮为原子**：窗口在轮边界切，整轮（user+assistant 对）纳入或排除，不拆半轮；**排除 is_partial/未完成轮**（D1.4，整轮排除）。
- **估算器全局唯一**：单一共享 token 估算器（纯函数，合 D5.2），版本固定保 E2 一致。
- 区分：估算器 token 用于窗口预算（近似）；实际 usage.prompt_tokens 来自 API 入审计（D8），两者不混。
- 演进：超窗旧轮→滚动摘要 digest（I5 P2）。候选池边界 config 固定两策略同（E2）。

### 子决策 7.3 材料选择（已定 2026-11-21：工具为主、预选≤3、取回入审计）
- **工具为主**（B7 反应式查询）；**预选 ≤3 条**（主动上限）；关键词/简单匹配（纯，无 IO）；演进 chunk+embed+top-k。
- **工具取回的片段也必须写进 turn_context**（否则审计不完整）：turn_context = 预选片段 refs + 工具取回片段 refs（执行中累积），覆盖模型实际看到的全部上下文。
- 仍纯引用（D4.3）：取回片段记 ref 非内容，删除指向空。
- 材料候选池 config 固定两策略同（E2）。

### 子决策 7.4 学习状态（推荐）
- 上下文含 learning_state digest（进度/知识点）；Q2 预置。

### 子决策 7.5 输出纯引用 + 版本（D4.3/D8.1，已定 2026-11-21）
- 输出 message_ids+snippet_ids+window_params（引用非内容）；删除指向空。
- **turn_context 含预选+工具取回 refs**（7.3，审计完整）；plan 文档存初始计划，turn_context 累积反应式取回。
- context_builder_version + 估算器版本随 plan/审计落库（E2 同版本、G8 演进）。

### 子决策 7.6 摘要（P2，设计）
- 滚动摘要超窗旧轮→digest；Q2 不实现（I5）；设计喂 B8 长对话答案。

### 选定方案（已决策 2026-11-21）
- 7.1 纯助手（strategy.plan() 调用，无 IO）；executor 装载候选+按引用渲染 prompt；审计存引用。
- 7.2 token 预算+条数兜底；轮为原子（整轮纳入/排除，排除 partial/未完成轮）；估算器全局唯一（纯、版本固定）；估算 token≠API 实际 usage。
- 7.3 工具为主、预选≤3；工具取回片段写进 turn_context（审计完整）；纯引用。
- 7.4 上下文含 learning_state digest（Q2 预置）。
- 7.5 输出纯引用；turn_context=预选+取回 refs；context_builder_version+估算器版本落审计。
- 7.6 摘要 P2（I5），仅设计喂 B8。

### 放弃方案及原因
- 7.2 仅最近 K 轮（无 token 预算）：长/短轮 token 差异大，K 固定不控预算→弃，token 预算+条数兜底。
- 7.2 拆半轮入窗：破坏 user/assistant 对完整→弃，轮为原子。
- 7.2 多处各自估算器：不一致破坏 E2/预算确定→弃，全局唯一。
- 7.3 预选为主/无上限：挤占窗口、材料应反应式按需→弃，工具为主+预选≤3。
- 7.3/7.5 审计只记预选片段：漏掉工具取回（模型实际用了）→审计不完整→弃，取回 refs 入 turn_context。

### 对下游的影响
- 执行器按引用渲染 prompt；评估同 context_builder_version+同候选池（E2）。
- B8 长对话/大材料设计答案由 7.2/7.3/7.6 演进支撑。

---

## 实现细化（2026-11-22，Q2 开工，用户拍板）

> P1–P6 全部采纳 + 三项修正。本节是 D0–D8 的实现粒度补充，不改变上游决策。

### 采纳的实现小项
- **P1 judge_answer=预设答案键**：种子含题库（questions：id/prompt/expected/acceptable/knowledge_point），工具规范化比对→确定可测；模型自判（检查与被检行为同源）弃。
- **P2 最小 API 扩展**：POST /conversations（建会话+指定策略）、PATCH …/strategy（切换）、GET …/turns/{id}（审计详情）。E2 独立会话/T4 切换/B7 审计可读的前提。
- **P3 eval=HTTP 驱动真实服务**：全栈证据（SSE/并发闸/幂等）；in-process 绕过 HTTP 层弃。
- **P4（被修正 1 覆盖）**：T1 改真重启（见下）；T3 仍存储层（题目允许两进程/两连接）。
- **P5 T5=固定小用例集两跑**（pytest 真实 API）；完整 3–5 用例两跑作交付归档（E6 本体）。
- **P6 省略 turns.lease_expires_at**：恢复统一走 worker_liveness 心跳新鲜度单权威（D8.7），避免 turn 级 lease 双权威同步；D1.1 字段列表据此收窄。

### 修正 1：T1 真重启测试
- pytest 管理真实服务子进程（uvicorn+临时 DB+真实 API）：①completed 轮次 kill→重启→GET 历史/状态正确；②running 轮次流式中途 kill→重启→心跳 TTL 过后回收 interrupted(process_restart)、partial 保留、槽释放。
- 后果：T1 计入真实 API 测试组（需密钥+进程管理 fixture）；存储层仍保留 fencing/回收机制单测（快、无 API）。

### 修正 2：评估状态隔离
- **每 run 独立 DB 文件 + 独立服务实例**；run 内**两策略臂独立用户**（预置 learning_state 完全相同）。
- 动机：learning_state 按 user+topic 权威（G4），同用户跨臂/跨 run 会经 answer_events/状态更新相互污染→E2/E6 失效。
- 后果：harness 管理服务生命周期（起停+种子）；eval_runs 行在各自 DB；两 run seed_manifest_hash 相同证同种子；对比表读导出记录而非共享库。materials 不可变种子共享无碍。

### 修正 3：回收后写入 fencing
- turns 加 **fence_token**（claim=0；回收 UPDATE 时 +1）。执行器**所有**写路径（终态、部分刷盘、model/tool 审计 append）带条件 `status='running' AND owner_instance=me AND fence_token=claim值`；0 行命中→所有权丢失→中止生成+发 interrupted(reclaimed) 信号，不再写任何行。
- 动机：stale owner（心跳延迟/暂停后复活）在回收后落最终结果→复活已 interrupted 轮次/污染审计。仅终态守卫在 Q2 状态机下已够，但显式 token 为 2E 重投（轮次合法回 running 换 owner）预留正确性，且使所有权语义显式可测。
- 后果：写路径多一列条件+0 行检测分支；存储层 fencing 单测（回收后 stale 写被拒）。

### 默认参数（生效，可 env 覆盖）
心跳 1s/TTL 10s（测试缩短）、drain 60s、busy_timeout 300ms+3 次退避重试、抢槽 poll 150ms(±50% jitter)/超时 30s→409(Retry-After 1–3 随机)、刷盘节流 500ms、窗口 3000 token+20 轮兜底、预选≤3、工具循环上限 8、gunicorn workers=2/graceful_timeout 90s/max_requests 关/不 preload。估算器=字符启发式（CJK≈1 token/字、其余≈4 字符/token）版本固定；实际计量以 API usage 为准。种子主题=初中数学·一元二次方程，题库+材料片段含答案键。

### 模型/端点与命名更新（2026-11-22，用户指令，覆盖 D-model 对应子项）
- 模型 **qwen3.8-flash**、端点 **https://maas.qianwenaiapi.com/compatible-mode/v1**（OpenAI 兼容协议与适配器设计不变）；密钥 env **API_KEY**（用户指定唯一名，弃 DASHSCOPE_API_KEY/QWEN_API_KEY）。
- 代码命名不带 zero：包名 `agent`、env 前缀 `AGENT_`、默认 DB `data/agent.db`；仓库名 Zero 保留。

### 评估基线前调优（2026-11-22）
- explain-first 指令显式化：答错后**必须调用 provide_explanation**、只有用户实际作答后才 judge_answer（禁自问自答）。起因：harness 验证发现模型以纯文本讲解不调行为工具、首轮自问自答→检查失败（D8.4 已接受风险的实例）。
- 版本处理：官方两跑尚未执行，无已发布基线依赖旧指令，故保持 v1 定稿；两官方 run 使用同一最终版本（E2/E6 一致性不受影响）。此后若再改策略行为则升版本。

### 高峰止血（2026-11-29，用户批准，分钟级改动）
- **C 锁错优雅化**：`try_claim` 捕 `OperationalError`→返回 busy（槽等待而非 500）；写方法（write_plan/flush/append_*/finalize/reclaim）加 `_locked_retry`（3 次退避 50/100/200ms），耗尽抛 `DbBusyError`→执行器标 `failed(db_busy)` 而非 internal_error；reaper 遇 DbBusy 跳过本周期。
- **B 止血**：`busy_timeout` 10s→**300ms**（配上述重试）；**心跳挪独立线程+独立连接**（事件循环饱和不再饿死心跳→避免误回收健康轮次）。
- **E 缓冲淘汰**：终态后 `call_later(30s, channel.discard)`（30s 宽限让在途 SSE 订阅排空终态事件），限高峰内存增长。
- **H 参数**：drain 10s→**60s**、心跳 TTL 5s→**10s**（容忍高峰 loop 抖动与在途长轮）。
- **D 去同步化**：Retry-After 固定 1→**1–3 随机**；槽轮询间隔加 ±50% jitter，打散等待者/重试风暴。
- 仍缺（未做，属 50×）：全局准入/队列削峰、DB off-loop、分页、饱和指标。

### 模型切换（2026-12-02，用户指令）
- 生成模型默认 **qwen3.8-flash → deepseek-v4.1-flash**；API_KEY 与端点不变；嵌入模型不变（text-embedding-v3）。历史归档 run 各自记录当时模型（qwen），新 run 记 deepseek；跨模型对比需另跑，不与旧归档混比。

### 工程环境
conda 环境 `zero`（Python 3.11）；pip 装包；收尾 pip freeze 导出 requirements.txt 保复现。

---

## D9 RAG（已决策 2026-12-01，定稿见 docs/rag-design.md）

状态：已决策（七问裁决 + P0 加减 + 评估快照修正）；未实现。
- 嵌入=API(记 model+dim)；向量=numpy 暴力(sqlite-vec 留 seam)；P0 预置-only 走同管线(上传/PDF=P1)；rerank=P1；派生必须 purge；material_snippets 迁 documents/chunks 单一权威；降级=关键词兜底+retrieval_degraded 但评估强制 index ready。
- P0 加：retrieval_events 审计、index_version 每查询跨 worker 校验、chunk 版本化(保历史引用)、embed_status+可续跑构建、租户(topic)过滤。减：sqlite-vec/PDF/上传/rerank/BM25。
- 评估：构建一次→快照 DB→两跑同 index_version（不重 embed），保 E2。
- 集成：检索 IO 在 executor、选择纯在策略、引用纯在审计；EmbedderClient/Retriever/Repo seam 留 P1。

---

## 其余决策
（D0–D8 共 10 项全部已决策；无待决策项）
