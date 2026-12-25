# Chasqui · Phase 1（MVP）详细技术设计与实现计划

> 依据文档：[PRD.md](./PRD.md)（v2.2）  
> 修订说明（融合版）：结合 `gooin/dailysync-rev` 实测可用机制将佳明国区接入升级为 **「官方 Personal API Key 优先 + 账密会话回退」**；同时吸收 `plan_astra1.md` 的 6 项核心一致性与风控设计（M0 先行验证、重评配置/清单冻结与失败不跳过、`notification_outbox` 与超时待确认、`task_events + Last-Event-ID`、三级去重与冲突隔离、SQLite 单写事务与隐私红线），并保留 Phase 1 轻量跑步预览与单条重评界面。

---

## Goal Description

在项目根目录从零构建 **Chasqui Phase 1（MVP）**：

1. **单进程零中间件架构**：Python 3.11+（FastAPI + Uvicorn 单 Worker + APScheduler + SQLite WAL + 静态托管 React/Vite 前端），无 MySQL / Redis / Nginx / 外部队列依赖，主推 Linux 原生 `systemd` 单服务托管。
2. **佳明国区双通道接入 + 官方 ZIP 双全量入口**：
   - **主认证通道（推荐，参考 `gooin/dailysync-rev`）**：使用 **佳明官方 Connect Personal API Key**（国区 `personal.connectapi.garmin.cn`），通过 `Authorization: ApiKey <key>` 换取 24 小时 Bearer Token 自动续期拉取活动列表与原始 `.fit`——零密码、零 MFA、零 SSO 登录 429 封号风险，完美匹配本项目纯只读拉取诉求；
   - **备选回退通道**：当未配置 Personal API Key 时，支持网页两步式国区账密 + MFA 授权（会话受限持久化、重启免密续期、失效/429 立即熔断并尊重 `Retry-After`，不绑定已弃用的旧版 `garth` 内部文件格式）；
   - **全量同步双入口**：网页提供 **「自动 API 全量同步」** 与 **「佳明官方全量数据包（ZIP）流式上传同步」** 两种入口，共享三级去重与后续校准评分管线。
3. **原始 FIT 解析与 6 步自动校准引擎**：基于 `fitdecode` 完整解析 `record/lap/session` 与计时事件，按真实时间差聚合、缺失传感器严格存 `null` 不用 0 值污染；执行 6 步可解释校准输出 A/B/C 质量等级与全套客观生理特征（GAP、EF、Pw:Hr、Z1–Z5、VAM、VDOT 锚点、ATL/CTL/TSB）。
4. **多 Provider AI Executor + 强因果串行重算体系**：原生内置 **`antigravity`**（`agy --print`）、**`traecli`**（`traecli exec`）、**`codex`**（`codex exec`）、**`llm_api`** 四大 Provider，全部实机核验非交互只读参数与 JSON Schema 约束；支持网页热切换、配置独立保存、区分“已安装”与“样例通过 Schema”；全量串行重评**冻结整轮配置与活动清单、单条失败即停在断点绝不跳过、完成后原子发布**。
5. **飞书 Outbox 投递 + 长连接指令触发**：引入独立 `notification_outbox` 表解耦“已算分”与“已发卡”（Webhook 超时标 `uncertain` 避免重复刷屏）；支持 Webhook 与自建应用私聊双模推送，自建应用下独立守护线程运行 `lark-oapi` WebSocket 长连接（免公网 IP），支持白名单、`message_id` 去重、互斥锁与 2 分钟冷却下的 `同步` 指令触发。
6. **Phase 1 友好 Web 控制台**：包含首次引导向导、数据同步与任务中心（基于 `task_events + Last-Event-ID` 的无损 SSE 进度流）、系统设置 4 Tab，以及 **轻量跑步记录列表 + 单次详情预览与单条重评抽屉**（完整 ECharts 秒级联动曲线、GPS 地图与周月报留待 Phase 2）。

---

## User Review Required

> [!IMPORTANT]
> **佳明国区接入机制升级（基于 `gooin/dailysync-rev` 实测可用方案）**：
> 老库 `garth` 已于 2026 年 3 月弃用，且佳明官方已面向个人用户开放 **Garmin Connect Personal API Key**（用户在 `connect.garmin.cn` 网页端「账号设置 → 个人 API Key」生成，有效期 30–365 天，只读拉取活动列表与原始 `.fit`）。本计划将其升级为 **第一优先级认证方式**（`POST https://personal.connectapi.garmin.cn/personalapitoken-service/personal-api/personal-api-key/token`，Header `Authorization: ApiKey <key>` 换取 24h Bearer Token），仅在未配置 Key 时回退使用账密 + MFA 网页授权。*(注：若认可此升级，建议后续同步更新 `docs/PRD.md` §3.1.1 中关于“佳明无个人 API Key”的旧表述。)*

