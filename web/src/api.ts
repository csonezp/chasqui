import { useQuery } from "@tanstack/react-query";

export const prefix = "/api/v1";

let authRequiredHandler: (() => void) | null = null;

export function setAuthRequiredHandler(handler: (() => void) | null) {
  authRequiredHandler = handler;
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export async function apiWithMeta<T>(
  path: string,
  method = "GET",
  body?: unknown
): Promise<{ data: T; totalCount: number | null }> {
  const isFile = body instanceof File;
  const response = await fetch(prefix + path, {
    method,
    headers:
      body === undefined
        ? {}
        : { "Content-Type": isFile ? "application/zip" : "application/json" },
    body: body === undefined ? undefined : isFile ? body : JSON.stringify(body),
  });
  let payload: Record<string, unknown> = {};
  try {
    payload = (await response.json()) as Record<string, unknown>;
  } catch {
    payload = {};
  }
  if (response.status === 401 && !path.startsWith("/auth/")) {
    authRequiredHandler?.();
  }
  if (!response.ok) {
    throw new ApiError(
      typeof payload.detail === "string" ? payload.detail : `请求失败 (${response.status})`,
      response.status
    );
  }
  const totalHeader = response.headers.get("X-Total-Count");
  const parsedTotal = totalHeader != null ? Number(totalHeader) : null;
  return {
    data: payload as T,
    totalCount: parsedTotal != null && Number.isFinite(parsedTotal) ? parsedTotal : null,
  };
}

export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const { data } = await apiWithMeta<T>(path, method, body);
  return data;
}

export function uploadZipFile(
  file: File,
  onProgress?: (loaded: number, total: number) => void,
  dates: URLSearchParams = new URLSearchParams()
): Promise<{ task_id: string; joined?: boolean }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const query = dates.toString();
    xhr.open("POST", prefix + "/imports/zip" + (query ? "?" + query : ""));
    xhr.setRequestHeader("Content-Type", "application/zip");
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && onProgress) {
        onProgress(ev.loaded, ev.total);
      }
    };
    xhr.onload = () => {
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(xhr.responseText || "{}") as Record<string, unknown>;
      } catch {
        data = {};
      }
      if (xhr.status === 401) {
        authRequiredHandler?.();
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data as { task_id: string; joined?: boolean });
      } else {
        reject(
          new Error(
            typeof data.detail === "string" ? data.detail : `上传失败 (${xhr.status})`
          )
        );
      }
    };
    xhr.onerror = () => reject(new Error("网络连接异常，上传中断"));
    xhr.onabort = () => reject(new Error("上传已取消"));
    xhr.send(file);
  });
}

export interface BackupCounts {
  activities: number;
  evaluations: number;
  scoring_runs: number;
  periodic_reports: number;
  raw_fit_files: number;
  raw_json_files: number;
  parsed_series_files: number;
  total_bytes?: number;
}

export interface BackupExportResult {
  token: string;
  filename: string;
  size_bytes: number;
  created_at: string;
  includes_credentials: boolean;
  counts: BackupCounts;
  download_url: string;
}

export interface BackupStagedPreview {
  token: string;
  created_at: string | null;
  app_version: string | null;
  schema_version: number | null;
  includes_credentials: boolean;
  size_bytes: number;
  uncompressed_bytes: number;
  counts: BackupCounts;
  current_counts: BackupCounts;
}

export interface BackupRestoreResult {
  ok: boolean;
  counts: BackupCounts;
  restored_credentials: boolean;
  preserved_web_auth: boolean;
}

export function uploadBackupFile(
  file: File,
  onProgress?: (loaded: number, total: number) => void
): Promise<BackupStagedPreview> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", prefix + "/backup/upload");
    xhr.setRequestHeader("Content-Type", "application/zip");
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && onProgress) {
        onProgress(ev.loaded, ev.total);
      }
    };
    xhr.onload = () => {
      let data: Record<string, unknown> = {};
      try {
        data = JSON.parse(xhr.responseText || "{}") as Record<string, unknown>;
      } catch {
        data = {};
      }
      if (xhr.status === 401) {
        authRequiredHandler?.();
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data as unknown as BackupStagedPreview);
      } else {
        reject(
          new Error(
            typeof data.detail === "string" ? data.detail : `上传失败 (${xhr.status})`
          )
        );
      }
    };
    xhr.onerror = () => reject(new Error("网络连接异常，迁移包上传中断"));
    xhr.onabort = () => reject(new Error("迁移包上传已取消"));
    xhr.send(file);
  });
}

export function useData<T>(path: string, poll = 0, enabled = true) {
  return useQuery({
    queryKey: [path],
    queryFn: () => api<T>(path),
    refetchInterval: poll || false,
    enabled,
  });
}

export function usePagedData<T>(path: string, poll = 0, enabled = true) {
  return useQuery({
    queryKey: ["paged", path],
    queryFn: () => apiWithMeta<T>(path),
    refetchInterval: poll || false,
    enabled,
  });
}

export type Command = (
  message: string,
  work: () => Promise<unknown>
) => Promise<boolean>;

// --- Core & Phase 2 Data Contracts ---

export interface AuthSession {
  enabled: boolean;
  authenticated: boolean;
}

export type DisciplineProfile = "dual" | "road_only" | "trail_only";

export interface RoadFiveDimensions {
  endurance: number;
  speed: number;
  aerobic_efficiency: number;
  running_economy: number;
  consistency: number;
}

