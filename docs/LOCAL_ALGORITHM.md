# Chasqui 本地运动生理评分算法详解（`local_algo` v2.4+）

> 本文档说明 Chasqui 内置离线评分引擎（`local_algo`）及底层 FIT 信号校准、解耦生理底层（`physiology.py`）与特征提取流水线的数学模型、版本演进与工程边界。
> 多公开数据集（Vickers 2016 / CMU TRAP 2018 / UCSD FitRec）跨版本留出验证详见 [算法对比评测报告（v1.9 → v2.4+）](ALGORITHM_BENCHMARK_REPORT.md)。
>
> 涉及核心模块：
> - 解析层：[src/chasqui/fit/parser.py](../src/chasqui/fit/parser.py)
> - 校准层：[src/chasqui/fit/calibration.py](../src/chasqui/fit/calibration.py)（`CALIBRATION_VERSION = "2.0"`）
> - 特征层：[src/chasqui/fit/features.py](../src/chasqui/fit/features.py)
> - **生理底层（Layer 1）**：[src/chasqui/ai/physiology.py](../src/chasqui/ai/physiology.py)（默认 `v2.4+` 混合最优引擎）
> - **评分映射层（Layer 2）**：[src/chasqui/ai/local_algo.py](../src/chasqui/ai/local_algo.py)
> - 引擎与护栏：[src/chasqui/scoring/engine.py](../src/chasqui/scoring/engine.py)

---

## 1. 设计目标与端到端流水线

Chasqui 的本地算法承担两个职责：
1. **离线独立引擎**：零凭据、零 Token、确定性可复现地完成单次双轨打分（能力分 + 执行质量分）、路跑/越野长期能力演进、完赛预测与周期复盘。
2. **AI 协同标尺**：在 `algo_anchored`（默认）与 `algo_score_ai_review` 模式下，为大模型提供稳定的生理基线，配合代码护栏消除换模型漂移与换算幻觉。

```mermaid
flowchart TD
    A["原始 FIT 文件"] --> B["parser.py<br/>1Hz 时序 / 双路 HR / 计圈 / 课表 / RPE"]
    B --> C["calibration.py (v2.0)<br/>距离对齐 / GPS与海拔平滑 / Strava GAP / 双路HR融合与动力学清洗"]
    C --> D["features.py<br/>稳态段 VO2max / 同负荷心率漂移 / MMP / TRIMP / 结构化计圈块"]
    D --> E["engine.py<br/>构建历史上下文（6周跑量·最长距·间隔天数·90天MMP包络与CS/D'·单调性）"]
    E --> F["local_algo.py (Layer 2)<br/>意图识别 → 双五维独立证据 → 卡尔曼方差更新 → 越野专项"]
    F --> P["physiology.py (Layer 1 · 默认 v2.4+)<br/>90d CS/D' 融合 → 分距路跑集成 & TRAP/Emig-ITRA 越野预测"]
    P --> G["guard() 护栏<br/>单次变动限幅 / 预设权重自洽 / 恢复跑保护 / AI 偏离约束"]
```

---

## 2. FIT 解析层（`parser.py`）

除标准 1 Hz 采样（时间戳、距离、速度、海拔、心率、步频、GPS、触地时间、垂直振幅、垂直步幅比、步长、跑步功率、呼吸率、温度）与设备生理档案（`zones_target`、`user_profile`、`time_in_zone`）外，解析层额外提取以下高价值信号：

| 信号 | FIT 来源 | 用途 |
| --- | --- | --- |
| 第二路腕式心率 `hr_wrist` | `record.unknown_136`（值域 `[30, 240]`） | 佩戴外接蓝牙/ANT+ 心率带时，手表腕式光电仍同步记录于该字段，用于双路交叉校验与无损修复 |
| 结构化课表与计圈详情 | `workout`、`workout_step`、`lap`（`intensity` / `lap_trigger`） | 区分热身/主课/恢复/冷身，避免自动 1 km 计圈或热身慢跑污染强度判定 |
| 主观体感 | `session.workout_rpe`、`session.workout_feel` | 检测“主观轻松但功率 IF 极高”的设备 FTP 偏低失配，写入教练点评提示 |
| 设备估算 VO2max | `unknown_140.unknown_7 × 3.5 / 65536` | 仅作只读辅助元数据留存，不直接参与打分 |

---

## 3. 信号校准与双路心率重建（`calibration.py`）

流水线按固定顺序产出 6 条审计日志（`distance`、`heart_rate`、`gps`、`elevation`、`subtype`、`segments`），确保原始 FIT 只读不改写：

