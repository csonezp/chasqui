# Chasqui · 本地跑步训练日志与 AI 私教工作台

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo/chasqui-mark-dark.svg">
  <img src="assets/logo/chasqui-mark.svg" width="72" height="72" alt="Chasqui 标志">
</picture>

> **Chasqui（查斯基）** 是古印加帝国的职业山地长跑信使。他们翻越海拔数千米的安第斯山道，在山野驿站间日夜接力奔跑，随身携带**结绳记事（Quipu）** 精准记录数据，只为将最新的情报与战报第一时间送达目的地。
>
> 正如其名，**Chasqui** 陪伴你的每一次路跑与越野：自动同步并校准佳明原始 FIT 数据，提供可视化能力总览、秒级曲线与隐私轨迹回放、本地专业算法 / AI 多引擎双轨评分以及周月周期复盘，并在完赛后第一时间把专属战报送达飞书。

单进程本地运行的佳明国区跑步分析服务。一个 Python 进程托管 Web 控制台、REST/SSE API、定时调度器、同步/报告后台队列与可选飞书长连接，无需 Redis、外部数据库或 `crontab`。训练记录和凭据默认保存在本机 `data/`；启用外部 AI 或飞书推送时，相应服务会收到用于评分的训练数据或推送内容。

---

## 界面预览

以下截图来自同一份虚构的八周训练记录，共 27 次路跑、5 次越野。配速、心率和 GPS 轨迹均为合成数据，评分和周报由 Chasqui 的本地算法生成。

**能力总览**把路跑和越野能力并排展示。五维雷达图可以对比 30 天前的状态，右侧曲线可以看到每次训练后的评分变化。

![能力总览，展示路跑与越野能力分、训练负荷、五维雷达图和八周评分趋势](assets/screenshots/dashboard.png)

| 单次活动 · 山脊环线越野 | 周期复盘 · 一周训练 |
| --- | --- |
| [![越野活动详情，左侧为 GAP、心率和海拔曲线，右侧为按配速着色的离线轨迹](assets/screenshots/trail-activity.png)](assets/screenshots/trail-activity.png) | [![训练周报，展示四次跑步的总量、路跑与越野占比、心率强度分布和下周建议](assets/screenshots/weekly-report.png)](assets/screenshots/weekly-report.png) |
| 这次 13.4 km 越野的实际均配速为 6:41/km，按坡度折算的平地等效配速（GAP）为 6:16/km。 | 同一周的 4 次训练合计 36.6 km。周报把跑量、爬升和强度分布汇总在一起，并给出下周建议。 |

---

## 核心能力一览（v0.2）

- **能力总览首页（Dashboard · 路跑/越野 1:1 双平权与三态自适应）**：
  - 路跑与越野拥有完全对等的双五维能力体系（路跑：耐力/速度/有氧效率/跑姿经济/训练规律 + 5K–全马预估；越野：双向共享有氧底座/爬坡能力/起伏巡航/山地耐力/下坡控速 + ITRA 20K–100K 完赛预估），纯越野选手无需路跑记录即可独立建立与演进越野能力分；
  - 自动按历史归档自适应切换 **双栖 50:50 对等布局**、**纯路跑特化视图** 或 **纯越野镜像视图**，提供路跑/越野五维单卡切换雷达（支持 30 天前对比）、同等权重能力演进与历史版本双线叠加、路跑/越野堆叠跑量与爬升双轴图、ATL/CTL/TSB 负荷状态与备赛倒计时。
- **单次深度详情与隐私轨迹（`/#/activities/:id`）**：
  - 双精度 FIT 时序剖析（概览秒开 + 缩放加载真 1Hz 实测点，计时暂停严格留白不插值），越野时序曲线默认显示 GAP，每公里分段默认显示实际配速，有坡度数据时可切换 GAP。配速/GAP、心率 Z1–Z5 区间与异常心率清洗阴影、功率/步频叠加、海拔剖面与上坡/平路/下坡三地形均配速联动。
  - **纯离线零外部请求 GPS 染色轨迹**（支持按配速/心率/功率/海拔着色、整公里标记、与曲线双向悬停联动）；在线地图底图（OpenStreetMap / 高德）默认关闭，需经隐私告知确认后按视口加载。
  - 完整公里与 `<980m` 尾段隔离的 Splits 明细（含 GAP、均步频、爬升/下降、均功率）、已发布评分版本并排对比、级联重评影响条数预检。