export interface EstimatedRaceTimes {
  "5k": string;
  "10k": string;
  half_marathon: string;
  marathon: string;
}

export interface EstimatedTrailTimes {
  "20k": string;
  "30k": string;
  "50k": string;
  "100k": string;
}

export interface TrailBreakdown {
  aerobic_base: number;
  climbing: number;
  trail_gap_efficiency: number;
  mountain_endurance: number;
  downhill_control: number;
  road_base?: number;
}

export function normalizeTrailBreakdown(
  tb?: Partial<TrailBreakdown> | null
): TrailBreakdown | null {
  if (!tb) return null;
  const aerobic = Number(tb.aerobic_base ?? tb.road_base ?? 0);
  const climbing = Number(tb.climbing ?? aerobic);
  const gap = Number(tb.trail_gap_efficiency ?? aerobic);
  const mountain = Number(tb.mountain_endurance ?? aerobic);
  const downhill = Number(
    tb.downhill_control ?? Math.round((gap * 0.65 + climbing * 0.35) * 10) / 10
  );
  return {
    aerobic_base: aerobic,
    climbing,
    trail_gap_efficiency: gap,
    mountain_endurance: mountain,
    downhill_control: downhill,
  };
}

export type ItraScoreModel = "wr_v2" | "course_refit_v1" | "legacy";

export const ITRA_SCORE_MODELS: {
  value: ItraScoreModel;
  label: string;
  short: string;
  desc: string;
}[] = [
  {
    value: "wr_v2",
    label: "世界纪录基准 v2（默认推荐）",
    short: "WR 基准 v2",
    desc: "基于平路世界纪录基准与 85/15 上下坡折算构建，覆盖 5–300+ km 全距离，同时用于单场与综合 ITRA 预估。",
  },
  {
    value: "course_refit_v1",
    label: "公开赛道拟合（对比模型）",
    short: "赛道拟合",
    desc: "基于 995 条公开赛道档案与官方赛事拟合的经验曲线（长距离平缓赛道与短距离易偏低，供对照参考）。",
  },
  {
    value: "legacy",
    label: "旧版公式 v1（历史对照）",
    short: "旧版 v1",
    desc: "早期标定曲线，相对官方单场表现分通常偏高约 50–90 分，仅作历史对照。",
  },
];

export const ITRA_METHOD_SHORT_LABELS: Record<string, string> = {
  wr_v2: "WR 基准 v2",
  course_refit_v1: "赛道拟合",
  legacy: "旧版 v1",
};

export interface SingleItraScore {
  estimate_method?: ItraScoreModel | null;
  realized_score: number;
  range_low?: number | null;
  range_high?: number | null;
  potential_score?: number | null;
  km_effort: number;
  category: "XXS" | "XS" | "S" | "M" | "L" | "XL" | "XXL" | string;
  itra_points: number;
  duration_basis: "elapsed" | "moving" | string;
}

export interface OverallItraIndex {
  estimate_method?: ItraScoreModel | null;
  score: number;
  range_low: number;
  range_high: number;
  tier_label_zh: string;
  model_score: number;
  history_best5_score?: number | null;
  sample_count_36m: number;
  source: "model_only" | "hybrid" | "race_anchored" | string;
  category_scores: Record<string, number>;
}

export const ITRA_SOURCE_LABELS: Record<string, string> = {
  model_only: "模型推算（待比赛实测锚定）",
  hybrid: "模型与近36月历史融合",
  race_anchored: "近36月最佳5场实测锚定",
};

export interface Overall {
  road_ability_score: number;
  road_delta?: number;
  road_confidence?: "high" | "medium" | "low" | string;
  road_five_dimensions?: RoadFiveDimensions;
  estimated_race_times?: EstimatedRaceTimes;
  trail_ability_score: number;
  trail_delta?: number;
  trail_confidence: "high" | "medium" | "low" | string;
  trail_breakdown?: TrailBreakdown;
  estimated_trail_times?: EstimatedTrailTimes;
  itra_index?: OverallItraIndex | null;
  update_reasoning?: string;
}

export interface Auth {
  mode: "personal_api" | "password" | "none" | string;
  invalid: boolean;
  cooldown_until: number;
  last_auth: string | null;
  api_key?: string;
}

export interface BaselineReport {
  headline: string;
  summary: string;
  recommendations: string[];
}

export interface Boot {
  health?: {
    status: string;
    database: string;
    version: string;
    free_bytes: number;
  };
  garmin: Auth;
  provider: ProviderName;
  collaboration_mode?: CollaborationMode;
  local_algo_model?: string;
  auth_enabled?: boolean;
  feishu_ws: string;
  last_sync: string | null;
  activity_count: number;
  discipline_profile?: DisciplineProfile;
  road_activity_count?: number;
  trail_activity_count?: number;
  latest: Overall | null;
  baseline: BaselineReport | null;
}

export function formatActiveEngineLabel(boot?: Boot): string {
  if (!boot) return "—";
  const mode =
    boot.collaboration_mode ?? (boot.provider === "local_algo" ? "local_only" : "algo_anchored");
  if (mode === "local_only" || boot.provider === "local_algo") {
    return "纯本地算法";
  }
  const aiLabel = PROVIDER_META[boot.provider]?.label ?? boot.provider;
  if (mode === "algo_score_ai_review") {
    return `算法定分 · ${aiLabel}`;
  }
  return `算法为主 · ${aiLabel}`;
}

