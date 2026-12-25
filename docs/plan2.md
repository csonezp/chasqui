# Chasqui · Phase 2（完整可视化看板、深度复盘与开源交付）技术设计与实施计划（最终版）

> **依据文档**：[PRD.md](./PRD.md)（v2.3）｜**实现起点**：[plan1.md](./plan1.md) 及 Phase 1 现有代码（含真实佳明 FIT 功率/呼吸/坡度心率清洗与 `local_algo` 离线专业算法引擎）。  
> **修订说明（最终融合版）**：结合 `plan2_astar.md` 吸收了 8 项核心数据严谨性与安全设计（长距离 FIT 概览 + 缩放按需读真秒级、Splits 补全与尾段隔离、周期报告统计与解读解耦及修订版本、心率有效覆盖率分母、升级后定时推报告默认关闭、退出/改密令全部旧会话失效、单条级联显示实际受影响条数、访问控制前置至 M1 与 Compose 默认仅绑宿主回环）。本文仅定义实施计划与验收门槛，不代表 Phase 2 功能已经实现。

---

## Goal Description

Phase 2 打通三条核心用户路径：**打开首页看长期能力演进，点开任意一次跑步深挖实测 FIT 曲线与轨迹，在网页与飞书形成周/月周期复盘闭环**；继续坚持单进程、SQLite WAL 与本地文件架构，不重写 Phase 1 的同步与评分核心：

1. **访问安全前置与 Schema v3 无损迁移**：在新增可视化与轨迹接口前先落定可选单用户访问密码（`scrypt` 哈希 + `HttpOnly` HMAC 会话 + `session_version` 退出/改密即时全量失效 + 防爆破限流），保护数据 API、GPS 轨迹、SSE、诊断与写操作；SQLite 从 `user_version=2` 平滑升级至 `v3`，不触发历史重评或改写既有分数。
2. **能力总览首页（Dashboard）与版本对比**：设为默认首页（零数据时展示 3 步冷启动引导，不造假零分或示例曲线）；提供路跑/越野双总分与 30 天涨跌、ECharts 五维能力雷达（含 30 天前对比轮廓）、双体系演化折线（含单次散点与历史 `scoring_run_id` 版本曲线对比）、按周/按月跑量爬升双轴图、ATL/CTL/TSB 负荷图、备赛倒计时与最近跑步入口。
3. **全库检索、抽屉快览与真秒级 FIT 深度复盘页**：列表页升级为服务端全库检索/筛选/排序并兼容旧接口，保留抽屉快览 + 独立深链详情页（`/#/activities/:id`）；针对马拉松与越野长距离活动升级为 **「轻量概览 + 放大区间按需读取真秒级实测点」**（暂停/掉线严格保留断点不插值），补全每公里 Splits（GAP、步频、爬升/下降，不满 1km 尾段不参与最快/最慢完整公里评选）；提供 ECharts 秒级多轴联动图、隐私优先的本地 GPS 分段着色轨迹图（双向联动，可选在线底图）与版本并排对比。
4. **周期复盘体系（统计与解读解耦）与飞书 2.0 闭环**：先算并持久化确定性统计快照（80/20 分布以有效心率时长为分母并展示覆盖率），再调用选定引擎写文字解读（支持可选 `report_provider` 覆盖，AI 失败仍可看统计并单独重试解读）；支持修订历史防晚到活动静默覆写、空周期不调模型、报告失败不阻塞同步；升级飞书 Interactive Card 2.0 富布局卡片（修复 Phase 1 `s/km` 原始输出为 `分:秒/km`）并补全长连接 **`状态`** 与 **`周报`** 指令。
5. **开源即用部署与文档**：保留原生 Linux `systemd`（本地 CLI 首选），补充多阶段 `Dockerfile` 与默认仅绑定宿主回环的单容器 `docker-compose.yml`，完善升级备份/回滚文档与 `local_algo` 零凭据首次体验。

---

## Confirmed Decisions & Boundaries（已确认边界与决策）