- **「算法为主，AI 为辅」双层协同与异步评价**：
  - 本地内置 `local_algo` 专业运动生理算法作为始终生效的主引擎（两层解耦 `physiology.py` `v2.4+` 混合最优底层：90 天 Critical Speed `CS/D'` 融合 + Daniels/Emig-Peltonen/Runalyze Shape/Vickers-Smyth 分距路跑集成 + TRAP/Emig-ITRA 越野超马 + Firstbeat 式稳态 VO2max / Strava GAP / 同负荷心率漂移 / 卡尔曼方差更新 / Banister TRIMP / Seiler 80/20），零凭据、零费用即可全链路运行；`antigravity`、`traecli`、`codex`、`llm_api` 作为按需启用的 AI 辅助评价引擎。
  - **3 种算法与 AI 协同模式（系统设置 → 算法 可切换）**：
    1. **本地算法为主 + AI 修正评价（默认推荐）**：日常同步与单次重评由本地生理算法先秒级出分并展示初版复盘，记录展示「AI 评价中」状态，同时在后台异步线程由 AI 结合语境撰写私教评价并在代码护栏内微调打分，完成后自动更新分数与评价（全量/区间重跑仍保持严格串行）；
    2. **纯本地打分 + AI 评语**：全部数值分数与完赛预测 100% 锁定本地确定性算法（换模型零漂移、显著省 Token），本地先出初版，再由后台异步线程调用 AI 补充私教复盘（全量/区间重跑保持串行）；
    3. **纯本地算法**：100% 本地离线算法即时完成打分与复盘，不调用任何外部 AI。
  - 同步、AI 修正和全量重评可随时提交，共用一条评分队列。同批活动按训练时间计算，后一次使用前一次的定稿结果。AI 修正数值时逐条调用；纯本地和仅补评语仍支持窗口批量处理。历史活动重新打分时，已评分的后续活动一并顺序更新。
  - 每次模型请求的总预算为首次调用加 Provider 配置的重试次数（0–2 次），服务恢复后沿用已用次数。耗尽后以本地分数定稿并标记「缺 AI 评语」，后续训练继续。活动详情的「补 AI 评语」只补文字；切到纯本地会停止后续评分请求。
  - AI 评分结合本次 FIT 的课表信息、配速事实表和近 5 次同类型活动。历史 AI 建议的评分权重为零，仅在分数已锁定的纯评语模式下，才会附上上一场活动在本次开跑前已发布的建议。
  - 每次外部模型调用的排查文件位于 `data/logs/llm/<UTC 日期>/<call_id>/`。`request.json` 保存实际应用请求、任务 ID 和活动 ID 列表，`response.raw` 保存收到的回复，`result.json` 与 `validation.json` 分别记录调用和业务校验结果。每次重试有独立的调用 ID；可在 `data/logs/ai.jsonl` 按任务或活动查询。日志包含个人训练信息，仅在本机保存。
- **周期复盘报告引擎（`/#/reports`）**：支持周报/月报/基线归档，统计快照与 AI 解读解耦（解读失败保留统计并支持单独重试）、修订版递增不覆盖旧版、支持为周期报告单独指定 `AI.report_provider`、定时推送默认关闭。
- **飞书 Interactive Card 2.0 与长连接指令**：单次战报、周/月复盘与状态速查卡片全面采用 `分:秒/km` 配速与直达控制台深链按钮；支持私聊 `同步`、`状态`、`周报`、`帮助` 指令。
- **单用户访问密码与安全绑定**：默认仅绑定 `127.0.0.1:8080`；开启密码后保护全部数据/轨迹/SSE/诊断接口（`scrypt` + HMAC HttpOnly Cookie + 5 次失败限流 + 退出/改密立即作废旧 Cookie）。

---

## 10 分钟快速上手

### 方式一：本机 Python 直接运行（推荐，同时支持本地 CLI 评分引擎）

运行环境要求：**Python 3.12+**（开发环境为 3.13）、Node.js 22+（仅构建前端产物时使用）。

```sh
uv venv --python 3.13
uv pip install -e '.[dev]'
(cd web && npm ci && npm run build)
.venv/bin/chasqui serve
```