1. **官方距离对齐**：官方汇总距离与原始累计距离偏差 > 1% 时等比缩放 `distance` 与 `speed`（修正跑步机测距或赛后手动校准）。
2. **GPS 跳点与速度平滑**：过滤瞬时速度 > 8.5 m/s 的 GPS 飞点；有效速度取 5 秒滚动中位数。
3. **海拔与坡度（含无海拔兜底）**：
   - 有海拔时做 7 点均值平滑、2.5 m 滞回累计爬升/下降、50 m 步长计算坡度；
   - **跑步机 / 无气压计活动**（全序列无 `alt`）将 `grade` 设为 `0.0`，使 `gap = speed`，保证跑步机同样具备完整的效率因子（EF）与心率漂移指标。
4. **三阶段心率清洗与重建（`clean_heart`）**：
   - **一阶滞后动力学基线**：优先使用有效跑步功率（`power > 20 W` 覆盖 ≥ 65%），否则用 GAP/速度，按时间常数 $\tau = 45\text{ s}$ 递推滞后负荷 $E_{\text{lag}}(t)$，在稳定段（长于 1000 s 取 600 s 之后，否则 180 s 之后）拟合线性基线 $\widehat{\text{HR}}(t) = a + b \cdot E_{\text{lag}}(t)$ 与稳健残差标准差 $\sigma_{\text{MAD}}$。
   - **Phase 1 — 双路心率交叉校验（外接心率带）**：当存在显著独立的 `hr_wrist` 时，若 $|\text{HR}_{\text{strap}} - \text{HR}_{\text{wrist}}| \ge 10\text{ bpm}$ 且胸带相对动力学预测误差显著大于腕式（误差差 > 6 bpm 且 > $\max(10, 2.5\sigma)$），直接用 `hr_wrist` **无损替换**并标记 `hr_reconstructed = True`。
   - **Phase 2 — 越界、开跑突跳与锁步频**：过滤超界点；60 s 滑窗步频-心率相关性 $r \ge 0.85$ 且 $|\text{HR} - \text{spm}| \le 4$ 判为锁步频，但**跳过慢走冷身（速度 < 1.8 m/s）**，避免步行步频 ~120 与恢复心率 ~120 巧合重合导致误杀。
   - **Phase 3 — 单路开跑干电极/光电漂移与尖峰**：
     - 结合 `_effort_maintained`（功率 > GAP > 速度）和坡度切换保护（+2.5% 爬坡转陡下坡不误判），识别前 10 分钟心率虚高后的陡降稳态点；
     - 仅在动力学斜率 $b > 0$ 且非爬坡段（前后 30 s 无 ≥ 5% 爬坡）执行开跑残差超限检验，防止恒定下坡参考段误杀开跑爬坡；
     - 剔除相对周围 30 s 中值突增 ≥ 16 bpm 的孤立尖峰。
   - **双轨输出**：被掩蔽点在主序列中设为 `hr = None`（`hr_masked = True`，严格不计入均心率、心率区间、VO2max 与图表曲线）；同时将动力学预测值写入 `hr_filled`，**仅供训练负荷（TRIMP）插补**，避免开跑漂移导致训练负荷少算 10%–15%。

---

## 4. 客观运动生理特征提取（`features.py`）

### 4.1 生理参数解析原则
- **`max_hr`（稳定生理常数）**：用户显式配置了非默认 `max_hr`、阈值心率或自定义区间时，全历史统一采用用户校准值，防止早期手表误设（如偏高 10 bpm）拉歪历史趋势；未配置时自动回退至 FIT 内 `device_profile.max_hr`。
- **`rest_hr`（随体能演进）**：优先读取当次 FIT 的 `device_profile.rest_hr`（在合理生理区间内），真实反映数月内静息心率下降带来的有氧进步。
- **`threshold_hr`（LTHR）**：优先用户配置，缺失时回退至 FIT 阈值心率（若 FIT `max_hr` 与生效 `max_hr` 偏差 > 5 bpm 则按比例归一化）。

### 4.2 Strava 经验 GAP 曲线
采用 Strava（2017）基于大规模真实跑步心率数据拟合的经验分段曲线替代 Minetti（2002）纯代谢模型：
- 下坡省力收益在约 **−10%** 见顶（系数 `0.88`）；
- 陡于 **−18%** 后因离心制动与关节缓冲负荷上升，等效成本重新 **≥ 1.00**（−30% 达 `1.25`）；
- 上坡系数单调上升（+10% 为 `1.44`，+20% 为 `2.09`，+30% 为 `2.95`）。

### 4.3 Firstbeat 式稳态段 VO2max / VDOT
解决传统单点估算把轻松跑当全力比赛（`race_vdot` 截断）以及朴素 `%HRR = %VO2R` 在低强度系统性低估的问题：