> [!IMPORTANT]
> **三大本地 CLI Provider 的实机核验协议**：均已按本机实装的 `agy`、`traecli` 与 `codex` 二进制 `--help` 对齐，三者原生支持只读沙箱、JSON Schema 强约束与 `stdin` 传参：
> - **`antigravity`（`agy`）**：`agy --print --output-format json --json-schema <schema_file> --sandbox --disable-slash-commands --print-timeout <sec>s`
> - **`traecli`（`traecli`）**：`traecli exec --sandbox read-only --skip-git-repo-check --ephemeral -C <readonly_dir> --output-schema <schema_file> -o <out_file> -`（可选 `-m <model>` / `-p <profile>`）
> - **`codex`（`codex`）**：`codex exec --sandbox read-only --skip-git-repo-check --ephemeral -C <readonly_dir> --output-schema <schema_file> -o <out_file> -`
> *(统一以参数数组启动子进程，严禁 shell 拼接；网页端开放路径、模型、附加参数与超时/冷却微调。)*

> [!WARNING]
> **关键架构不变量（必须严格遵守）**：
> 1. **SQLite 单写者铁律**：网络请求、ZIP 解压大 I/O 与 AI CLI/API 调用严禁占用 SQLite 写事务；所有持久化写入集中在毫秒级短事务中完成。
> 2. **全量重评因果锁**：重评一旦启动即冻结活动清单、指标版本、档案、Prompt、Provider 与模型；途中网页切 Provider 仅影响新任务，不污染进行中的重评；某条失败即在断点暂停，**绝不跨过失败项继续更新后续总分**。
> 3. **隐私边界延伸**：除密码、API Key、Token 密钥文件权限 `0600` 与页面脱敏外，**运行日志、SSE 事件流与诊断导出包同样严禁包含原始 GPS 坐标与秒级健康数据**。
> 4. **离线 Mock ≠ 真机验收**：引入 **M0 外部接入实机验证** 里程碑，上线前必须在目标 Linux 上真实验证佳明国区、四 Provider 与飞书通道。

---

## Open Questions

> [!IMPORTANT]
> 进入编码前仅剩 1 个轻量确认点：
> - **是否同步修订 `docs/PRD.md` §3.1.1**：本次计划已按 `gooin/dailysync-rev` 方案将佳明接入升级为「官方 Personal API Key 优先 + 账密回退」，与 PRD v2.2 中“佳明暂无个人 API Key”的旧描述存在差异。批准执行本计划时，是否一并把 `docs/PRD.md` §3.1.1 同步更新以保持文档一致？（默认：是。）

---

## Proposed Changes

### 总体模块依赖与处理链

```mermaid
flowchart LR
    Web["web/ (React + Vite 静态产物)"] --> Server["server/ (FastAPI 单Worker + SSE + APScheduler)"]
    FeishuWS["feishu/ws_listener.py (独立守护线程 WS)"] --> Tasks["server/task_manager.py (任务互斥 + task_events)"]
    Server --> Tasks
    Tasks --> Garmin["garmin/ (Personal API Key优先 / 账密回退 / ZIP流式解析)"]
    Tasks --> Scoring["scoring/ (单次评估 + 冻结配置串行重放)"]
    Garmin --> FIT["fit/ (解析 + 6步校准 + 客观特征)"]
    FIT --> DB["db/ (SQLite WAL 短事务仓储)"]
    Scoring --> AI["ai/ (4大 Provider 适配器 + Schema 校验)"]
    Scoring --> DB
    DB --> Outbox["notification_outbox (幂等状态机)"]
    Outbox --> FeishuSend["feishu/sender.py (Webhook / App Bot)"]
```

**端到端失败隔离链**：`触发源（网页/定时/飞书）→ 统一任务入口 → 下载或流式解压 → 原始只读归档 → FIT 校准与特征 → 串行 AI 评分 → 原子提交分数与写入 Outbox → 异步飞书投递`。任何 AI 失败或飞书故障**绝不回滚已归档的原始 FIT 与校准特征**。

---

### Component 1: Project Scaffolding, Packaging & Runtime Configuration

#### [NEW] [pyproject.toml](../pyproject.toml)
- Python `>=3.11`（本机验证环境 Python 3.13.2），定义 `chasqui serve` 启动入口：
  - 核心依赖：`fastapi`, `uvicorn[standard]`, `python-multipart`, `apscheduler>=3.10,<4`, `pydantic>=2.7`, `httpx`, `fitdecode`, `lark-oapi`, `garminconnect`（作为账密回退通道，Personal API 主通道直接由轻量 `httpx` 实现或选用 `garmin-connect-personal-api-python`）
  - 开发测试：`pytest`, `pytest-asyncio`, `respx`, `ruff`

#### [NEW] [.gitignore](../.gitignore)、[.env.example](../.env.example)、[deploy/chasqui.service](../deploy/chasqui.service)
- `.gitignore` 严格忽略 `data/`、`.env`、`*.db*`、`*.fit`、`web/node_modules/`、`web/dist/`。
- `deploy/chasqui.service` 为 Linux 原生单服务模板（`--workers 1` 强制单进程、显式配置 `PATH` 覆盖 `~/.local/bin` 等本地 CLI 安装目录）。

#### [NEW] [src/chasqui/config.py](../src/chasqui/config.py) & [src/chasqui/cli.py](../src/chasqui/cli.py)
- 自动初始化 `data/{raw_fit,raw_json,parsed_series,credentials,uploads_tmp,ai_workdir,logs}`，强制设置 `data/credentials` 为 `0700`、其下密钥文件为 `0600`、`data/ai_workdir` 为空只读隔离目录。

---

### Component 2: Local Persistence & SQLite Schema (WAL + Outbox + Persisted SSE)