> [!NOTE]
> 以下核心边界与产品决策已全部确认，作为 Phase 2 实施基线：
> 1. **GPS 轨迹地图默认离线**：默认采用纯本地零外链矢量轨迹画布（支持按配速 / 心率 / 功率 / 海拔着色、每公里标点与秒级曲线悬停双向联动，100% 离线且零坐标外泄）；右上角保留显式开关按需叠加在线底图（OSM / 高德）。开启在线底图前须明确提示「地图服务会收到所查看区域的瓦片请求」，绝不上传 FIT 或整条路线、不批量预取公共瓦片，使用 OSM 公共瓦片严格遵守 OSM Tile Usage Policy。
> 2. **周期报告引擎支持可选覆盖**：配置新增可选 `AI.report_provider`（留空默认沿用全局生效 Provider；也可按需设为日常单次用零成本 `local_algo`，周/月报单独用 LLM 撰写深度复盘）。升级后周/月报定时推送**默认关闭**，由用户在设置页主动启用。
> 3. **首页默认落点与交互形态**：有跑步数据时默认进入「能力总览首页（Dashboard）」；零数据时展示 3 步冷启动引导并一键跳转同步中心，不展示零分或示例曲线。活动列表保留「抽屉快速预览」并支持一键进入独立深链详情页（`/#/activities/:id`）。
> 4. **运行与安全边界**：仅面向本机与受限局域网/Tailscale（建议配合局域网 HTTPS 入口），本期不做公网网关、多用户注册、MFA 或匿名公开分享。
> 5. **图表 CSP 零报错原则**：引入 `echarts` 按需静态打包进 `web/dist`（无外部 CDN），采用 Canvas 渲染并禁止动态 `<style>` 注入，全站保持严格 `Content-Security-Policy` 且经浏览器验证 0 CSP 报错。

---

## Proposed Changes

### 总体架构增量视图

```mermaid
flowchart TB
    subgraph WebP2["web/ Phase 2 前端 (Hash 深链路由 + ECharts + 本地隐私轨迹)"]
        Login["LoginView (开启密码时拦截)"]
        Dash["Dashboard 能力总览 (雷达/演化/跑量爬升/ATL-CTL-TSB)"]
        ActList["Activities 服务端全库检索 + 抽屉快览 + 冲突处置"]
        ActDetail["ActivityDetail 独立页 (概览→缩放真秒级 + 轨迹双向联动 + 版本并排对比)"]
        ReportsUI["Reports 周期复盘 (基线/周报/月报 + 修订切换 + 安全 Markdown)"]
        SyncSet["SyncCenter & Settings (安全密码 / 报告调度 / 报告引擎覆盖)"]
    end

    subgraph ServerP2["src/chasqui/ Phase 2 后端增量"]
        AuthMW["server/auth.py (scrypt + HMAC Cookie + session_version 失效 + 限流)"]
        DashAPI["server/analytics.py (总览聚合 / 统一统计口径 / 概览+真秒级序列)"]
        ReportEng["reports/ (aggregator.py 先落统计 + generator.py 解读/修订)"]
        SchedP2["server/scheduler.py (周报/月报 Cron, 升级默认关闭)"]
        FeishuP2["feishu/cards.py + ws_listener.py (富卡片 2.0 + 状态/周报指令)"]
        DBv3["SQLite user_version=3 (periodic_reports + 缓存精度元数据)"]
    end

    WebP2 <-->|"Cookie Session + REST/SSE"| AuthMW
    AuthMW --> DashAPI
    AuthMW --> ReportEng
    SchedP2 --> ReportEng
    FeishuP2 --> ReportEng
    FeishuP2 --> DashAPI
    ReportEng --> DBv3
    DashAPI --> DBv3
```

---

### Component 1: SQLite Schema v3 迁移与单用户访问控制（前置 M1）

#### [MODIFY] [schema.sql](../src/chasqui/db/schema.sql) & [repositories.py](../src/chasqui/db/repositories.py)
- `PRAGMA user_version` 从 `2` 原地平滑升级至 `3`（不改写历史活动、不触发重评）：
  1. `activities` 新增可空列 `full_series_path TEXT`、`series_precision TEXT NOT NULL DEFAULT 'downsampled_legacy'`（`raw_1s | downsampled_legacy`），用于区分真秒级实测缓存与旧版 3000 点降采样缓存；
  2. 新增 `periodic_reports` 表（支持**统计与解读解耦**及**同周期多修订留存**）：
     ```sql
     CREATE TABLE IF NOT EXISTS periodic_reports (
       report_id TEXT PRIMARY KEY,
       report_type TEXT NOT NULL,          -- 'weekly' | 'monthly'
       period_key TEXT NOT NULL,           -- '2026-W48' | '2026-11'
       revision INTEGER NOT NULL DEFAULT 1,
       period_start TEXT NOT NULL,         -- YYYY-MM-DD
       period_end TEXT NOT NULL,           -- YYYY-MM-DD
       is_partial INTEGER NOT NULL DEFAULT 0,
       status TEXT NOT NULL,               -- 'stats_ready' | 'ready' | 'interpretation_failed'
       ai_provider TEXT NOT NULL DEFAULT '',
       ai_model TEXT NOT NULL DEFAULT '',
       headline TEXT NOT NULL DEFAULT '',
       summary_metrics_json TEXT NOT NULL,
       content_markdown TEXT NOT NULL DEFAULT '',
       structured_json TEXT,
       last_error TEXT,
       created_at TEXT NOT NULL,
       updated_at TEXT NOT NULL
     );
     CREATE UNIQUE INDEX IF NOT EXISTS periodic_reports_rev
       ON periodic_reports(report_type, period_key, revision);
     CREATE INDEX IF NOT EXISTS periodic_reports_lookup
       ON periodic_reports(report_type, period_start DESC, revision DESC);
     ```