1. **稳态窗提取**：跳过热身（≥ 20 min 活动跳过前 5 min，短于 20 min 跳过前 3 min），以 120 s 窗长、60 s 步长扫描，要求窗内有效样本覆盖 ≥ 85 s（兼容 1 Hz 与智能记录低频 FIT）、配速 ≥ 2.0 m/s、速度变异系数 $\text{CV} \le 6.5\%$、心率标准差 $\le 5.5\text{ bpm}$、平均绝对坡度 $\le 4\%$（越野 $\le 5\%$）。
2. **直立跑 HRR 偏置修正**（Swain & Leutholtz 1997 / Cunha 2011）：
   $$\text{HRR}_{\text{eff}} = \frac{\text{HRR} - 0.14}{0.86}, \qquad \widehat{\text{VO}_2\text{max}} = 3.5 + \frac{\text{VO}_2(v_{\text{GAP}}) - 3.5}{\text{HRR}_{\text{eff}}}$$
   其中 $\text{VO}_2(v)$ 采用 Daniels & Gilbert (1979) 代谢耗氧方程，有效区间 $\text{HRR}_{\text{eff}} \in [0.42, 0.98]$。
3. **稳健加权与跑力桥接**：剔除偏离中位数 > 4.5 的异常窗后，按 $(\text{HRR}_{\text{eff}} - 0.35)^{1.4}$ 对高强度稳态窗赋予更高权重；通过经验经济性系数 `0.915` 桥接至 Daniels VDOT 标尺（`steady_state_vdot`），并依据强度档位、有效窗数量与运动子类型计算单次观测标准差 `steady_state_vdot_sd`。
4. **有效 VDOT 合成**：路跑/跑步机不再让慢配速的 `race_vdot` 向下拖累 `steady_state_vdot`；仅在接近全力输出（`HRR ≥ 84%`）或实跑 `gap_vdot` 高于稳态估计时向上融合。

### 4.4 贝叶斯岭正则化同负荷心率漂移
传统 Friel 比值解耦 $\text{EF} = v / \text{HR}$ 隐含“心率过原点”假设；由于直立跑步存在 ~90–100 bpm 的生理截距，后半程提速的渐加速跑会天然抬高 EF、掩盖真实心率漂移。

对时长 ≥ 25 min 的跑步，排除前 7–10 min 热身与最后 1 min 冷身，取活跃跑步点（速度 ≥ 1.8 m/s）构造一阶滞后负荷 $E_{\text{lag}}(t)$（连续有效功率 > 50 W 覆盖 ≥ 80% 时用功率，否则用 GAP），围绕生理先验斜率 $b_0 = (\bar{H} - 0.50 \cdot \text{HR}_{\max}) / \bar{E}$ 求解岭回归：
$$\min_{a, b, c} \sum_i \big(H_i - a - b E_i - c t_i\big)^2 + \lambda (b - b_0)^2$$
- 先验正则项 $\lambda$ 防止渐加速跑中负荷与时间共线性导致斜率漂移爆炸；
- 输出漂移速率 `cardiac_drift_bpm_per_h`（$c$，单位 bpm/h）与等效工作段漂移占比 `aerobic_decoupling_pct`（$c \cdot T_{\text{work}} / \bar{H} \times 100\%$）。

### 4.5 单次 MMP、功率清洗、结构化块与训练负荷
- **跑步功率去零值**：计算均功率与标准化功率（NP）时过滤徒步零功率采样（`power <= 20 W`），避免越野徒步拉垮功率均值。
- **单次 MMP 曲线与 90 天 Critical Speed（`CS / D'`）**：单次活动提取 `180s / 300s / 600s / 1200s / 1800s / 2700s` 的最佳滚动 GAP 速度（`mmp_gap_speed_m_s`）与功率（`mmp_power_w`），取 `≥ 300s` 段最高 Daniels VDOT 为 `best_mmp_vdot`。`engine.py` 在构造每次评分上下文时，跨近 90 天非越野活动聚合各时长最大 GAP 速度包络 `rolling_90d_mmp_gap_speed_m_s`，调用 `physiology.fit_critical_speed()` 拟合 2 参数双曲线临界速度模型 $d(t) = \text{CS}\cdot t + D'$（要求至少 3 个有效窗、跨度 ≥ 300 s、生理边界 $\text{CS} \in [1.8, 6.2]\text{ m/s}$、$D' \in [30, 480]\text{ m}$ 且 $R^2 \ge 0.96$），产出 `cs_vdot_90d`、`cs_m_s_90d`、`d_prime_m_90d` 注入评分上下文。
- **结构化计圈块（`workout_blocks`）**：合并相邻同 `intensity` 计圈，保留各阶段时长、距离、均心率与均速。
- **训练负荷优先级**：补全心率（`hr or hr_filled`）计算的 **Banister 指数 TRIMP** > 功率 **rTSS** > Edwards 区间负荷；引擎同步计算 14 天 **Foster 训练单调性**（日均负荷 / 日负荷标准差），将存在统计耦合争议的 ACWR（Impellizzeri 2020）降级为辅助展示。