#### [NEW] `src/chasqui/db/connection.py`
- 建连统一配置 `PRAGMA journal_mode = WAL; PRAGMA synchronous = NORMAL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;`。
- 全局 `asyncio.Lock` 保护单写者短事务提交，**严格禁止在事务持有期间执行任何 HTTP/CLI/大文件 I/O**。

#### [NEW] [src/chasqui/db/schema.sql](../src/chasqui/db/schema.sql) & `src/chasqui/db/migrations.py`
核心 10 张表（支持版本隔离、断点续跑、冲突隔离、无损 SSE 与 Outbox 幂等投递）：

1. **`activities`（稳定活动身份与归档表）**：
   - `activity_id` PK、`garmin_activity_id`（UNIQUE，可空）、`raw_fit_sha256`（UNIQUE，可空）、`fingerprint`（普通索引：`start_utc_bucket|duration_bucket|raw_dist_bucket`，**不做硬 UNIQUE 合并**，冲突时标 `conflict_flag=1` 隔离提示）
   - `source_type`（`garmin_personal_api | garmin_password_api | garmin_zip`）、`sport_category`（默认 `running`）、`run_subtype`、`title`、`start_time_utc`、`start_time_local`、`raw_distance_m`、`calibrated_distance_m`、`moving_duration_s`、`elapsed_duration_s`、`elevation_gain_m`、`elevation_loss_m`、`data_quality_grade`（`A|B|C`）、`calibration_version`、`calibration_log_json`、`raw_fit_path`、`parsed_series_path`、`summary_hash`、`status`（`ready | pending_ai | ignored_short | conflict | error`）、`created_at`、`updated_at`
2. **`activity_metrics`（按校准版本留存的客观特征表）**：
   - `(activity_id, calibration_version)` UNIQUE；包含 `avg_pace_s_per_km`、`avg_gap_s_per_km`、`avg_hr`（缺失存 `NULL`）、`max_hr`、`hr_reserve_pct`、`hr_zones_json`、`efficiency_factor`、`aerobic_decoupling_pct`、`avg_cadence`、`cadence_cv`、`avg_stride_length_m`、`gct_ms`、`vertical_oscillation_cm`、`climbing_vam_m_per_h`、`estimated_vdot`、`atl_snapshot`、`ctl_snapshot`、`tsb_snapshot`、`missing_fields_json`（记录为 `NULL` 字段的原因）、`reference_anchor_json`、`segments_json`、`splits_json`、`is_current`
3. **`scoring_runs`（评分批次与冻结快照表）**：
   - `scoring_run_id` PK、`run_mode`（`incremental | single | range_replay | full_replay`）、`granularity`（`per_item | window_batch`）、`recalibrate_fit`（0/1）、`status`（`running | paused | completed | failed | published`）
   - **冻结字段**：`frozen_activity_ids_json`（按 `start_time_local, start_time_utc, activity_id` 稳定排好的不可变列表）、`frozen_config_json`（启动时刻锁定的 `ai_provider`、`ai_model`、个人档案、`prompt_hash`、校准版本）
   - `started_at`、`completed_at`、`published_at`
4. **`activity_evaluations`**：
   - `(scoring_run_id, activity_id)` UNIQUE；含 `scoring_version`、`prompt_hash`、`ai_provider`（`antigravity | traecli | codex | llm_api`）、`ai_model`、`run_type_inferred`、`run_type_label_zh`、`single_ability_score`、`single_ability_road_equiv`、`single_quality_score`、`quality_breakdown_json`、`ai_review_json`、`raw_ai_output_path`、`is_current`、`created_at`
5. **`ability_snapshots`**：
   - `(scoring_run_id, activity_id)` UNIQUE；含 `snapshot_time`、`road_ability_score`、`road_delta`、`road_five_dims_json`、`race_estimates_json`、`trail_ability_score`、`trail_delta`、`trail_confidence`、`trail_breakdown_json`、`update_reasoning`、`is_current`、`created_at`
6. **`background_tasks`**：
   - `task_id` PK、`task_type`、`scoring_run_id`、`status`（`queued | running | paused | completed | failed | interrupted`）、`total_items`、`processed_items`、`skipped_items`、`failed_items`、`checkpoint_activity_id`、`current_stage`、`current_message`、`params_json`、`started_at`、`finished_at`
7. **`task_events`（持久化 SSE 事件表）**：
   - `event_id` INTEGER PRIMARY KEY AUTOINCREMENT、`task_id`（索引）、`event_type`（`stage | progress | log | error | done`）、`payload_json`（严格脱敏，不含密钥/原始 GPS/秒级健康数据）、`created_at`；支持 SSE `Last-Event-ID` 断线无损续接。
8. **`notification_outbox`（飞书通知发件箱表）**：
   - `id` PK、`biz_key` UNIQUE（如 `single_run:{activity_id}:{eval_id}`、`backfill:{task_id}`、`recalc:{scoring_run_id}`、`ops_alert:{code}:{date_bucket}`）、`card_type`（`single_run | backfill_summary | recalc_summary | ops_alert`）、`activity_id`（可空）、`channel_mode`（`webhook | app_bot`）、`payload_json`、`status`（`pending | sent | failed | uncertain`）、`attempt_count`、`last_error`、`created_at`、`sent_at`