- 既有初始化基线报告直接按已发布 `scoring_runs.baseline_json`（关联 `scoring_run_id`）引用归档，无需重复生成。

#### [NEW] `src/chasqui/server/auth.py`
参照 OWASP Session Management Cheat Sheet 实现轻量可靠的单用户访问边界：
- **密码与会话密钥存储**：使用标准库 `hashlib.scrypt`（随机 16 字节盐，`n=16384, r=8, p=1`）存储口令哈希；与 32 字节 HMAC 签名秘钥及自增 `session_version` 一同保存在 `data/credentials/secrets.json`（权限 `0600`）。
- **即时全局失效**：每次用户**退出登录**或**修改/关闭密码**时，立即递增 `session_version`（改密同时轮转签名秘钥），所有已签发的旧 Cookie 立即作废。
- **Cookie 与限流策略**：签发 `chasqui_session`（`HttpOnly`, `SameSite=Lax`, `Path=/`, 默认 30 天，HTTPS / `X-Forwarded-Proto: https` 下自动启用 `Secure`）；按来源 IP 限制连续登录失败（15 分钟内失败 5 次锁定 15 分钟）。
- **全覆盖鉴权中间件**：开启密码后，除 `/api/v1/health`、`/api/v1/auth/*` 与静态前端外壳外，所有 `/api/v1/*`（含总览、活动、`series`/`track`、报告、SSE 任务流、诊断、设置与全部写操作）未携带有效会话一律返回 `401`。

#### [MODIFY] [cli.py](../src/chasqui/cli.py) & [app.py](../src/chasqui/server/app.py)
- `cli.py` 新增 `--host`（默认 `127.0.0.1`，可用 `CHASQUI_HOST` 覆盖）与 `--allow-insecure-lan` 显式开关；当监听非回环地址且尚未启用网页密码、又未传 `--allow-insecure-lan` 时直接拒绝启动并输出安全指引。
- `app.py` 扩展 `TrustedHostMiddleware` 支持环境变量 `CHASQUI_ALLOWED_HOSTS`（逗号分隔的局域网 IP / Tailscale 域名），并新增认证接口：
  - `GET /api/v1/auth/session`、`POST /api/v1/auth/login`、`POST /api/v1/auth/logout`、`PUT /api/v1/auth/password`。

---

### Component 2: 统一统计口径、能力总览、全库检索与 FIT 真秒级细节

#### [MODIFY] [calibration.py](../src/chasqui/fit/calibration.py) & [dedup.py](../src/chasqui/garmin/dedup.py)
- **心率清洗掩蔽标记**：`clean_heart()` 在将异常点置 `hr = None` 的同时记录 `hr_masked = True`，便于详情页曲线明确灰显清洗区段。
- **双精度时序落盘（解决 3000 点限制）**：
  - 新导入或重校准活动同时写入：
    1. **完整实测秒级时序** `data/parsed_series/{activity_id}-{rev}.full.json.gz`（gzip 压缩列式存储，10 小时越野 ~36,000 点压缩后仅 ~400 KB，保留全部计时暂停与传感器空洞断点、绝不插值）；
    2. **轻量概览时序** `data/parsed_series/{activity_id}-{rev}.json`（≤ 1500 点，保障详情页首屏秒开）；
  - 记录 `series_precision = "raw_1s"`；
  - 历史 Phase 1 活动在首次打开深度详情缩放时，按需从只读 `raw_fit/` 尝试按原校准版本输入重建实测秒级缓存（**仅当可完全复原原校准参数时标为 `raw_1s`**，否则展示已有降采样缓存并明确标注 `downsampled_legacy` 精度）；**绝不触发重评、绝不调用 AI、绝不改写历史分数**。