---

## 5. 双轨评分与状态演进（`local_algo.py`）

### 5.1 内置模型预设权重

| 预设标识 | 名称 | 路跑五维（耐力 / 速度 / 有氧效率 / 经济性 / 规律性） | 越野五维（有氧底座 / 爬坡 / 起伏巡航 / 山地耐力 / 下坡控速） | 学习率系数 |
| --- | --- | --- | --- | --- |
| `balanced_v1` | 综合标准模型 | 25% / 25% / 25% / 10% / 15% | 35% / 20% / 15% / 20% / 10% | 1.00 |
| `endurance_focus` | 马拉松耐力导向 | 30% / 20% / 25% / 10% / 15% | 35% / 15% / 15% / 25% / 10% | 0.95 |
| `speed_focus` | 速度与阈值导向 | 20% / 32% / 23% / 12% / 13% | 40% / 20% / 15% / 15% / 10% | 1.08 |
| `trail_focus` | 越野与爬升导向 | 25% / 22% / 25% / 13% / 15% | 30% / 25% / 15% / 20% / 10% | 1.00 |

### 5.2 训练意图识别（结构化计圈感知）
1. **越野分级**：按距离、时长、爬升与 ITRA 等强距离（`km + 爬升/100`）分为 `trail_run` / `long_trail` / `trail_race`。
2. **短冷身/慢走护栏**：`< 20 min` 且 `< 3.2 km` 且低速（`< 2.6 m/s`）或低心率（`HRR < 68%`）强制归为 `recovery_run`，杜绝慢走配速波动误判 `interval_run`。
3. **结构化主课检验**：若存在 `workout_blocks`，仅统计 `interval`/`active` 主课段中实际达到阈值/高强度（`≥ 89% LTHR` 或 `≥ 74% HRR`）的有效块：
   - 平均单块 ≥ 5 min、累计 ≥ 10 min 且峰值 ≤ 102% LTHR → `tempo_run`（乳酸阈值节奏跑）；
   - ≥ 2 组更短/更高强度重复块 → `interval_run`；
   - 若课表名含阈值但主课段未达强度（中途放弃/降强度），自动回落为轻松/恢复跑。
4. **无结构化回退**：依次检查 `race`（有心率时不盲信设备 FTP 的 IF）、`interval_run`（要求真实跑速与高强度刺激）、`long_run`、`progression_run`、`tempo_run`、`recovery_run`、`easy_run`、`aerobic_base`。

### 5.3 执行质量分（0–100，五项加权）
由 `heart_rate_control`、`pacing_stability`、`aerobic_decoupling`、`running_form`、`training_fit` 按训练类型自适应加权：
- **去饱和标尺**：常规良好训练落在 75–85 分，高质量课 85–92 分，教科书级执行 92–95 分；短于 15 分钟的冷身跑在 `training_fit` 显式降分，避免短慢跑虚高。
- **结构化课表与越野适配**：结构化阈值/间歇课与技术越野不以平路全程配速 CV 机械扣分，改为评估主课掉速与同负荷漂移。
- **缺失传感器零惩罚**：缺失步频/触地/垂直比/振幅时按可用项重归一化权重，无心率时心率控制项给中性基准 80 分。

### 5.4 路跑五维去共线与卡尔曼方差自适应更新

每个维度拥有独立证据与观测标准差 $r_{\text{obs}}$：

| 维度 | 独立证据来源 | 观测方差 / 隔离策略 |
| --- | --- | --- |
| **有氧效率** | 稳态段 VDOT 映射分 + 长于 30 min 漂移修正 | 随 `steady_state_vdot_sd` 动态缩放；跑步机放大 1.8×；**技术越野与短冷身不更新（$r=\infty$）** |
| **速度与阈值** | 质量课表现 + 近 90 天最佳 MMP VDOT + `v2.4`/`v2.4+` 的 90 天 `CS/D'` 锚点下界 | 比赛/阈值/间歇高权重；轻松跑仅在突破速度下界时上调，否则极高方差（不拖累速度）；**越野与冷身不更新** |
| **耐力** | 有氧底座（45%）+ 近 6 周周跑量（30%）+ 最长单次（25%）+ ≥45 min 抗漂移奖励 | ≥14 km 或 ≥75 min 长距离高置信度；冷启动前 4 次平滑收缩至单次距离证据，防止首跑按 6 周分母被误杀 |
| **跑姿经济** | 有氧底座（45%）+ 速度归一化跑姿分（55%） | 仅在非越野且均速 ≥ 2.2 m/s 的主动跑更新 |
| **训练规律** | 近 6 周跑次频率（55%）+ 活跃周占比（45%）− 高单调性惩罚 | 标尺对齐（周跑 3–4 次约 76–82 分，6 次以上 90+）；冷启动平滑 |