9. **`app_settings`**：
   - `key` PK、`value_json`、`is_secret`（0/1，非敏感配置存表，密钥优先落 `data/credentials/secrets.json` `chmod 0600` 并在此存引用）、`config_version`、`updated_at`；读取接口仅返回脱敏掩码，前端回传原掩码时不覆盖原密钥。
10. **`feishu_event_dedup`**：`message_id` PK、`event_id` UNIQUE、`received_at`。

#### [NEW] [src/chasqui/db/repositories.py](../src/chasqui/db/repositories.py)
- 封装上述各表强类型 CRUD、`publish_scoring_run(scoring_run_id)` 原子事务切换（先清旧 `is_current=0` 再置新批次 `is_current=1`），以及 `OutboxRepository` 状态流转方法。

---

### Component 3: FIT Parsing, 6-Step Auto-Calibration & Objective Feature Engine

#### [NEW] [src/chasqui/fit/parser.py](../src/chasqui/fit/parser.py)
- 使用 `fitdecode.FitReader` 解析 `file_id`、`event`（计时暂停/恢复事件，确保按真实移动时间差 `dt` 加权聚合，不把缺失采样伪造为实测值）、`session`、`lap`、`record`：
  - 仅保留 `file_id.type == "activity"` 且 `session.sport == "running"`；
  - 优先读取 `enhanced_speed` / `enhanced_altitude`；单脚步频标准化为双脚 `spm = (cadence + frac) * 2`；半圆经纬度换算 `deg = semicircles * (180.0 / 2**31)`；
  - 输出降采样时序缓存至 `data/parsed_series/{activity_id}.json`（本地私有文件，绝不打入日志或 SSE）。

#### [NEW] [src/chasqui/fit/calibration.py](../src/chasqui/fit/calibration.py)
- 固定规则版本 `CALIBRATION_VERSION = "1.0"`，按 PRD §3.5 串行执行 6 步校准，每步写入 `{step, version, applied, affected_ratio, detail, before, after}` 并输出 `data_quality_grade`（`A/B/C`）：
  1. **距离与配速对齐**：当存在官方 Summary 校准距离且偏差 `> 1%` 时，按 `scale = summary_dist / fit_dist` 缩放速度、累计距离与分段配速，原始 `.fit` 哈希保持不变。
  2. **心率去噪与锁步频检测**：掩蔽 `<= 35` / `> min(225, max_hr + 15)` 异常点、前 180s 光电初期尖峰，以及 60s 滑动窗内 `|hr - spm| <= 4` 且皮尔逊相关 `r >= 0.85` 的锁步频区段；掩蔽段不参与均心率、EF 与解耦计算。
  3. **GPS 漂移与配速平滑**：基于相邻 Haversine 速度过滤 `> 8.5 m/s` 瞬时跳点，5 秒滑动中值平滑。
  4. **气压海拔平滑与滞回重算**：7 点移动平均 + `2.5m` 垂直滞回阈值重算净爬升/下降与 50m 分段坡度。
  5. **子类型特征校验**：如 `road_run` 且 `elevation_gain_m / distance_km > 25`（距离 >= 3km）标注 `suspected_trail_run`；无 GPS 且稳定步频标注 `indoor_treadmill`——**仅作客观证据，不擅自篡改原始子类型**。
  6. **训练分段自动切分**：优先采用手表手动 `laps`，辅以配速/心率阶跃识别热身、主体、间歇与冷身。

#### [NEW] [src/chasqui/fit/features.py](../src/chasqui/fit/features.py)
- 全部指标按**有效运动时间差加权计算**；缺失心率或高阶传感器字段严格置 `None`（存 `NULL`）并在 `missing_fields_json` 说明原因，**严禁用 `0` 参与均值或评分**：
  - **GAP（Minetti 多项式）**：`v_gap = v * cost(grade) / cost(0)`（`grade` 限幅 `[-0.35, +0.35]`）；
  - **效率因子与有氧解耦**：主体段 `EF = mean(v_gap_m_per_min) / mean(valid_hr)`，前后半程按有效时长对分算 `Pw:Hr (%)`；
  - **心率区间 Z1–Z5**：优先个人配置区间，默认 `%HRR`；
  - **越野指标**：`grade >= 0.04` 连续爬坡段计算 `VAM (m/h)`、爬升密度与后半程衰减率；
  - **等效跑力、TRIMP 负荷（7d ATL / 42d CTL / TSB）与客观参考锚点分（Reference Anchor）**。

---

### Component 4: Garmin CN Dual-Auth Adapter & Official Export ZIP Importer

#### [NEW] [src/chasqui/garmin/personal_api.py](../src/chasqui/garmin/personal_api.py)（主认证与拉取通道，参考 `gooin/dailysync-rev`）
- **Token 换取与自动续期**：
  - 用户在网页粘贴国区 `Personal API Key`（保存至 `data/credentials/secrets.json`，权限 `0600`）；
  - 请求 `POST https://personal.connectapi.garmin.cn/personalapitoken-service/personal-api/personal-api-key/token`（Header `Authorization: ApiKey <key>`）换取 24h Bearer Access Token 缓存于内存与受限文件，提前 30 分钟自动续期；
  - 封装官方只读端点：分页查询活动列表（按开始/结束日期或 offset/limit）、获取活动摘要、下载原始活动 `.fit`（`.zip` 解包）；
  - 若收到 `401/403`（Key 被撤销或到期）立即标记 `auth_state = "api_key_invalid"` 并推运维告警卡片；若收到 `429` 优先解析并尊重 `Retry-After` 响应头，否则默认冷却 6h（连续递增至 24h）。