- **Splits 每公里分段补全（对齐 PRD §5.3）**：
  - 为每公里分段补齐 `avg_gap_s_km`（均等强配速）、`avg_cadence`（均步频）、`elevation_gain_m`、`elevation_loss_m` 以及 `is_partial: bool`（距离 `< 980m` 的尾段标为 `true`）；
  - 最快/最慢公里高亮仅在完整公里（`is_partial == False`）中评比，尾段单独标识避免误导。

#### [NEW] `src/chasqui/server/analytics.py`
统一看板、列表与报告的统计口径（排除 `ignored_short / conflict / error`；已校准未评分的 `pending_ai` 计入跑量与爬升、分数标注“待评分”）：
- `dashboard_overview(store, range_key="6m", compare_run_id=None)`：
  - 返回最新双总分、30 天涨跌与 **30 天前五维雷达轮廓**（取截止日当时最后一份已发布快照；历史跨度不足返回 `null` 由前端展示“暂无对比”）；
  - 双体系演化折线 + 单次能力/执行散点（支持 `3m / 6m / 1y / all`），重评运行期间仅展示旧版已发布曲线，绝不展示半截新曲线；支持传入已发布 `compare_run_id` 叠加历史重评批次曲线；
  - 最近 16 周 / 12 月跑量（km）与爬升（m）聚合、ATL/CTL/TSB 负荷曲线与 ACWR 状态标签、备赛倒计时与最近 8 次活动摘要。
- `activity_series(store, activity_id, mode="overview", start_s=None, end_s=None)`：
  - 不暴露任何本机文件路径；
  - `mode="overview"` 返回轻量概览列式数组（`t`, `dist_m`, `pace_s_km`, `gap_s_km`, `hr`, `hr_masked`, `spm`, `alt`, `grade`, `power`, `phase`）、`precision` 标记、`hr_zone_bounds`；
  - `mode="range"` 按 `[start_s, end_s]` 从 `full_series_path`（或按需重建的只读 FIT）精确截取真实 1Hz 实测点（单次上限 4000 点，超出则提示继续放大），严格保留暂停与缺失 `null` 断点；
  - 独立 `activity_track(store, activity_id)`（或与概览拆分端点 `GET /api/v1/activities/{id}/track`）：返回分段着色轨迹点（`idx, lat, lon, pace, hr, power, alt, t, dist`）与完整公里标点 `km_markers`，跑步机或无有效 GPS 坐标时返回空数组。
- `query_activities(store, ...)`：
  - 服务端全库检索：支持 `q`（标题或 AI 一句话评语）、`subtype`、`status`、`grade`（数据质量等级 A/B/C）、`date_from`、`date_to`、`min_ability`、`max_ability`、`min_quality`、`max_quality`、`sort_by`、`sort_dir`、`offset`、`limit`；
  - 保持 `GET /api/v1/activities` 返回 JSON 数组以 100% 兼容 Phase 1 测试与客户端，通过 `X-Total-Count` 响应头返回筛选后的精确总数。
- `cascade_preview(store, activity_id)`：计算勾选级联重评时后续实际受影响的有效活动条数 `affected_count` 与最新日期，供前端二次确认弹窗精准展示。
- 新增接口汇总：
  - `GET /api/v1/dashboard`（支持 `range`, `compare_run_id`）
  - `GET /api/v1/activities/{id}/series`、`GET /api/v1/activities/{id}/track`
  - `GET /api/v1/activities/{id}/cascade-preview`、`POST /api/v1/activities/{id}/resolve-conflict`
  - `POST /api/v1/garmin/profile/sync`（优先读取最近 FIT `device_profile` + 可选佳明资料，返回建议心率与阈值供设置页一键回填）。

---

### Component 3: 周期复盘引擎（统计/解读解耦）与飞书 2.0 闭环