**方差自适应更新公式**（无需额外数据库列，兼容现有 `Overall` Schema）：
- 先验不确定度随冷启动进度与休跑间隔动态增大：$\sigma_{\text{prior}} = 3.2 + \max(0, 6 - N_{\text{prior}})\cdot 0.7 + \min(5.0, 0.25 \cdot \Delta t_{\text{days}})$；
- 停训超过 14 天时，对有氧/速度/耐力施加温和去训练衰减（每天 0.2%，上限 6%）；
- 卡尔曼增益：$K = \frac{\sigma_{\text{prior}}^2 \cdot \alpha_{\text{preset}}}{\sigma_{\text{prior}}^2 \cdot \alpha_{\text{preset}} + r_{\text{obs}}^2}$，更新 $\mu_{\text{new}} = \mu_{\text{prior}} + K(y_{\text{obs}} - \mu_{\text{prior}})$；
- **硬护栏**：单次变动限幅（常规 `[-1.5, +1.5]`，比赛/长越野 `[-2.0, +3.0]`）；技术越野与短冷身绝不拉低路跑总分；优质恢复/轻松跑（质量分 ≥ 75）绝不扣减路跑总分；若触发限幅，对五维做等量微移保持加权和与总分严格自洽。

### 5.5 越野五维评估与双向共享有氧底座（纯越野选手独立驱动）
技术山地越野常含大量陡坡徒步，无法直接套用平路配速 VDOT。Chasqui 采用与路跑 **1:1 对称的 5 维 + 5 维** 能力模型，并通过 **双向共享有氧发动机（`aerobic_base`）** 兼顾双栖跑者与纯越野跑者：

- **`aerobic_base`（有氧底座，35%，兼容旧字段 `road_base`）**：
  - **双栖跑者**（既有路跑也有越野）：双向融合路跑稳态有氧分与越野爬坡代谢 VAM 有氧证据（而非单向拷贝路跑分）；
  - **纯越野跑者**（0 路跑记录）：完全由越野自身爬坡心率归一化 VAM、平缓可跑段 GAP 稳态窗与同负荷心率漂移独立驱动，不因陡坡徒步配速慢而坍缩，也不会因为缺少路跑记录被卡在低分；
- **`climbing`（爬坡能力，20%）**：**心率归一化 VAM**——将 ≥ +4% 上坡段的垂直爬升速率按 `78% HRR` 基准强度归一化（高有氧效率低心率爬坡得高分，而非只奖红线硬顶）；
- **`trail_gap_efficiency`（起伏巡航，15%）**：结合有氧底座与越野同负荷漂移韧性（移除旧版不对称系数折扣，按真实 GAP/漂移独立评估）；
- **`mountain_endurance`（山地耐力，20%）**：基于 **ITRA 等强距离**（$\text{距离 km} + \text{爬升 m}/100$）、持续时长、近期周爬升量与抗漂移表现；
- **`downhill_control`（下坡控速，10%）**：基于 **下坡 VAM**（≤ −4% 下坡段垂直下降速率）、下坡均速相对平路速度的保留比、长距离离心抗衰减能力评估；单次下降不足 80 m（如纯 VK 爬坡赛）自动跳过更新（$r=\infty$），绝不误扣。

非越野日保持越野专项四维稳定不衰减，优质越野恢复跑同样享有与路跑对等的 `trail_delta ≥ 0` 保护；双方对称输出 `road_confidence` 与 `trail_confidence`（按近 90 天各自有效样本数 `≥4 high / ≥2 medium / <2 low`）。

### 5.6 两层解耦的生理底层与双轨完赛预测（`physiology.py` · 默认 `v2.4+`）

为避免在 0–100 综合分逻辑中闭门硬调经验系数，Chasqui 将纯运动生理完赛推算抽离为可插拔的 **Layer 1 生理底层**（`src/chasqui/ai/physiology.py`），并在 `local_algo.py` 中通过 `PHYSIOLOGY_VARIANTS` 统一注册与调度。

#### 当前默认引擎：`v2.4+` 混合最优引擎

在三套公开数据集（Vickers 2016、CMU TRAP ITRA 2018、UCSD FitRec）严格留出验证后，当前默认启用 **`v2.4+`**（`DEFAULT_PHYSIOLOGY_VARIANT = "v2.4+"`）：

1. **90 天 Critical Speed（`CS / D'`）生理锚点融合**：
   - 先从更新后的 `aerobic_efficiency`（55%）与 `speed`（45%）反查生理跑力 `base_vdot`；
   - 当近 90 天可穿戴 MMP 包络成功拟合高置信度临界速度（$R^2 \ge 0.96$）时，以 `eff_vdot = 0.75 * base_vdot + 0.25 * cs_vdot` 融合有氧锚点（同时强化速度维保底），在日常轻松跑占比高的真实设备序列上显著消除稳态心率估测的轻微保守偏差。