浏览器访问 `http://127.0.0.1:8080`。

> **零凭据最快体验路径**：
> 1. 进入 **系统设置 → 算法**，将协同模式设为「纯本地算法」并保存；
> 2. 进入 **同步中心 → 历史全量导入**，直接拖入佳明官网导出的 `.zip` 数据包（无需登录佳明账号，也无需配置 API Key）；
> 3. 几秒后返回 **能力总览**、**跑步记录** 与 **周期复盘** 即可体验完整可视化分析。

### 方式二：Docker Compose 一键运行（适合 NAS / Linux 服务器）

> **注意**：容器镜像内不包含宿主机本地 CLI（`agy` / `traecli` / `codex`），推荐配合 `local_algo`（离线专业算法）或 `llm_api`（标准 HTTP 模型接口）使用；若需调用宿主机 CLI，请采用本机 `systemd` 部署。

```sh
docker compose up -d --build
```

默认仅绑定宿主机 `127.0.0.1:8080:8080`，数据持久化在当前目录的 `./data`。可通过 `docker compose ps` 检查健康状态。

---

## 局域网 / Tailscale 远程访问与安全建议

Chasqui 面向个人本机或受限局域网/Tailscale 使用，**切勿无密码直接暴露至公网**。

1. 先在本机访问 `http://127.0.0.1:8080/#/settings`，进入 **系统** 标签页启用**单用户访问密码**（至少 8 位）。
2. **推荐方式（Tailscale Serve / 反向代理 HTTPS）**：保持 Chasqui 仅监听 `127.0.0.1:8080`，通过 Tailscale Serve 或 Nginx/Caddy TLS 反向代理转发，并在环境变量中配置 `CHASQUI_ALLOWED_HOSTS=你的域名或Tailscale主机名`。
3. **直接局域网监听**：若需运行 `chasqui serve --host 0.0.0.0`，服务会自动校验是否已启用控制台访问密码——未启用时默认拒绝启动，防止明文暴露本地 GPS 与健康数据（仅限调试或宿主机已做回环端口映射时使用 `--allow-insecure-lan`）。

---

## 升级、备份与回滚

- **完整备份**：先停止服务（`systemctl stop chasqui` 或 `docker compose down`），再将整个 `data/` 复制到受保护的仓库外目录，包括 `run_analyzer.db`、可能存在的 `-wal`/`-shm` 文件、凭据和原始活动。
- **发布源码**：`data/credentials/secrets.json` 以明文保存凭据。只提交配置模板 `.env.example`，不要提交真实 `.env`、佳明导出包、训练轨迹或数据备份。自定义 `CHASQUI_DATA` 或 `CHASQUI_CLI_HOME` 时也应使用仓库外的目录。
- **从 Phase 1（v0.1）升级至 Phase 2（v0.2）**：
  1. 停止旧服务并备份 `data/`；
  2. 拉取新代码、重新安装 Python 包并重新构建 `web/dist`（或重建 Docker 镜像）；
  3. 启动服务：SQLite 自动执行 `user_version 2 → 3` 原地兼容迁移，原有活动与已发布评分完全保留，历史周期报告推送默认保持关闭。
  4. 历史 Phase 1 活动查看详情时支持按需从只读 `raw_fit/` 重建真 1Hz 缓存（不改写任何历史评分）；若配置已变则以旧降采样精度展示并明确标注。
- **回滚**：停止新版本，切回旧版本代码并恢复升级前备份的 `data/` 即可。

---

## Linux systemd 部署与 CLI 隔离权限

`deploy/chasqui.service` 为单 worker 的 systemd 模板：将项目及已构建网页放入 `/opt/chasqui`，创建独立系统用户 `chasqui`，数据目录指向 `/var/lib/chasqui/data`，禁止使用 root 运行。

- 标准 HTTP Provider（`llm_api`）与 `local_algo` 不依赖本地 CLI。
- 三个 CLI Provider（`antigravity` / `traecli` / `codex`）均以参数数组非交互调用、Prompt 经 stdin 传入并运行于空只读工作目录；可通过管理员环境变量 `CHASQUI_ANTIGRAVITY_BIN`、`CHASQUI_TRAECLI_BIN`、`CHASQUI_CODEX_BIN` 锁定可执行文件路径。
- 当配置了 `CHASQUI_CLI_HOME=/var/lib/chasqui/cli-home` 时，需在 Linux 安装 `bubblewrap`（`bwrap`）并以服务用户在该目录完成登录；运行时会屏蔽业务数据目录，隔离器不可用时直接拒绝执行而不静默降级。