#### [MODIFY] [schemas.py](../src/chasqui/ai/schemas.py)、[local_algo.py](../src/chasqui/ai/local_algo.py)、[providers.py](../src/chasqui/ai/providers.py) & [engine.py](../src/chasqui/scoring/engine.py)
- 新增 `PeriodicReportOutput(Model)` 强校验契约（`headline`, `summary`, `highlights`, `fatigue_and_risk`, `next_period_focus`, `markdown_body`），以及纯本地打分模式专用的轻量契约 `ReviewOnlyOutput` / `WindowBatchReviewOnlyOutput`。
- 在 `local_algo.py` 新增 `_evaluate_periodic_report(data, preset_name)`，明确标注“本地统计复盘”，完全不联网，基于 80/20 分布、跑量增幅、五维变动与 Banister TSB/ACWR 输出结构化 Markdown 周期报告。
- **本地算法基线协同与高质量上下文（`engine.py`）**：
  - `AI` 配置新增 `collaboration_mode: Literal["algo_anchored", "algo_score_ai_review", "pure_ai"] = "algo_anchored"`：默认在调用外部 LLM 前本地先算出 `algo_baseline` 并注入上下文，通过 `guard()` 约束有界偏离（单次能力 ±8、质量 ±12、冷启动总分 ±8、单次步长偏离 ±2）与五维加权自洽；切至 `algo_score_ai_review` 时分数 100% 锁定本地确定性算法，LLM 仅返回 `ReviewOnlyOutput` 专职写复盘；同时保留 `pure_ai` 供多版本对照。
  - 每次评分请求统一前置注入 `precomputed_facts`（已格式化 `分:秒/km` 配速/GAP、五区占比、缺失传感器清单、近 5 次同类型对比差值）、丰富后的 `recent` 历史摘要及上次评分的 `last_coach_suggestion` 连续私教记忆，并把协同模式写入 `scoring_version`（如 `1.0+algo_anchored`）以便版本对比。

#### [NEW] `src/chasqui/reports/aggregator.py` & `src/chasqui/reports/generator.py`
- **确定性统计快照（`aggregator.py`）**：
  - 使用 `sync.timezone`（默认 `Asia/Shanghai`）；周报以周一为起点（周日 21:00 生成截至当前时刻，未结束周期标 `is_partial=1`）；月报每月 1 日 09:00 生成**上一个完整自然月**；
  - 统一计算周期跑量、时长、爬升、有效次数、子类型分布、能力分期初期末变化、周期末 ATL/CTL/TSB/ACWR、代表性高质量课次与备赛倒计时；
  - **严格强度分布口径**：Z1–Z5 占比与 Seiler 80/20 比例以**有效心率时长为分母**，同步输出 `hr_coverage_ratio`（有效心率时长 / 总移动时长），无心率活动绝不计入低强度。
- **统计与解读解耦及修订版本（`generator.py`）**：
  1. 任务启动后先落盘确定性统计快照至 `periodic_reports`（`status='stats_ready'`，同周期重新生成则 `revision += 1`，**晚到活动不静默覆写已发送的旧修订，旧版可随时查阅**）；
  2. **空周期短路**：若周期内 0 次有效跑步，直接生成简明休整期汇总，**不调用 AI 模型**；
  3. **锁定引擎与独立重试**：锁定启动时刻的 `report_provider or ai.active` 与模型写入解读；若 AI 调用失败则将报告置 `status='interpretation_failed'` 并保留统计快照完全可读，网页可一键单独重试解读（`POST /api/v1/reports/{id}/retry-interpretation`），**不自动切换引擎、不重打任何跑步分**；
  4. **独立任务队列解耦**：`TaskManager` 为 `weekly_report` / `monthly_report` 分配独立并发通道（不与佳明同步/评分写锁互相卡死），报告失败绝不阻塞后续增量同步。

#### [MODIFY] [config.py](../src/chasqui/config.py) & [scheduler.py](../src/chasqui/server/scheduler.py)
- `AI` 新增可选 `report_provider: ProviderName | None = None`（留空随全局生效 Provider）。
- `Feishu` 新增定时报告配置，**升级后定时推送默认关闭**（避免老用户意外收到推送）：
  - `weekly_report_enabled: bool = False`、`weekly_report_day: Literal["mon".."sun"] = "sun"`、`weekly_report_time: Clock = "21:00"`
  - `monthly_report_enabled: bool = False`、`monthly_report_day: int = 1`、`monthly_report_time: Clock = "09:00"`
- `Scheduler.reload()` 按 `sync.timezone` 注册/重载 `weekly-report` 与 `monthly-report` `CronTrigger` 任务，同周期幂等防重复触发。
- 报告 REST 接口：`GET /api/v1/reports`、`GET /api/v1/reports/{id}`、`POST /api/v1/reports/generate`（202）、`POST /api/v1/reports/{id}/retry-interpretation`（202）、`POST /api/v1/reports/{id}/resend`（202）。