#### [NEW] [src/chasqui/garmin/password_auth.py](../src/chasqui/garmin/password_auth.py)（备选回退通道）
- 当用户未配置 Personal API Key 时启用，参考 `dailysync-rev` 降级思路并**按行为契约封装**（不写死旧版 `garth` 内部文件格式）：
  - `start_login(email, password)` + `submit_mfa(session_id, code)`：网页两步式登录，密码与验证码仅在当次授权内存中使用、绝不落盘；会话凭据持久化在 `data/credentials/garmin_session/`（`chmod 0700/0600`）；
  - 重启后仅从磁盘加载会话续期，绝不在后台定时任务中自动用密码重登；遇 `401/403/429` 立即熔断并尊重 `Retry-After`。

#### [NEW] [src/chasqui/garmin/dedup.py](../src/chasqui/garmin/dedup.py)（三级去重与冲突隔离）
- API 与 ZIP 两入口统一调用 `resolve_activity_identity(garmin_id, fit_sha256, start_utc, duration_s, raw_dist_m)`：
  1. **优先级 1**：匹配 `garmin_activity_id`（完全确认同一活动）；
  2. **优先级 2**：匹配 `raw_fit_sha256`（确认完全同一份原始 `.fit` 文件，可反补缺失的 `garmin_activity_id`）；
  3. **优先级 3**：比对 `(start_utc ±10s, duration ±5s, raw_dist ±2%)` 指纹——若命中但两方都有不同的非空 `garmin_activity_id` 或不同的 `raw_fit_sha256`（典型如异常碰撞或同日重录），**不静默合并**，以 `status='conflict'` 隔离入库并在网页同步中心提示人工确认。

#### [NEW] `src/chasqui/garmin/api_sync.py`
- 统一通过 `GarminClientFacade` 自动路由（已配 Personal API Key → 主通道；否则若已账密授权 → 回退通道）。
- **增量同步**：拉取近 7 天（可配）跑步列表 → 仅新活动或 `summary_hash` 变化活动进入下载/校准/评分流程；`< 500m` **或** `< 180s` 标 `ignored_short` 归档不计分不发卡。
- **全量 API 同步**：强制单线程串行下载 `.fit`，每条间隔 `2–4s` 随机休眠，每条写入 `task_events` 与断点 `checkpoint_activity_id`，全部完成后触发历史基线打分并向 `notification_outbox` 写入 1 条初始化汇总卡。

#### [NEW] [src/chasqui/garmin/zip_importer.py](../src/chasqui/garmin/zip_importer.py)
- 流式分块（1MB）落盘 `data/uploads_tmp/{task_id}.zip`（内存不随整包线性增长，实测支撑 >= 1GiB 包）；
- 限制解压总大小、嵌套深度（<= 3 层）与目标路径边界（严防 Zip Slip / ZIP Bomb）；
- 解析 `DI_CONNECT/DI-Connect-Fitness/*summarizedActivities*.json`（自适应归一化厘米/米距离与毫秒/秒时长），递归扫描二级 `UploadedFiles_*.zip` 提取全部 `activity + running` 类 `.fit`，经 `dedup.py` 去重归档至 `data/raw_fit/YYYY/MM/` 后立即清理临时文件，随后统一触发基线评分与单条初始化汇总卡。

---

### Component 5: Multi-Provider AI Executor & Causal Sequential Scoring Engine

#### [NEW] [src/chasqui/ai/schemas.py](../src/chasqui/ai/schemas.py) & `src/chasqui/ai/prompts.py`
- 严格 Pydantic v2 输出契约（`SingleEvaluationOutput`、`WindowBatchEvaluationOutput`、`BaselineReportOutput`），导出标准 JSON Schema 文件供 `agy --json-schema`、`traecli exec --output-schema`、`codex exec --output-schema` 原生强约束使用。
- 提示词严格只注入：本条校准特征（含 `null` 字段原因）、程序参考锚点分、当时可用的历史基线快照、最近 5 次同类样本、当日此前跑步（背靠背支持）、以及用户允许发送的个人档案与备赛倒计时（绝不发送原始秒级 GPS 轨迹）。

#### [NEW] `src/chasqui/ai/providers/`
四个原生适配器统一实现 `probe() -> ProbeStatus`、`test() -> TestResult`、`score(prompt, schema_path, timeout_s) -> RawAIResult`（均以参数数组启动子进程，零 shell 拼接，隔离只读 `cwd = data/ai_workdir`）：
- `antigravity.py`：`[bin, "--print", "--output-format", "json", "--json-schema", schema, "--sandbox", "--disable-slash-commands", "--print-timeout", f"{t}s", ...]`，Prompt 走 `stdin`。
- `traecli.py`：`[bin, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-C", workdir, "--output-schema", schema, "-o", out_file, ... , "-"]`，Prompt 走 `stdin`，可选 `-m <model>` / `-p <profile>`。
- `codex.py`：`[bin, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-C", workdir, "--output-schema", schema, "-o", out_file, ... , "-"]`，Prompt 走 `stdin`。
- `llm_api.py`：`httpx.AsyncClient` 调用 OpenAI Chat Completions 兼容协议（支持 OpenAI / Gemini / DeepSeek / Claude Proxy / Ollama），支持 `response_format: {"type": "json_object"}`。
- `factory.py`：各 Provider 配置独立持久化；网页明确区分两个状态灯：**「已安装 / 可执行」**（`probe`）与 **「真实样例通过 Schema 校验」**（`test`）。