---

## 本机每两分钟自动更新

Linux 用户服务可以从 GitHub 的 `main` 拉取更新。每个新提交在独立目录构建并安装后端 wheel、执行 `npm ci` 和前端生产构建、运行后端测试。构建通过后，发布器等待正在执行的任务结束，切换版本、重启服务，再从本机检查 API、首页和静态资源。启动检查失败会切回上一个健康版本。应用版本回退只切换代码和依赖，数据库迁移的备份见上文。

安装需要可用的 Git、uv、Python 3.12+、Node/npm 和 systemd 用户管理器。在仓库根目录执行以下命令，将示例中的数据目录替换为本机实际路径。已有部署应沿用原来的监听地址、允许的主机名及 CLI 环境配置。

```sh
install -d -m 700 ~/.config/systemd/user ~/.config/chasqui ~/.local/share/chasqui-deploy
install -m 644 deploy/user/*.service deploy/user/*.timer ~/.config/systemd/user/
install -m 600 deploy/update.py ~/.local/share/chasqui-deploy/update.py
# 首次安装时创建，已有配置请直接编辑
test -e ~/.config/chasqui/local.env || echo "CHASQUI_DATA=$PWD/data" > ~/.config/chasqui/local.env
loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable chasqui-local.service
systemctl --user enable --now chasqui-update.timer
systemctl --user start chasqui-update.service
```

更新器默认跟踪 `https://github.com/csonezp/chasqui.git`，可在 `~/.config/chasqui/build.env` 中设置 `CHASQUI_REPO` 或包索引 `UV_DEFAULT_INDEX`。私有仓库需为该用户配置可非交互读取仓库的 Git 凭据。发布目录位于 `~/.local/share/chasqui-deploy/releases/`，`healthy` 指向验证通过的提交，`previous` 指向前一版。用 `systemctl --user list-timers chasqui-update.timer` 查看下次检查时间，用 `journalctl --user -u chasqui-update.service -n 80` 查看拉取、构建和重启记录。

---

## 飞书长连接支持指令

首次接入可直接复制[完整权限集 JSON](docs/feishu-permissions.json)，再按[机器人回调配置](docs/FEISHU_SETUP.md#3-机器人回调配置)订阅私聊消息事件。只配置「事件配置」，不需要填写回调 URL。用一张测试卡和一条私聊 `帮助` 消息分别验证收发。

在 **系统设置 → 飞书** 选择「自建应用私聊」，开启长连接并填写白名单 `open_id` 后，可直接私聊机器人发送：

| 指令 | 作用 |
| --- | --- |
| `同步` / `sync` / `拉取最新` | 触发一次佳明增量同步（受防连点冷却与任务去重保护） |
| `状态` / `status` | 以文字回复路跑/越野能力、最近一次跑步和佳明同步状态 |
| `周报` / `weekly` | 在独立报告队列触发本周复盘报告生成并推送 Interactive Card 2.0 卡片 |
| `帮助` / `help` | 返回可用指令速查说明 |

---

## 验证命令

```sh
# 1. 代码风格与静态检查
.venv/bin/ruff check src tests

# 2. 后端全量自动化测试（单元、迁移、鉴权、时序、报告、飞书）
.venv/bin/pytest -q

# 3. 前端 TypeScript 类型检查与生产构建
(cd web && npm run build)

# 4. 浏览器全链路 E2E 测试（若已装本机 Chrome 可加 PLAYWRIGHT_CHANNEL=chrome）
(cd web && PLAYWRIGHT_CHANNEL=chrome npm run test:e2e)
```

服务启动后可访问 `/docs` 查看完整 OpenAPI 契约。产品与实施文档见 [PRD](docs/PRD.md)、[本地评分算法详解](docs/LOCAL_ALGORITHM.md)、[算法多版本离线评测报告](docs/ALGORITHM_BENCHMARK_REPORT.md)、[Phase 1 计划](docs/plan1.md)、[Phase 2 计划](docs/plan2.md) 与 [MVP 验收清单](docs/MVP_ACCEPTANCE.md)。