#### [NEW] `src/chasqui/feishu/cards.py`、[MODIFY] [sender.py](../src/chasqui/feishu/sender.py) & [ws_listener.py](../src/chasqui/feishu/ws_listener.py)
- **Interactive Card 2.0 富卡片升级（`cards.py`）**：
  - 单次战报卡：训练类型与质量分色条、`column_set` 双栏分值区（单次双分 vs 路跑/越野总分±Δ）、**修复 Phase 1 原样输出 `s/km` 统一改为 `分:秒/km`**（同步含 GAP、功率 NP/IF、EF、解耦 %）、条件校准提示条、结构化私教评语、底部按钮直达 `{dashboard_url}/#/activities/{activity_id}`；
  - 周报 / 月报卡片：展示周期跑量/爬升/80-20 分布（附心率覆盖率）/总分变动/疲劳预警/下周期重点，底部按钮直达 `{dashboard_url}/#/reports/{report_id}`；
  - 当前状态摘要卡：展示已发布双总分、近 30 天涨跌、最近一次跑步、上次同步时间与脱敏佳明授权状态。
- **飞书长连接补全 4 组指令（`ws_listener.py`）**：
  - `同步` / `sync` / `拉取最新`（保持不变）；
  - `状态` / `status`：直查本地 SQLite 秒回状态摘要，不触发佳明拉取或 AI 调用，不受同步锁阻塞；
  - `周报` / `weekly`：秒回执后复用或触发本周报告任务并推送周报卡（共享白名单、消息去重、防连点冷却与 Outbox `uncertain` 人工确认）；
  - `帮助` / `help`：列出完整 4 组指令。

---

### Component 4: Phase 2 完整可视化 Web 控制台（`web/`）

#### [MODIFY] [package.json](../web/package.json) & [App.tsx](../web/src/App.tsx)
- 引入 `echarts`（按需模块注册，无 CDN，零 CSP 违规）；采用基于 `window.location.hash` 的稳定本地深链路由（`/#/`、`/#/activities`、`/#/activities/:id`、`/#/reports`、`/#/reports/:id`、`/#/sync`、`/#/settings`），刷新与飞书卡片跳转均直达对应页面。
- 顶栏升级为 5 大导航（**能力总览 / 跑步记录 / 周期复盘 / 同步中心 / 系统设置**）；开启密码且未登录时渲染独立 `LoginView`，已登录状态在顶栏提供安全「退出登录」按钮。

#### [NEW] `web/src/components/Charts.tsx` & `web/src/components/TrackMap.tsx`
- **`Charts.tsx`**（Canvas 渲染 + `ResizeObserver` 自适应 + Chasqui 色系）：
  1. `AbilityRadarChart`（五维雷达 + 勾选叠加「30 天前轮廓」，不足时提示“暂无对比”）；
  2. `AbilityEvolutionChart`（路跑/越野折线 + 单次散点 + `3M/6M/1Y/ALL` + 可选叠加历史重评批次曲线）；
  3. `VolumeClimbChart`（按周/按月切换，跑量柱状 + 爬升折线双轴图）；
  4. `TrainingLoadChart`（ATL / CTL / TSB 三线 + 疲劳/巅峰背景色带 + ACWR 状态提示）；
  5. `FitTelemetryChart`（横轴切换时间/距离、配速/GAP 切换、心率叠加 Z1–Z5 背景色带与清洗灰区、步频/功率/海拔坡度、保留断点不插值；DataZoom 放大时自动拉取 `mode=range` 真秒级实测点；悬停触发 `onHoverIndex` 联动轨迹游标）。
- **`TrackMap.tsx`**：
  - 默认纯本地零外链矢量轨迹画布，按配速 / 心率 / 功率 / 海拔分段着色，绘制起终点与完整公里标点，实时响应曲线悬停定位游标；跑步机或无有效坐标自动隐藏；
  - 点击「叠加在线底图（OSM / 高德）」前明确提示「开启后地图服务将收到当前查看区域的瓦片请求（不上传 FIT 或整条路线）」，确认后仅加载选定来源，不批量预取瓦片。

#### [NEW] `web/src/pages/Dashboard.tsx`
- 能力总览默认首页：无数据时展示 3 步冷启动引导（不展示零分或假曲线）；有数据时呈现双能力卡、30 天对比五维雷达、双能力演化图（含版本对比）、周/月跑量爬升图、ATL/CTL/TSB 负荷图、备赛倒计时与最近跑步列表。