2. **路跑分距混合集成（`predict_road_hybrid_v24_plus`）**：
   - **短中距（5K / 10K / 半马）**：`55% v2.0 标定 Daniels + 45% v2.2 Runalyze Shape`（兼得 VDOT 自适应目标跑量，且规避纯 Emig 对数模型在 `10K→HM` 偏保守的问题）；
   - **全马（42.195 km）**：`30% v2.0 + 30% v2.2 Runalyze Shape + 25% v2.1 Emig-Peltonen + 15% v2.3 Vickers-Smyth`（综合各模型在低跑量 `<40 km/w`、严肃跑者 `40–80+ km/w` 与 3:15–4:45 全成绩段的优势）；
   - **校准区间半宽**：路跑基准半宽 `5K ±2.4% / 10K ±3.0% / 半马 ±4.2% / 全马 ±5.5%`，再按 `consistency` 动态缩放 `0.82–1.18×`（留出集实际命中率约 54%–65%）。
3. **越野超马混合集成（`predict_trail_hybrid_v24_plus`）**：
   - 按 ITRA 常见等强规格输出 4 档完赛区间：**`20K/+1000m`（30 km-eq）**、**`30K/+1500m`（45 km-eq）**、**`50K/+2500m`（75 km-eq）**、**`100K/+5000m`（150 km-eq）**；
   - 采用 **`55% v2.3 TRAP 两段式超马曲线 + 45% v2.1 Emig-ITRA 对数衰减`**，既刻画白天亚超马（≤75 km-eq）与过夜超马（75→150 km-eq）的两段式掉速拐点，又保留随在途时长自然增长的对数耐力衰减；实测衰减倍率 `1.062x / 1.125x / 1.363x` 与 TRAP 3.2 万条真实 ITRA 中位数（`1.065x / 1.119x / 1.367x`）误差均在 `0.006x` 以内；
   - **校准区间半宽**：`20K ±8.5% / 30K ±9.5% / 50K ±11.0% / 100K ±13.0%`（留出集实际命中率约 51%–62%）。

#### 全版本生理底层实现对照（`v1.9` → `v2.4+`）

| 版本标识 | 路跑核心模型 | 越野核心模型 | 90d CS/D' | 定位与特点 |
| --- | --- | --- | :---: | --- |
| `v1.9`（历史归档） | Daniels × 线性准备度惩罚（低跑量重罚） | 42K 基准 Riegel × 固定保守乘子 | 否 | 重构前旧版，存在 `<40 km/w` 过罚、50K 偏慢与区间过窄问题 |
| `v2.0` | Daniels × 亚线性幂次惩罚（固定 70 km/w 满额） | 30 km-eq 锚点 × TRAP 实测倍率表 | 否 | 最简稳健基线，留出全马均 MAPE 5.35% |
| `v2.1` | Emig-Peltonen（*Nature Comms* 2020）对数方程 $v(t)=v_c(1-\gamma_l\ln(t/t_c))$ | 对数方程延拓 ITRA + 过夜系数 | 否 | 严肃大众跑者（40–80+ km/w）与 100K 偏差最优；`10K→HM` 略保守 |
| `v2.2` | Runalyze 风格 VDOT 自适应目标跑量 + `2/3量+1/3长` Shape | `2/3爬升+1/3最长ITRA` Climb Shape 驱动幂律 | 否 | `5K→10K/HM` 与主流 `3:15–4:00` 全马最优 |
| `v2.3` | Vickers-Smyth 速度×跑量双因素动态 Riegel + Daniels 混合 | TRAP 昼（≤75）/ 夜（75→150）两段式超马 | 否 | 越野单模型最优、`HM→FM` 自洽换算最优、低跑量/慢跑者最稳 |
| `v2.4` | 90d `CS/D'` 融合 + `v2.1/v2.2/v2.3` 全距三模型集成 | `v2.3/v2.1/v2.2` 三模型集成 | **是** | 可穿戴实测 5K/10K 误差大幅下降；`10K→HM` 略受 `v2.1` 拖累 |
| **`v2.4+`（默认）** | **90d `CS/D'` 融合 + 短中距(`v2.0/v2.2`) + 全马四模型集成** | **`v2.3` TRAP 两段(55%) + `v2.1` Emig-ITRA(45%)** | **是** | **全场景帕累托最优：路跑/越野/可穿戴三项均居前列且无短板** |

> 完整留出验证指标、按周跑量/成绩段分层表现与复现命令请查阅 [ALGORITHM_BENCHMARK_REPORT.md](ALGORITHM_BENCHMARK_REPORT.md)。

### 5.7 越野跑 ITRA 表现分预测（`0–1000`，单场 + 综合，默认 `wr_v2`）