export interface EvolutionPoint {
  activity_id: string;
  date: string;
  title: string;
  run_subtype: string;
  road_ability_score: number;
  trail_ability_score: number;
  single_ability_score: number | null;
  single_quality_score: number | null;
}

export interface CompareEvolutionPoint {
  activity_id: string;
  date: string;
  road_ability_score: number;
  trail_ability_score: number;
}

export interface PublishedRunSummary {
  scoring_run_id: string;
  run_mode: string;
  published_at: string;
  ai_provider: string;
  ai_model: string;
  item_count: number;
}

export interface VolumeBucket {
  start?: string;
  label: string;
  distance_km: number;
  road_distance_km?: number;
  trail_distance_km?: number;
  elevation_gain_m: number;
  run_count: number;
  road_run_count?: number;
  trail_run_count?: number;
  duration_h: number;
}

export interface LoadPoint {
  activity_id: string;
  date: string;
  title: string;
  atl: number;
  ctl: number;
  tsb: number;
  training_load: number;
}

export interface CurrentLoad extends LoadPoint {
  acwr: number | null;
  status: "fresh" | "optimal" | "fatigued" | "overreaching" | "neutral" | string;
  status_label_zh: string;
}

export interface GoalPrediction {
  type: "road" | "trail" | string;
  distance_km: number;
  elevation_m: number;
  km_effort: number;
  estimated_range: string;
  mid_seconds: number;
  low_seconds: number;
  high_seconds: number;
  avg_pace_s_per_km: number;
  avg_pace_fmt: string;
  confidence: "high" | "medium" | "low" | string;
  readiness_pct: number;
  readiness_level: "high" | "moderate" | "low" | string;
  readiness_note: string;
  target_seconds: number | null;
  target_formatted: string | null;
  target_delta_s: number | null;
  target_status: "achievable" | "on_track" | "stretch" | "challenging" | "ambitious" | null;
  target_status_label_zh: string | null;
  target_gap_label_zh: string | null;
  itra_category: string | null;
  itra_points: number | null;
  expected_itra_score: number | null;
}

export interface GoalPredictResponse {
  has_ability: boolean;
  predictions: (GoalPrediction | null)[];
}

export interface DashboardGoal extends Goal {
  days_to_race: number | null;
  prediction?: GoalPrediction | null;
}

export interface DashboardOverview {
  range: "3m" | "6m" | "1y" | "all";
  activity_count: number;
  discipline_profile?: DisciplineProfile;
  road_activity_count?: number;
  trail_activity_count?: number;
  latest_subtype?: string | null;
  latest: Overall | null;
  road_30d_delta: number | null;
  trail_30d_delta: number | null;
  radar_30d_ago: RoadFiveDimensions | null;
  trail_radar_30d_ago?: TrailBreakdown | null;
  radar_30d_date: string | null;
  road_90d_runs?: number;
  road_90d_km?: number;
  trail_90d_climb_m: number;
  trail_90d_runs: number;
  trail_90d_km?: number;
  evolution: EvolutionPoint[];
  compare_evolution: CompareEvolutionPoint[];
  published_runs: PublishedRunSummary[];
  weekly_volume: VolumeBucket[];
  monthly_volume: VolumeBucket[];
  load_curve: LoadPoint[];
  current_load: CurrentLoad | null;
  goals: DashboardGoal[];
  recent_activities: ActivitySummary[];
}

export interface ActivitySeries {
  activity_id: string;
  run_subtype: string;
  mode: "overview" | "range";
  precision: "raw_1s" | "downsampled_window" | "downsampled_legacy" | string;
  point_count: number;
  total_duration_s: number;
  hr_zone_bounds: number[];
  t: number[];
  dist_m: (number | null)[];
  pace_s_km: (number | null)[];
  gap_s_km: (number | null)[];
  hr: (number | null)[];
  hr_masked: number[];
  spm: (number | null)[];
  alt: (number | null)[];
  grade: (number | null)[];
  power: (number | null)[];
  phase: string[];
}

export interface TrackPoint {
  t: number;
  dist: number | null;
  lat: number;
  lon: number;
  pace: number | null;
  hr: number | null;
  power: number | null;
  alt: number | null;
}

export interface KmMarker {
  km: number;
  lat: number;
  lon: number;
  pace: number | null;
  t: number;
}

export interface ActivityTrack {
  activity_id: string;
  has_gps: boolean;
  track: TrackPoint[];
  km_markers: KmMarker[];
}

export interface CascadePreview {
  activity_id: string;
  affected_count: number;
  from_date: string | null;
  to_date: string | null;
}

export interface ProfileReferenceSync {
  source: string;
  from_date: string;
  max_hr: number | null;
  rest_hr: number | null;
  threshold_hr: number | null;
  zones: number[];
  ftp_w: number | null;
}