#### [MODIFY] [Activities.tsx](../web/src/pages/Activities.tsx) & [NEW] `web/src/pages/ActivityDetail.tsx`
- **列表页**：接入服务端全库筛选（标题/评语、日期、子类型、双分区间、数据质量、状态）、排序与 `X-Total-Count` 分页；保留抽屉快速预览，并新增「打开完整复盘页 ↗」入口与 `conflict` 冲突一键处理弹窗。
- **独立详情页（`/#/activities/:id`）**：全宽布局整合双轨评分、ECharts 秒级多轴联动图（支持缩放看 1Hz 实测点并展示精度标牌）、双向联动 GPS 轨迹图、补全 GAP/步频/爬升的 Splits 表（尾段单独标注不参评最快/最慢）、FIT 6 步校准日志、**历史重评版本并排差异对比**（无历史指标版本明确标注不套用当前曲线），以及勾选级联重评时动态请求并展示**实际受影响条数 N** 的确认弹窗。

#### [NEW] `web/src/pages/Reports.tsx` & [NEW] `web/src/components/MarkdownView.tsx`
- 统一归档展示初始化基线、周报与月报：左侧筛选列表，右侧展示周期核心 KPI、80/20 强度条（明确标注心率覆盖率）、修订历史切换器、纯 React 安全 Markdown 渲染（零 `dangerouslySetInnerHTML`）、解读失败时的「单独重试解读」按钮、右上角「手动生成周期报告」弹窗与「推送/补发至飞书」按钮。

#### [MODIFY] [Settings.tsx](../web/src/pages/Settings.tsx)
- **档案 Tab**：新增「一键拉取佳明/手表心率参考值」按钮。
- **AI Tab**：新增可选「周期报告专用引擎」下拉（留空随全局 Provider）以及「算法与 AI 评分协同方式」三档切换（`本地算法基线协同` 默认 / `纯本地打分 + AI 评语` / `纯 AI 自主评估`）。
- **飞书 Tab**：新增周报/月报定时推送开关（默认关闭）与时间配置。
- **系统 Tab**：新增单用户访问密码启用/修改/关闭面板、当前会话状态与远程安全访问指南。

---

### Component 5: 开源容器化部署与文档完善

#### [NEW] `Dockerfile` & `docker-compose.yml`
- **`Dockerfile`**：两阶段构建（`node:22-slim` 构建 `web/dist` → `python:3.12-slim` 安装 `chasqui` 并以非 root 用户运行），挂载 `/data`（`CHASQUI_DATA=/data`）。
- **`docker-compose.yml`**：单容器零中间件配置，**默认仅发布到宿主回环 `127.0.0.1:8080:8080`**（避免误暴露公网），挂载 `./data:/data` 与健康检查，支持使用 `local_algo` 完成零佳明/零模型/零飞书凭据的开箱首验。

#### [MODIFY] [deploy/chasqui.service](../deploy/chasqui.service)、[.env.example](../.env.example) & [README.md](../README.md)
- 补全环境变量示例（`CHASQUI_HOST`、`CHASQUI_ALLOWED_HOSTS`、`CHASQUI_PORT`）；
- 更新 `README.md`：10 分钟 Linux 快速上手（含 `local_algo` 零凭据体验）、`systemd` vs Docker 选择指南、旧库备份/升级/回滚操作步骤，以及局域网 HTTPS / Tailscale + 单用户密码远程访问指南。

---

## Implementation Sequence & Milestones

单名熟悉现有代码的全栈工程师估算 **18–25 人日**（不含真实外部账号审批等待）：