单场与综合 ITRA 表现分统一受「设置 → AI → 越野跑 ITRA 表现分估算模型」控制（同时作用于 `local_algo` 与 AI 协同基线 `algo_anchored` / `algo_score_ai_review`），提供 3 个可选模型：

| 模型标识 | 名称 | 核心原理与定位 |
| --- | --- | --- |
| **`wr_v2`（默认推荐）** | **世界纪录基准 v2** | 锚定 World Athletics & IAU 官方平路世界纪录（5K / 10K / 半马 / 全马 / 50K / 100K / 100mi / 24h）× `0.92` 理论人类上限，零赛道参数拟合；有下降数据时采用 `0.85·D+ + 0.15·D-` 非对称爬降（环线与 `d + D+/100` 严格等价，纯爬坡/VK 修正更准）；统一作用于单场与综合指数，附带诚实的 ±8% 盲估区间 |
| `course_refit_v1` | 公开赛道拟合（Astra 对比） | 基于 CTRA 995 条中国赛道与 7 场官方赛拟合的幂律曲线（平缓百英里与短距离易低估，保留作 A/B 对照） |
| `legacy` | 旧版公式 v1（历史对照） | 早期按 UTMB 2025 最佳 5 场总榜标定 + 陡坡补偿的曲线（相对真实官方单场表现分系统性偏高约 +50–90 分，仅作历史对照） |

- **概念区分**：官方 **ITRA 积分（0–6 分，`XXS..XXL`）** 仅衡量赛道规模，严格采用 `km_effort = d_km + D+_m / 100`；**ITRA 表现分（PI，`0–1000`）** 衡量跑者竞技水平，Chasqui 定位为「预估等效 ITRA 表现分」。
- **默认基准耗时曲线 $T_{1000}(d, D^+, D^-)$（`wr_v2`，[physiology.py](../src/chasqui/ai/physiology.py)）**：
  - 有效等强距离：无下降数据时 $E = d + D^+/100$；有下降数据时 $E = d + (0.85 D^+ + 0.15 D^-)/100$（环线 $D^- \approx D^+$ 时恒等，纯爬坡 VK 不再高估参考时间）；
  - 平路世界纪录曲线 $\text{WR}_{\text{flat}}(E)$：在 8 个官方世界纪录节点（`5K 12:35`、`10K 26:11`、`半马 57:30`、`全马 2:00:35`、`50K 2:38:43`、`100K 6:05:35`、`100mi 10:51:39`、`24h 319.614 km`）间做对数-对数配速插值；
  - 理论人类上限：$T_{1000} = 0.92 \times \text{WR}_{\text{flat}}(E)$（对应 ITRA 理论 1000 分比现实世界纪录快约 8% 的定义）；
  - 单场实测分：$\text{PI}_{\text{realized}} = \text{clamp}(\text{round}(1000 \cdot T_{1000} / T_{\text{run}}), 50, 1000)$（$\alpha = 1.00$），同时输出盲估不确定度区间 `range_low..range_high`（半宽 `max(25, round(0.08 * realized))`，用于诚实反映 ITRA 赛后基于完赛人群拟合的技术/天气修正系数 $K_c$ 与手表 GPS/官方 GPX 的测量差异）。
- **单场边界规则（`predict_single_itra_score`）**：
  - 门槛：仅对 `trail_run` 且 `distance_m >= 5000`、`km_effort >= 8.0` 产出；
  - 耗时口径：正式越野赛（`trail_race`）或非比赛停表占比 `≤ 15%` 用 `elapsed_duration_s`；非比赛停表 `> 15%` 或无总耗时时自动切用 `moving_duration_s`（对应手表 `total_timer_time`，排除手动暂停及自动暂停）并标注 `duration_basis`；
  - 双数字显示：非比赛且 `45% ≤ HRR < 82%` 时，额外给出按可持续心率余量折算的 `potential_score`（同等全力推算分），高强度/比赛只显实测分。
- **综合表现分自适应融合（`predict_overall_itra_index`）**：
  - 将 `v2.4+` 的 `20K/30K/50K/100K` 中位完赛时间代入**同一生效模型**（`score_model`）的 `itra_score_from_time()` 得到 `category_scores` 与 `model_score`（与单场口径及完赛时间预测 100% 数学自洽）；
  - 从 `engine.py` 注入的近 36 个月（1,095 天）历史越野 `trail_history_36m`（含 `elevation_loss_m`）中选最佳 5 场，叠加时间衰减（`1.00 / 0.85 / 0.70`）与名次权重（`[5,4,3,2,1]`）得到 `history_best5_score`；
  - 按有效高强度样本数平滑融合：`0` 场 → `model_only`（`±45`），`1–4` 场 → `hybrid`（`±30–39`），`≥5` 场 → `race_anchored`（`70%` 历史 + `30%` 当前模型，含上行保护，`±25`）。