export interface PeriodicReportSummary {
  report_id: string;
  report_type: "weekly" | "monthly" | "baseline" | string;
  period_key: string;
  revision: number;
  period_start: string;
  period_end: string;
  is_partial: boolean;
  status: "ready" | "stats_ready" | "interpretation_failed" | string;
  ai_provider: string;
  ai_model: string;
  headline: string;
  total_distance_km?: number | null;
  total_elevation_gain_m?: number | null;
  run_count?: number | null;
  hr_coverage_ratio?: number | null;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface PeriodicReportStats {
  report_type: string;
  period_key: string;
  period_start: string;
  period_end: string;
  is_partial: boolean;
  as_of: string;
  run_count: number;
  scored_count: number;
  total_distance_km: number;
  prev_period_distance_km: number;
  volume_change_pct: number | null;
  total_duration_s: number;
  total_elevation_gain_m: number;
  discipline_profile?: DisciplineProfile;
  subtype_breakdown: Record<
    string,
    { count: number; distance_km: number; elevation_gain_m?: number; duration_s?: number }
  >;
  hr_zones_s: number[] | null;
  hr_zones_pct: number[] | null;
  hr_coverage_ratio: number;
  seiler_80_20: { low_pct: number; mid_pct: number; high_pct: number } | null;
  avg_ef: number | null;
  avg_decoupling_pct: number | null;
  road_delta: number | null;
  trail_delta: number | null;
  load_end: { atl: number; ctl: number; tsb: number; acwr: number | null } | null;
  key_runs: {
    activity_id: string;
    date: string;
    title: string;
    run_subtype: string;
    distance_km: number;
    elevation_gain_m: number;
    ability_score: number | null;
    quality_score: number | null;
    headline: string;
  }[];
  upcoming_goals: DashboardGoal[];
}

export interface PeriodicReportRevision {
  report_id: string;
  revision: number;
  status: string;
  ai_provider: string;
  ai_model: string;
  created_at: string;
}

export interface PeriodicReportDetail extends PeriodicReportSummary {
  summary_metrics: PeriodicReportStats | null;
  content_markdown: string;
  structured: {
    headline?: string;
    summary?: string;
    highlights?: string[];
    fatigue_and_risk?: string;
    next_period_focus?: string[];
    recommendations?: string[];
    markdown_body?: string;
  } | null;
  revisions: PeriodicReportRevision[];
}

export interface Task {
  task_id: string;
  task_type: string;
  scoring_run_id?: string | null;
  status: string;
  processed_items: number;
  total_items: number;
  failed_items: number;
  skipped_items: number;
  checkpoint_activity_id?: string | null;
  current_stage: string;
  current_message: string;
  created_at?: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface NotificationItem {
  id: number;
  status: string;
  card_type: string;
  activity_id?: string | null;
  attempt_count?: number;
  last_error: string | null;
  created_at?: string;
  sent_at?: string | null;
}

export const aiProviders = [
  "antigravity",
  "traecli",
  "codex",
  "llm_api",
] as const;
export type AiProviderName = (typeof aiProviders)[number];

export const providers = [
  "antigravity",
  "traecli",
  "codex",
  "llm_api",
  "local_algo",
] as const;
export type ProviderName = (typeof providers)[number];

export type CollaborationMode = "algo_anchored" | "algo_score_ai_review" | "local_only";

export const COLLABORATION_MODES: {
  value: CollaborationMode;
  title: string;
  badge: string;
  desc: string;
}[] = [
  {
    value: "algo_anchored",
    title: "本地算法为主 + AI 修正评价",
    badge: "默认推荐",
    desc: "本地运动生理算法先秒级出分并展示初版复盘，随后在后台由 AI 结合训练背景撰写私教评语，并在合理范围内微调分数。",
  },
  {
    value: "algo_score_ai_review",
    title: "纯本地打分 + AI 评语",
    badge: "分数稳定 · 省额度",
    desc: "所有能力分、五维曲线与完赛预测完全由本地算法锁定；后台仅由 AI 补充更有针对性的私教评语与建议。",
  },
  {
    value: "local_only",
    title: "纯本地算法",
    badge: "离线零消耗",
    desc: "完全由本地运动生理算法即时产出分数与复盘，无需联网或外部 AI，即时完成。",
  },
];

export const SCORING_VERSION_LABELS: Record<string, string> = {
  "1.0+algo_anchored": "算法+AI修正",
  "1.0+algo_score_ai_review": "算法定分+AI评语",
  "1.0+local_algo": "本地算法",
  "1.0+local_only": "纯本地算法",
  "1.0+pure_ai": "纯AI自主（历史）",
};

export const LOCAL_ALGO_PRESETS = [
  {
    value: "balanced_v1",
    label: "综合标准模型（默认）",
    desc: "路跑与越野双五维平等建模（路跑 25/25/25/10/15，越野 35/20/15/20/10），均衡适配双栖与专项跑者",
  },
  {
    value: "endurance_focus",
    label: "马拉松耐力导向",
    desc: "提高耐力、山地长距离耐力与抗解耦权重，适合半马/全马及长距离耐力备赛",
  },
  {
    value: "speed_focus",
    label: "速度与阈值导向",
    desc: "强化阈值配速、起伏巡航效率与功率强度系数权重，适合 5K/10K 提速及快速短越野",
  },
  {
    value: "trail_focus",
    label: "越野与爬升导向",
    desc: "提高爬坡 VAM、山地耐力与下坡控速专项占比，适合百公里/山地越野训练周期",
  },
] as const;

export type ReasoningEffort =
  | ""
  | "none"
  | "minimal"
  | "low"
  | "medium"
  | "high"
  | "xhigh"
  | "max"
  | "ultra";

export const REASONING_EFFORT_META: Record<
  ReasoningEffort,
  { label: string; short: string; desc: string }
> = {
  "": { label: "默认", short: "默认", desc: "沿用 CLI 或所选模型的默认思考深度" },
  none: { label: "关闭 (none)", short: "关闭", desc: "关闭显式推理链，响应最快、Token 消耗最低" },
  minimal: { label: "极简 (minimal)", short: "极简", desc: "极轻量推理，适合简单总结与极速返回" },
  low: { label: "低 (low)", short: "低", desc: "轻量思考，响应快，适合常规单次轻松跑复盘" },
  medium: { label: "中 (medium)", short: "中", desc: "平衡速度与推理深度，日常训练评估推荐" },
  high: { label: "高 (high)", short: "高", desc: "深度推理分析，适合间歇课表、比赛复盘与周月报" },
  xhigh: { label: "超高 (xhigh)", short: "超高", desc: "更强多步推演能力，耗时较长，适合疑难复盘" },
  max: { label: "最大 (max)", short: "最大", desc: "开启模型最高推理档位，追求极致分析深度" },
  ultra: { label: "极致 (ultra)", short: "极致", desc: "最高强度思考（仅部分模型支持）" },
};

export const PROVIDER_DEFAULT_EFFORTS: Record<ProviderName, ReasoningEffort[]> = {
  antigravity: ["low", "medium", "high", "xhigh", "max"],
  traecli: ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
  codex: ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"],
  llm_api: ["none", "minimal", "low", "medium", "high", "xhigh"],
  local_algo: [],
};

export interface ProviderModelOption {
  id: string;
  label: string;
  description?: string | null;
  context_window?: number | null;
  default_effort?: ReasoningEffort | null;
  efforts: ReasoningEffort[];
  effort_descriptions?: Record<string, string>;
}

export interface ProviderCapabilities {
  provider: ProviderName;
  available: boolean;
  source: "cli" | "local_catalog" | "http_api" | "builtin" | "manual" | "unavailable" | string;
  cached: boolean;
  fetched_at: string;
  error?: string | null;
  default_model?: string | null;
  default_effort?: ReasoningEffort | null;
  supports_reasoning_effort: boolean;
  efforts: ReasoningEffort[];
  profiles: string[];
  models: ProviderModelOption[];
}

export interface ProviderConfig {
  model: string;
  reasoning_effort: ReasoningEffort;
  base_url: string;
  api_key: string;
  executable: string;
  profile: string;
  temperature: number;
  timeout_s: number;
  cooldown_s: number;
  retries: number;
  extra_args: string[];
}

export interface ProviderProbe {
  provider: ProviderName;
  available: boolean;
  isolation?: string;
  executable: string | null;
  tested: boolean;
  tested_at?: string | null;
  latency_s: number | null;
}

export interface Goal {
  name: string;
  date: string;
  type: string;
  distance_km: number;
  elevation_m: number;
  target: string;
}

export interface Settings {
  profile: {
    max_hr: number;
    rest_hr: number;
    threshold_hr: number | null;
    threshold_pace: number | null;
    zones: number[];
    share_profile: boolean;
    notes: string;
    goals: Goal[];
  };
  ai: {
    active: ProviderName;
    report_provider: ProviderName | null;
    collaboration_mode: CollaborationMode;
    itra_score_model?: ItraScoreModel;
    providers: Record<ProviderName, ProviderConfig>;
    coach: string;
    prompt: string;
  };
  feishu: {
    mode: "off" | "webhook" | "app_bot" | string;
    webhook: string;
    signing_secret: string;
    app_id: string;
    app_secret: string;
    open_id: string;
    ws_enabled: boolean;
    allowlist: string[];
    cooldown_s: number;
    dashboard_url: string;
    weekly_report_enabled: boolean;
    weekly_report_day: "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";
    weekly_report_time: string;
    monthly_report_enabled: boolean;
    monthly_report_day: number;
    monthly_report_time: string;
  };
  sync: {
    enabled: boolean;
    interval_minutes: number;
    lookback_days: number;
    timezone: string;
    quiet_start: string;
    quiet_end: string;
    min_distance_m: number;
    min_duration_s: number;
    notify_changed: boolean;
  };
}

export interface ActivitySummary {
  activity_id: string;
  title: string;
  start_time_local: string;
  run_subtype: string;
  calibrated_distance_m: number;
  moving_duration_s: number;
  elevation_gain_m: number | null;
  data_quality_grade: string;
  conflict_flag?: number;
  status: string;
  single_ability_score: number | null;
  single_quality_score: number | null;
  itra_realized_score?: number | null;
  headline?: string | null;
  run_type_label_zh?: string | null;
}

export interface CalibrationStep {
  step: string;
  version?: string;
  applied: boolean;
  affected_ratio?: number;
  detail: string;
  before?: unknown;
  after?: unknown;
}

export interface SplitItem {
  km: number;
  distance_m: number;
  time_s: number;
  pace_s_km: number;
  avg_gap_s_km?: number | null;
  avg_hr: number | null;
  avg_cadence?: number | null;
  elevation_gain_m?: number | null;
  elevation_loss_m?: number | null;
  avg_power_w?: number | null;
  is_partial?: boolean;
}

export interface SegmentItem {
  group: string | number;
  type: string;
  start_s: number;
  duration_s: number;
}

export interface ActivityMetrics {
  avg_pace_s_per_km: number | null;
  avg_gap_s_per_km: number | null;
  avg_hr: number | null;
  max_hr: number | null;
  hr_reserve_pct: number | null;
  hr_zones_s: number[] | null;
  efficiency_factor: number | null;
  aerobic_decoupling_pct: number | null;
  avg_cadence: number | null;
  cadence_cv: number | null;
  pace_cv?: number | null;
  split_ratio?: number | null;
  avg_stride_length_m: number | null;
  gct_ms: number | null;
  vertical_oscillation_cm: number | null;
  vertical_ratio_pct: number | null;
  elevation_gain_m: number | null;
  elevation_loss_m: number | null;
  climbing_vam_m_per_h: number | null;
  descending_vam_m_per_h?: number | null;
  climb_density_m_km: number | null;
  descent_density_m_km?: number | null;
  itra_eq_km?: number | null;
  late_fade_pct: number | null;
  estimated_vdot: number | null;
  submax_vdot?: number | null;
  effective_vdot?: number | null;
  reference_anchor: number | null;
  training_load: number | null;
  banister_trimp?: number | null;
  avg_power_w?: number | null;
  normalized_power_w?: number | null;
  max_power_w?: number | null;
  ftp_w?: number | null;
  intensity_factor?: number | null;
  variability_index?: number | null;
  power_ef?: number | null;
  power_w_per_kg?: number | null;
  running_ecor_j_kg_m?: number | null;
  rtss?: number | null;
  avg_respiration_rate?: number | null;
  max_respiration_rate?: number | null;
  aerobic_training_effect?: number | null;
  anaerobic_training_effect?: number | null;
  garmin_training_load?: number | null;
  total_calories?: number | null;
  hr_cleaned_ratio?: number | null;
  hr_source?: string | null;
  device_product?: string | null;
  device_profile?: {
    max_hr?: number;
    rest_hr?: number;
    threshold_hr?: number;
    ftp_w?: number;
    weight_kg?: number;
    hr_zone_bounds?: number[];
  } | null;
  atl_snapshot?: number | null;
  ctl_snapshot?: number | null;
  tsb_snapshot?: number | null;
  terrain_pace_s_km?: {
    downhill?: number | null;
    flat?: number | null;
    uphill?: number | null;
  };
  segments?: SegmentItem[];
  splits_version?: number;
  splits?: SplitItem[];
  missing_fields?: Record<string, string>;
  [key: string]: unknown;
}

export interface Review {
  headline: string;
  summary: string;
  highlights: string[];
  issues: string[];
  next_workout_suggestion: string;
  recovery_tip: string;
}

export interface EvaluationPayload {
  schema_version?: string;
  run_type_inferred?: string;
  run_type_label_zh?: string;
  ai_review: Review;
  single_scores: {
    ability_score: number;
    ability_score_road_equiv?: number;
    quality_score: number;
    quality_breakdown: Record<string, number>;
    itra_score?: SingleItraScore | null;
  };
  overall_scores_update: Overall;
}

export interface ScoringVersion {
  scoring_run_id: string;
  ai_provider: string;
  ai_model: string;
  scoring_version?: string;
  created_at: string;
  is_current: number;
  has_own_metrics?: boolean;
  evaluation: EvaluationPayload;
}

export interface TreadmillCalibrationSegment {
  index?: number;
  start_s?: number;
  end_s?: number;
  duration_s?: number;
  distance_m?: number;
  speed_kmh: number;
  effective_speed_kmh?: number;
}

export interface TreadmillCalibrationSummary {
  mode: "auto" | "distance_segments" | "time_segments" | string;
  method?: "auto_physio" | "auto_linear" | "distance_segments" | "time_segments" | string | null;
  active?: {
    mode?: string;
    method?: string;
    hinge_kmh?: number | null;
    slope_k?: number | null;
    base_rmse?: number | null;
    opt_rmse?: number | null;
    dist_scale?: number | null;
    speed_scale?: number | null;
    raw_stream_m?: number | null;
    distance_m?: number | null;
    segments?: TreadmillCalibrationSegment[];
  } | null;
  saved?: {
    mode: "auto" | "distance_segments" | "time_segments" | string;
    segments?: TreadmillCalibrationSegment[];
    total_distance_m?: number | null;
  } | null;
}

export interface TreadmillDetectedPlateau {
  index: number;
  start_s: number;
  end_s: number;
  duration_s: number;
  watch_speed_kmh: number;
  auto_speed_kmh: number;
  estimated_distance_m: number;
  avg_hr: number | null;
}

export interface TreadmillCalibrationInfo {
  activity_id: string;
  run_subtype: string;
  calibrated_distance_m: number;
  original_distance_m: number;
  raw_stream_distance_m: number | null;
  moving_duration_s: number;
  mode: "auto" | "distance_segments" | "time_segments" | string;
  saved_config: {
    mode: "auto" | "distance_segments" | "time_segments" | string;
    segments?: TreadmillCalibrationSegment[];
    total_distance_m?: number | null;
  };
  active_calibration: TreadmillCalibrationSummary["active"];
  auto_preview: TreadmillCalibrationSummary["active"];
  detected_plateaus: TreadmillDetectedPlateau[];
}

export interface ActivityDetail extends ActivitySummary {
  series_precision?: string;
  discipline_profile?: DisciplineProfile;
  treadmill_calibration?: TreadmillCalibrationSummary | null;
  calibration_log: CalibrationStep[];
  metrics: ActivityMetrics;
  versions: ScoringVersion[];
}

export interface Diagnostics {
  health: {
    status: string;
    database: string;
    version: string;
    free_bytes: number;
  };
  ws: string;
  storage: Record<string, number>;
  sqlite_bytes: number;
  tasks: { status: string; count: number }[];
  recent_events: { event_type: string; payload_json: string; created_at: string }[];
}

// --- Label Dictionaries ---

export const STATES: Record<string, string> = {
  queued: "已排队",
  running: "执行中",
  paused: "已暂停",
  interrupted: "已中断",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
  pending_ai: "待评分",
  ai_evaluating: "AI 评价中",
  ai_failed: "AI 评价失败",
  review_missing: "本地定稿 · 缺 AI 评语",
  ready: "已就绪",
  stats_ready: "统计就绪",
  interpretation_failed: "解读失败",
  ignored_short: "短记录",
  conflict: "身份冲突",
  error: "解析异常",
  pending: "待发送",
  sent: "已送达",
  uncertain: "超时待确认",
  sending: "发送中",
};

export const TASK_TYPE_LABELS: Record<string, string> = {
  zip: "佳明压缩包导入",
  full_sync: "历史记录同步",
  incremental: "日常增量同步",
  full_replay: "全量重新评分",
  range_replay: "区间重新评分",
  single: "单次重新评分",
  ai_refine: "AI 私教复盘",
  retry_pending: "补齐待评记录",
  weekly_report: "生成训练周报",
  monthly_report: "生成训练月报",
  retry_report: "重试报告解读",
};

export const TASK_STAGE_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "进行中",
  import: "导入解析",
  sync: "同步拉取",
  scoring: "能力评分",
  local_final: "本地定稿",
  report: "生成复盘",
  stage: "阶段切换",
  progress: "进度更新",
  log: "执行记录",
  done: "已完成",
  completed: "已完成",
  error: "异常",
  failed: "失败",
  paused: "已暂停",
  interrupted: "已中断",
  cancelled: "已取消",
};

export function formatTaskStage(stage: string | null | undefined): string {
  if (!stage) return "准备中";
  return TASK_STAGE_LABELS[stage] ?? stage;
}

export function formatProviderLabel(provider: string | null | undefined): string {
  if (!provider || provider === "none") return "休整期";
  if (provider === "local_algo") return "本地算法";
  return PROVIDER_META[provider as ProviderName]?.label ?? provider;
}

export function formatLocalModelLabel(model: string | null | undefined): string {
  if (!model) return "";
  const preset = LOCAL_ALGO_PRESETS.find((p) => p.value === model);
  return preset ? preset.label.replace(/（默认）$/, "") : model;
}

export function formatRangeText(text: string | null | undefined): string {
  if (!text) return "—";
  return text.replace(/\s*-\s*/g, "–");
}

export const SUBTYPE_LABELS: Record<string, string> = {
  road_run: "路跑",
  trail_run: "越野",
  track_run: "操场",
  treadmill_run: "跑步机",
  other_run: "其他跑步",
};

export const CARD_TYPE_LABELS: Record<string, string> = {
  single_run: "单次跑步战报",
  backfill_summary: "历史基线汇总",
  recalc_summary: "全量重评汇总",
  periodic_report: "周期训练复盘",
  status_card: "训练状态速查",
  ops_alert: "系统运维告警",
  test: "通道测试卡",
  reply: "指令文本回复",
};

export const REPORT_TYPE_LABELS: Record<string, string> = {
  weekly: "周报",
  monthly: "月报",
  baseline: "初始化基线",
};

export const WEEKDAY_OPTIONS: { value: Settings["feishu"]["weekly_report_day"]; label: string }[] = [
  { value: "mon", label: "每周一" },
  { value: "tue", label: "每周二" },
  { value: "wed", label: "每周三" },
  { value: "thu", label: "每周四" },
  { value: "fri", label: "每周五" },
  { value: "sat", label: "每周六" },
  { value: "sun", label: "每周日" },
];

export const PROVIDER_META: Record<
  ProviderName,
  { label: string; badge: string; desc: string }
> = {
  antigravity: {
    label: "Antigravity CLI",
    badge: "本地工具",
    desc: "调用本机已安装的 Antigravity 工具生成私教复盘",
  },
  traecli: {
    label: "Trae CLI",
    badge: "本地工具",
    desc: "调用本机已安装的 Trae 工具生成私教复盘，支持切换配置方案",
  },
  codex: {
    label: "Codex CLI",
    badge: "本地工具",
    desc: "调用本机已安装的 Codex 工具生成私教复盘",
  },
  llm_api: {
    label: "标准 LLM API",
    badge: "在线 / 本地接口",
    desc: "兼容 OpenAI、DeepSeek、Gemini 或本机 Ollama 接口",
  },
  local_algo: {
    label: "本地专业算法引擎",
    badge: "离线算法",
    desc: "基于运动生理模型（VDOT、坡度等强配速 GAP、爬降 VAM 与功率效率）完成路跑与越野双五维评估",
  },
};

export const WS_STATUS_LABELS: Record<string, string> = {
  online: "长连接在线",
  connecting: "正在连接",
  reconnecting: "重连中",
  disabled: "未启用",
};

export const CONFIDENCE_LABELS: Record<string, string> = {
  high: "高置信度",
  medium: "中置信度",
  low: "样本较少 · 参考底座估算",
};

export const QUALITY_BREAKDOWN_KEYS = [
  "heart_rate_control",
  "pacing_stability",
  "aerobic_decoupling",
  "running_form",
  "training_fit",
] as const;

export const QUALITY_BREAKDOWN_LABELS: Record<string, string> = {
  heart_rate_control: "心率控制",
  pacing_stability: "配速稳定",
  aerobic_decoupling: "有氧解耦",
  running_form: "跑姿经济",
  training_fit: "训练契合",
};

export const ROAD_DIM_KEYS = [
  "endurance",
  "speed",
  "aerobic_efficiency",
  "running_economy",
  "consistency",
] as const;

export const ROAD_DIM_LABELS: Record<string, string> = {
  endurance: "耐力",
  speed: "速度与阈值",
  aerobic_efficiency: "有氧效率",
  running_economy: "跑姿经济",
  consistency: "训练规律",
};

export const TRAIL_DIM_KEYS = [
  "aerobic_base",
  "climbing",
  "trail_gap_efficiency",
  "mountain_endurance",
  "downhill_control",
] as const;

export const TRAIL_DIM_LABELS: Record<string, string> = {
  aerobic_base: "有氧底座",
  climbing: "爬坡能力",
  trail_gap_efficiency: "起伏巡航",
  mountain_endurance: "山地耐力",
  downhill_control: "下坡控速",
};

export const SUBTYPE_HINT_LABELS: Record<string, string> = {
  suspected_trail_run: "疑似越野跑特征（爬升密度 > 25 m/km）",
  indoor_treadmill: "疑似室内跑步机特征（无 GPS 轨迹且步频稳定）",
};

export const CALIBRATION_STEP_LABELS: Record<string, string> = {
  distance: "距离与配速对齐",
  heart_rate: "心率去噪与锁步频检测",
  gps: "GPS 漂移过滤与平滑",
  elevation: "海拔平滑与坡度重算",
  subtype: "子类型特征校验",
  segments: "训练阶段自动切分",
};

export const SEGMENT_TYPE_LABELS: Record<string, string> = {
  warmup: "热身",
  main: "主体",
  interval: "间歇",
  cooldown: "冷身",
};

export const STORAGE_LABELS: Record<string, string> = {
  raw_fit: "原始运动文件",
  raw_json: "活动摘要记录",
  parsed_series: "曲线与轨迹缓存",
  SQLite: "本地数据库",
};

export const METRIC_FIELD_LABELS: Record<string, string> = {
  avg_pace_s_per_km: "均配速",
  avg_gap_s_per_km: "等强配速 GAP",
  avg_hr: "平均心率",
  max_hr: "最大心率",
  hr_reserve_pct: "心率储备占比",
  hr_zones_s: "心率区间分布",
  efficiency_factor: "效率因子 EF",
  aerobic_decoupling_pct: "有氧解耦 Pw:Hr",
  avg_cadence: "平均步频",
  cadence_cv: "步频变异系数",
  avg_stride_length_m: "平均步幅",
  gct_ms: "触地时间 GCT",
  vertical_oscillation_cm: "垂直振幅",
  vertical_ratio_pct: "垂直步幅比",
  elevation_gain_m: "累计爬升",
  elevation_loss_m: "累计下降",
  climbing_vam_m_per_h: "爬坡 VAM",
  descending_vam_m_per_h: "下坡 VAM",
  climb_density_m_km: "爬升密度",
  descent_density_m_km: "下降密度",
  itra_eq_km: "ITRA 等强距离",
  late_fade_pct: "后半程衰减",
  estimated_vdot: "估算跑力 VDOT",
  submax_vdot: "亚极量修正 VDOT",
  effective_vdot: "综合有效 VDOT",
  reference_anchor: "参考锚点分",
  training_load: "本次负荷",
  banister_trimp: "Banister 指数 TRIMP",
  avg_power_w: "平均跑步功率",
  avg_respiration_rate: "平均呼吸率",
};

// --- Formatting Helpers ---

export function formatPace(secPerKm: number | null | undefined): string {
  if (secPerKm == null || !Number.isFinite(secPerKm) || secPerKm <= 0) return "—";
  const rounded = Math.round(secPerKm);
  const mins = Math.floor(rounded / 60);
  const secs = rounded % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "—";
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const cleaned = iso.replace("T", " ").replace(/Z$/, "");
  return cleaned.length > 16 ? cleaned.slice(0, 16) : cleaned;
}

export function formatTimeOnly(iso: string | null | undefined): string {
  if (!iso) return "";
  const m = iso.match(/T(\d{2}:\d{2}:\d{2})/);
  return m ? m[1] : iso.slice(-8);
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1048576).toFixed(2)} MiB`;
  return `${(bytes / 1073741824).toFixed(2)} GiB`;
}

export function formatDelta(delta: number | null | undefined): string {
  if (delta == null || !Number.isFinite(delta)) return "";
  if (delta > 0) return `+${delta.toFixed(1)}`;
  if (delta < 0) return delta.toFixed(1);
  return "±0.0";
}

export function formatNum(val: number | null | undefined, digits = 1, unit = ""): string {
  if (val == null || !Number.isFinite(val)) return "—";
  const fixed = val.toFixed(digits);
  const clean = /^-0(?:\.0+)?$/.test(fixed) ? fixed.slice(1) : fixed;
  return `${clean}${unit}`;
}

export function formatCountdown(epochSec: number): string {
  const remaining = Math.max(0, Math.floor(epochSec - Date.now() / 1000));
  const h = Math.floor(remaining / 3600);
  const m = Math.floor((remaining % 3600) / 60);
  const s = remaining % 60;
  if (h > 0) return `${h}小时 ${m}分 ${s}秒`;
  if (m > 0) return `${m}分 ${s}秒`;
  return `${s}秒`;
}

export function daysUntil(dateStr: string): number | null {
  if (!dateStr) return null;
  const target = new Date(dateStr + "T00:00:00");
  if (Number.isNaN(target.getTime())) return null;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return Math.round((target.getTime() - today.getTime()) / 86400000);
}