| 里程碑 | 预估工作量 | 核心交付 | 退出验收条件 |
| --- | ---: | --- | --- |
| **P2-M1：迁移、统计口径与访问控制** | 3–4 人日 | SQLite `v2 → v3` 迁移、`server/auth.py`（`scrypt` + `session_version` 失效 + 限流）、`cli.py` 安全绑定校验、`analytics.py` 统一口径 | v2 样本库无损升级与备份恢复；历史分数不变；开启密码后未授权请求访问任意数据/GPS/SSE/诊断一律 `401`，退出/改密后旧 Cookie 立即失效 |
| **P2-M2：能力总览首页与全库检索** | 3–4 人日 | `GET /api/v1/dashboard`、服务端全库筛选排序 + `X-Total-Count`、冲突处置、`Dashboard.tsx`（4 组 ECharts 图表）、列表页升级与 Hash 路由 | 有数据默认进总览首页、空库仅展示 3 步引导不造假图；30 天对比与版本叠加曲线准确；跨页全文/分数区间检索可复现；0 CSP 报错 |
| **P2-M3：FIT 真秒级深度详情与隐私轨迹** | 5–7 人日 | 双精度时序（`full.json.gz` + 概览）、按需从只读 FIT 重建、Splits 补齐 GAP/步频/爬升与尾段隔离、`FitTelemetryChart`、`TrackMap`、`ActivityDetail.tsx`（含级联影响条数与版本并排对比） | 长距离/越野活动支持从概览缩放到真实 1Hz 实测点且断点不插值；曲线与轨迹悬停双向联动；默认离线零第三方请求；旧降采样缓存明确标注精度不误导 |
| **P2-M4：周期复盘引擎与飞书 2.0 闭环** | 4–6 人日 | `PeriodicReportOutput`、`reports/` 统计与解读解耦 + 修订版本、`local_algo` 周期复盘、`report_provider` 覆盖、Cron（默认关闭）、`cards.py` 富卡片 2.0、`ws_listener.py` `状态`/`周报`、`Reports.tsx` | 本地与 AI 两条报告路径均跑通；AI 失败可保留统计并单独重试解读；晚到活动产生新修订；空周期不调模型；报告失败不阻塞同步；飞书 `状态`/`周报` 及 `分:秒/km` 卡片与深链跳转正常 |
| **P2-M5：容器打包、文档与全链路发布验收** | 3–4 人日 | `Dockerfile`、`docker-compose.yml`（默认回环绑定）、`README.md` 升级与部署文档、全量 E2E 与真实 FIT 验收 | 保留 28 项后端测试 + 3 项现有 E2E 全部通过并补齐 Phase 2 新增测试；systemd 与 Compose 均通过全新安装与旧库升级 |

---

## Verification Plan

### Automated Tests

```bash
# 1. 后端代码检查与全量自动化测试（保留现有 28 项 + 新增 Phase 2 测试）
.venv/bin/ruff check src tests
.venv/bin/pytest -q

# 2. 前端类型检查与生产构建
(cd web && npm run build)

# 3. 浏览器全链路 E2E 验证（含 0 CSP 报错与桌面/移动端视口检查）
(cd web && PLAYWRIGHT_CHANNEL=chrome npm run test:e2e)
```

新增核心自动化测试矩阵：
1. **`tests/test_web_auth.py`**：覆盖密码启用/登录/登出/修改/关闭、退出或改密后旧 Cookie 立即失效、未登录访问 `dashboard`/`series`/`track`/SSE/`diagnostics` 返回 `401`、连续错密码触发限流、非回环绑定无密码拒绝启动。
2. **`tests/test_dashboard_and_series.py`**：覆盖 `v2 → v3` 原地迁移且原分数不变、30 天对比与历史不足“暂无对比”、历史 `scoring_run_id` 版本曲线对比、长距离 FIT 概览→区间真秒级缩放与断点不插值、Splits 完整公里与尾段隔离、全库筛选排序与 `X-Total-Count`、级联影响条数预检与冲突解决。
3. **`tests/test_reports_and_feishu_p2.py`**：覆盖 80/20 分布有效心率分母与覆盖率、统计与解读解耦（模拟 AI 失败保留统计并单独重试成功）、晚到活动生成新修订、空周期不调模型、`report_provider` 覆盖、报告失败不阻塞同步、Interactive Card 2.0（`分:秒/km` + 深链按钮）以及长连接 `状态`/`周报` 指令与去重/白名单。
4. **`web/e2e/console.spec.ts` 扩展**：新增端到端贯通回归路径——**升级 Phase 1 数据 → 打开能力总览首页校验 ECharts 与 0 CSP 报错 → 进入 `/#/activities/:id` 校验秒级曲线缩放与离线轨迹零外链请求 → 生成并查阅周报 → 开启密码验证登录拦截与登出失效**。

### Manual Verification（真机与部署签收）

1. **真实路跑与越野 FIT 深度复盘**：用仅保存在本机的路跑和长距离越野 FIT 样本验证概览→缩放真秒级、心率 Z1–Z5 色带与开跑清洗灰区、功率/海拔剖面、GPS 着色轨迹联动，以及跑步机自动隐藏地图；确认离线模式浏览器 Network 面板零第三方瓦片请求。
2. **手机受限局域网与飞书深链闭环**：在局域网 HTTPS / Tailscale 启用单用户密码并用手机登录；在飞书私聊发送 `状态`、`周报`、`同步`，点击收到的 Interactive Card 2.0 按钮直达对应活动详情页或周报详情页。
3. **全新 Linux 10 分钟冷启动**：分别验证 `deploy/chasqui.service` 与 `docker compose up -d`（默认宿主回环绑定），并验证 `local_algo` 零外部凭据开箱体验及备份回滚流程。