#### [NEW] [src/chasqui/scoring/engine.py](../src/chasqui/scoring/engine.py)
- **防漂移护栏**：检查分数 `[0, 100]` 范围并保留 1 位小数；常规单次变动参考 `[-1.5, +1.5]`、关键比赛/长距离越野 `[-2.0, +3.0]`；轻松/恢复跑高质量执行（`quality_score >= 75`）强制 `road_delta >= 0`；越野近 90 天不足 2 次强制标注低置信度 `low`。
- **单次打分 & 单条重评**：
  - 失败自动携带 Pydantic 报错重试最多 2 次；仍失败保留客观数据并标记 `pending_ai`；
  - 单条重评（在轻量详情抽屉触发）**默认 `cascade=False`**（仅重评当前条，若是最新条直接更新当前总分）；勾选 `cascade=True` 时启动区间串行重放。
- **全量 / 区间串行重评（强因果不变量）**：
  1. 启动时在 `scoring_runs` **冻结活动清单**（按 `(start_time_local, start_time_utc, activity_id)` 稳定升序）与**冻结配置快照**（Provider、模型、档案、Prompt、校准版本）；
  2. 续跑时强制读取冻结快照，中途网页切换 Provider 只作用于新任务；
  3. 逐条精细模式（默认，调用间隔 3s）或窗口批量模式（5–10 条/批，先整窗校验数量、ID、顺序与逐条分差再落盘）；
  4. **单条/单窗重试仍失败时立即在该断点暂停（`status='paused'`）——绝不跨过失败项继续更新后续总分**；
  5. 运行期间旧版曲线全程可读，新同步进来的活动排队不插队；整轮全部完成后，单事务执行 `publish_scoring_run(scoring_run_id)` 原子发布新版，并向 `notification_outbox` 写入 1 条新旧总分对比汇总卡（绝不逐条发卡）。

---

### Component 6: Feishu Dual-Mode Outbox Push & Long-Connection Command Listener

#### [NEW] `src/chasqui/feishu/cards.py` & [src/chasqui/feishu/sender.py](../src/chasqui/feishu/sender.py)
- 统一 Interactive Card 2.0 模板（单次战报、初始化汇总、全量重评对比汇总、24h 去重运维告警、测试卡）。
- **Outbox 投递状态机**：
  - 从 `notification_outbox` 消费 `pending` 记录：发送成功置 `sent`；明确 HTTP 4xx/5xx/连接拒绝置 `failed`（可重试）；**Webhook 遇到读超时无法确认飞书是否已送达时置 `uncertain`（待确认），绝不盲目自动重发造成刷屏**，由用户在网页确认后决定是否手动补发。
  - Webhook 支持 HMAC-SHA256 加签；自建应用使用 `lark-oapi` `im.v1.message.create` 发私聊卡片并支持 `reply_text` 秒回确认。

#### [NEW] [src/chasqui/feishu/ws_listener.py](../src/chasqui/feishu/ws_listener.py)
- 仅在自建应用模式且开启开关时启用，运行于**独立守护线程 + 独立 `asyncio.new_event_loop()`**（避免阻塞 Uvicorn 主循环），配置变更时安全重建监听线程。
- 订阅 `im.message.receive_v1`：按 `message_id` 查 `feishu_event_dedup` 去重 + 校验 `open_id` 白名单；清洗 `@` 占位后匹配 Phase 1 指令：
  - `同步` / `sync` / `拉取最新`：共享后台同步互斥锁、2 分钟最小冷却与佳明熔断状态；空闲时秒回确认并通过 `asyncio.run_coroutine_threadsafe` 投递增量任务，无新记录明确回复，有新记录走 Outbox 发战报卡；
  - `帮助` / `help`：回复可用指令（预留 Phase 2 `状态`/`周报` 钩子）。

---

### Component 7: Unified Single-Process Server, Scheduler & Persisted SSE Task Engine

#### [NEW] [src/chasqui/server/task_manager.py](../src/chasqui/server/task_manager.py)
- 单写任务互斥锁（同一时刻只允许一个同步/重评写任务执行，其余排队或提示进行中）；
- 每步状态变更先短事务写入 `background_tasks` + `task_events`（拿到自增 `event_id`），再广播给在线 SSE 订阅者；客户端重连携带 `Last-Event-ID` 时先从 `task_events` 回放遗漏事件再无缝衔接实时流；
- 启动自检将遗留 `running` 任务置 `interrupted` 供网页一键续跑；支持 `pause` / `resume`。