- 完整评测报告与对照见 [benchmarks/reports/itra_benchmark_report.md](../benchmarks/reports/itra_benchmark_report.md) 与 [benchmarks/reports/itra_refit_report.md](../benchmarks/reports/itra_refit_report.md)。

---

## 6. AI 协同与护栏约束（`engine.py`）

- **`algo_anchored`（默认）**：先由 `local_algo` 产出完整生理基线注入 Prompt，允许大模型结合伤病备注、天气、课表语境微调，但 `guard()` 强制限制：单次能力偏离 ≤ ±8.0、质量分偏离 ≤ ±12.0、冷启动总分偏离 ≤ ±8.0、增量变动偏离 ≤ ±2.0；**ITRA 单场与综合表现分由本地生理引擎强锚定直接注入**，避免大模型自由编造数值。
- **`algo_score_ai_review`**：数值分数与完赛预测 100% 锁定 `local_algo`，大模型仅输出 `ai_review`。
- **`pure_ai`**：大模型自主评分，仍受变动限幅、**路跑五维与越野五维双向加权自洽**（按生效预设权重校验，误差均 ≤ 2.5）、**路跑与越野对称恢复跑保护**（优质低强度恢复跑不扣减路跑/越野总分）以及对称置信度规则约束。

---

## 7. 已知边界与后续演进方向

以下方向在架构上已预留数据入口，计划在后续版本按需迭代：
1. **课表目标偏差与相对个人质量分**：解析 `workout_step` 具体配速/心率目标上下限及佳明 PacePro 目标（`msg 310`），叠加同类型近 $N$ 次历史 z-score，使质量分同时体现“相对计划”与“相对个人常态”。
2. **90 天 CP/W′ 自研阈值功率**：已对配速/GAP 侧上线 90 天 Critical Speed（`CS/D'`）；后续可复用同一双曲线框架对 `mmp_power_w` 拟合有界临界功率（CP），自动识别并替代手表滞后的 FTP。
3. **个人 ECOR 纵向经济性趋势**：对比本人同配速段历史 `running_ecor_j_kg_m`（J/kg/m），把能耗经济性纳入 `running_economy` 维度。
4. **长距离疲劳后 MMP 耐久性**：统计累计做功后半程 MMP 相对新鲜状态 MMP 的保留率，细化长距离耐力评估。
5. **HRV / DFA-α1 有氧阈值追踪**：在用户手表开启 RR 间期（`hrv` 消息）记录后，通过 DFA-α1 ≈ 0.75 在日常轻松跑中无感追踪第一通气阈值（VT1）。

---

## 8. 参考文献

- Daniels J., Gilbert J. *Oxygen Power: Performance Tables for Distance Runners*. 1979 / *Daniels' Running Formula*, 3rd ed., 2014.
- Swain D.P., Leutholtz B.C. *Heart rate reserve is equivalent to %VO2 reserve, not to %VO2max*. MSSE, 1997; Cunha F.A. et al. *Sports Med*, 2011.
- Firstbeat Technologies. *Automated Fitness Level (VO2max) Estimation with Heart Rate and Speed Data* (White Paper).
- Strava Engineering. *An Improved Grade Adjusted Pace (GAP) Model*, 2017.
- Emig T., Peltonen J. *Human running performance from real-world big data*. Nature Communications, 2020.
- Runalyze. *Effective VO2max & Marathon Shape Methodology*. Runalyze Documentation.
- Fogarty R. et al. (CMU TRAP). *Trail Running Analytics Platform — ITRA & UTMB 2018 Dataset*.
- Ni J., Muhlstein L., McAuley J. *Modeling Heart Rate and Activity Data for Personalized Fitness Recommendation (FitRec / EndoMondo)*. WWW, 2019.
- Smyth B., Muniz-Pumares D. *Calculation of Critical Speed from Raw Training Data in Recreational Marathon Runners*. MSSE, 2020.
- Vickers A.J., Vertosick E.A. *An empirical study of race times in recreational endurance runners*. BMC Sports Sci Med Rehabil, 2016.
- Maunder E. et al. *The importance of 'durability' in the physiological profiling of endurance athletes*. Sports Med, 2021; Jones A.M. *J Physiol*, 2024.
- Banister E.W. *Modeling elite athletic performance*, 1991; Foster C. *Monitoring training in athletes with reference to overtraining syndrome*. MSSE, 1998.
- Impellizzeri F.M. et al. *Acute:Chronic Workload Ratio: Conceptual Issues and Fundamental Pitfalls*. IJSPP, 2020.
- Seiler S. *What is best practice for training intensity and duration distribution in endurance athletes?* IJSPP, 2010.
- Heiderscheit B.C. et al. (2011) & Moore I.S. *Is There an Economical Running Technique?* Sports Med, 2016.