#### [NEW] [src/chasqui/server/scheduler.py](../src/chasqui/server/scheduler.py) & [src/chasqui/server/app.py](../src/chasqui/server/app.py)
- `APScheduler` `AsyncIOScheduler` 管理增量定时（默认每 30 分钟，尊重夜间静默窗口）与 `pending_ai` 补偿，支持网页修改频率后实时重载。
- FastAPI `lifespan` 顺序初始化：目录权限 → SQLite 迁移 → 恢复中断任务 → 启动调度器 → 按需启动飞书长连接线程 → 挂载 `web/dist` 静态托管。
- **Phase 1 统一 REST & SSE API（前缀 `/api/v1`）**：
  - 系统与引导：`GET /api/v1/health`、`GET /api/v1/bootstrap`
  - 佳明认证：`GET /api/v1/garmin/auth/status`、`PUT /api/v1/garmin/auth/personal-api-key`、`POST /api/v1/garmin/auth/test`、`POST /api/v1/garmin/auth/login`、`POST /api/v1/garmin/auth/mfa`、`POST /api/v1/garmin/auth/logout`
  - 同步与导入：`POST /api/v1/sync/incremental`（202）、`POST /api/v1/sync/full`（202）、`POST /api/v1/imports/zip`（流式落盘返回 `202 + task_id`）
  - 重评与补偿：`POST /api/v1/replays/full`（202）、`POST /api/v1/replays/range`（202）、`POST /api/v1/activities/{id}/recalc`（默认 `cascade=false`）、`POST /api/v1/replays/retry-pending`
  - 任务与 SSE：`GET /api/v1/tasks`、`GET /api/v1/tasks/{id}`、`POST /api/v1/tasks/{id}/pause`、`POST /api/v1/tasks/{id}/resume`、`GET /api/v1/tasks/{id}/events`（支持 `Last-Event-ID`）
  - 设置与档案：`GET /api/v1/settings`（脱敏）、`PUT /api/v1/settings/{profile|sync|ai|feishu}`
  - AI Provider：`GET /api/v1/ai/providers/probe`、`POST /api/v1/ai/providers/test`
  - 飞书与 Outbox：`POST /api/v1/feishu/test-card`、`GET /api/v1/feishu/ws/status`、`GET /api/v1/notifications/outbox`、`POST /api/v1/notifications/{id}/resend`
  - Phase 1 轻量活动预览：`GET /api/v1/activities`、`GET /api/v1/activities/{id}`、`PATCH /api/v1/activities/{id}/subtype`

---

### Component 8: Phase 1 Web Console Frontend (`web/`)

React 18 + TypeScript + Vite + Tailwind CSS + TanStack Query，构建后由 FastAPI 单进程直接托管：

- `web/src/App.tsx`：顶栏导航（**数据同步中心** / **跑步记录预览** / **系统设置**）+ 全局状态条（路跑/越野双总分与置信度、当前 AI Provider、佳明与飞书长连接灯、快捷「立即增量同步」）+ 首次 3 步 `OnboardingWizard`。
- `web/src/pages/SyncCenterPage.tsx`：
  1. **佳明国区接入卡**：默认优先展示 **「Personal API Key 配置（推荐）」**（附 `connect.garmin.cn` 生成指引 + 一键连通验证），折叠提供 **「账密 + MFA 备选登录」**，统一显示授权与熔断冷却状态；
  2. **双全量同步并列卡片**：「自动 API 全量同步」 vs 「上传佳明官方全量 ZIP 包（拖拽流式上传 + 官网导出指引）」；
  3. **日常增量与全量串行重新打分**：定时频率/静默时段实时配置；「全量串行重新打分」（选择仅 AI / 含校准、逐条 / 窗口批量、展示冻结配置提示）、「补偿重试 `pending_ai`」；
  4. **持久化实时进度面板**：基于 `Last-Event-ID` 的 SSE 日志与进度条、暂停/续跑按钮、以及初始化基线报告摘要与 Outbox 待确认通知提示。
- `web/src/pages/SettingsPage.tsx`（4 Tab）：个人档案与备赛目标 / 四大 AI Provider 热切换（独立配置留存 + 双状态灯：已安装 vs 样例通过 Schema + 教练 Prompt）/ 飞书 Webhook 与自建应用长连接配置及测试卡 / 系统健康与存储统计。
- `web/src/pages/ActivitiesPreviewPage.tsx` & `web/src/components/ActivityDetailDrawer.tsx`：Phase 1 轻量验收视图（双总分摘要、活动列表、子类型与冲突标记筛选、单次详情抽屉展示双分拆解、校准日志、AI 评语、历史重算版本对比、默认不级联的单条重评弹窗与手动补发飞书）。*(完整 ECharts 联动曲线、GPS 地图、周月报归档留待 Phase 2。)*

---

## Implementation Sequence & Milestones

引入 **M0 外部接入实机验证** 作为前置闸门，再按依赖分步构建：

| 里程碑 | 核心交付 | 退出验收条件 |
| --- | --- | --- |
| **M0：外部接入先行 Spike** | 在实机/目标 Linux 验证 4 个外部边界：佳明国区 Personal API Key（与备选登录）、官方 ZIP 真实结构、`agy`/`traecli`/`codex`/`llm_api` 真实 JSON Schema 返回、飞书双通道发卡与长连接收消息 | 留存真实接口契约与样本确认记录；缺少权限项明确标为待开通，**绝不以 Mock 掩盖真实接入风险** |
| **M1：脚手架、SQLite 与持久化任务骨架** | `pyproject.toml`、`config.py`、10 张表迁移、`task_manager.py`（互斥锁 + `task_events` + `Last-Event-ID` SSE + 重启恢复）、`scheduler.py` | 单命令 `chasqui serve` 启动服务；示例长任务支持网页 SSE 实时观察、刷新续接、暂停与重启续跑 |
| **M2：佳明双通道接入与官方 ZIP 导入** | `personal_api.py`、`password_auth.py`、`dedup.py`（三级去重+冲突隔离）、`api_sync.py`、`zip_importer.py` | API 与 ZIP 交叉导入零重复且同日晨晚跑不误合并；验证 `ignored_short`、`summary_hash` 变更感知、静默窗口与 `429 + Retry-After` 熔断 |
| **M3：FIT 解析、6 步校准与生理特征** | `parser.py`、`calibration.py`、`features.py` | 路跑/操场/越野/跑步机样本输出可解释校准日志与客观指标；缺失心率存 `NULL`；10.00km FIT 配 10.20km Summary 精确对齐至 10.20km 且原文件哈希不变 |
| **M4：四大 AI Provider 与强因果串行重评** | `schemas.py`、`prompts.py`、4 个 Provider 适配器、`scoring/engine.py` | 4 适配器统一契约通过；10 条串行重评验证冻结配置、断点续跑不重算已完成项、单条失败暂停不跳链、完成后原子发布新版 |
| **M5：飞书 Outbox 推送与长连接指令** | `cards.py`、`sender.py`、`ws_listener.py` | Webhook/App Bot 卡片投递、读超时标 `uncertain` 不重复发卡；长连接白名单、`message_id` 去重、互斥锁与 2 分钟冷却下 `同步` 指令闭环 |
| **M6：Phase 1 前端控制台与实机验收** | `web/` 3 大页面 + `OnboardingWizard` + 构建单进程托管 + `deploy/chasqui.service` | 全程网页操作完成配置、冷启动、飞书发 `同步` 收战报、轻量预览与单条/全量重评；完成大包内存与隐私红线核查 |

---

## Verification Plan

### Automated Tests

```bash
# 1. 后端静态检查与全量离线自动化测试
ruff check src tests && pytest -v

# 2. 前端类型检查与生产构建验证
cd web && npx tsc --noEmit && npm run build
```

核心自动化测试矩阵（`tests/`）：
1. **FIT 校准与特征测试（`tests/test_fit_calibration.py`）**：覆盖跑步机 10.00→10.20km 对齐且原哈希不变、开跑心率尖峰与 90s 光电锁步频剔除、缺失心率置 `NULL` 不用 0 值、GPS 跳点过滤、气压滞回平滑、高爬升路跑提示疑似越野、EF/Pw:Hr/GAP/VAM/ATL-CTL-TSB 精确断言。
2. **双入口与三级去重测试（`tests/test_garmin_sync_and_zip.py`）**：覆盖 Personal API Key 换 24h Token 续期、`429 + Retry-After` 熔断、二级嵌套 `UploadedFiles_*.zip` 与 cm/ms 单位归一化、先 ZIP 后 API 与反向导入零重复、同日晨晚跑不误合并、异常指纹碰撞进 `conflict` 隔离不静默覆盖。
3. **四大 AI Provider 与 Schema 校验测试（`tests/test_ai_providers.py`）**：通过 Mock 二进制与 `respx` 测试 `antigravity`/`traecli`/`codex`/`llm_api` 精确参数数组、只读隔离 `cwd`、`stdin` 传参、非法 JSON 携错重试 2 次、超时降级 `pending_ai` 且不回滚 FIT。
4. **强因果串行重评测试（`tests/test_scoring_replay.py`）**：验证冻结清单与冻结配置（运行中切换全局 Provider 不影响本轮与续跑）、强制在第 3 条前中断后恢复不重算前 2 条、某条失败即暂停不跨链更新后续总分、失败批次绝不发布半截曲线、单条重评默认 `cascade=False`。
5. **飞书 Outbox、长连接、SSE 与隐私测试（`tests/test_feishu_sse_privacy.py`）**：验证 Webhook 加签与超时标 `uncertain` 不自动重发、网页/定时/飞书三方并发触发仅跑 1 次同步、`open_id` 白名单与 `message_id` 去重、SSE `Last-Event-ID` 补发无损、日志/SSE/响应中严禁泄露密钥、密码、原始 GPS 与秒级健康数据。

### Manual Verification（真实外部集成验收，不以离线 Mock 替代）

1. **M0 & 真机外部通道验收**：在目标 Linux 分别实测佳明国区 Personal API Key 换 Token 与拉取 `.fit`、上传 >= 1GiB 真实官方导出 ZIP（记录上传/解析/AI 耗时与峰值内存，验证刷新不断任务且内存平稳）、依次用网页「一键测试」验证已安装的 `agy`/`traecli`/`codex` 与 `llm_api` 通过 Schema、验证飞书 Webhook 与自建应用发卡及手机发 `同步` 触发闭环。
2. **隐私与运维核查**：确认默认仅监听 `127.0.0.1:8080`、`data/credentials` 权限 `0700`/`0600`、网页刷新设置页只见密钥掩码、重启 `systemd` 服务后无密码恢复佳明拉取且中断任务可在网页一键续跑。
