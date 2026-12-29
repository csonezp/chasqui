import { useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  aiProviders,
  type AiProviderName,
  api,
  type AuthSession,
  type BackupExportResult,
  type BackupRestoreResult,
  type BackupStagedPreview,
  COLLABORATION_MODES,
  type Command,
  daysUntil,
  type Diagnostics,
  formatBytes,
  formatDateTime,
  formatLocalModelLabel,
  formatTaskStage,
  type Goal,
  type GoalPrediction,
  type GoalPredictResponse,
  ITRA_SCORE_MODELS,
  type ItraScoreModel,
  LOCAL_ALGO_PRESETS,
  prefix,
  type ProfileReferenceSync,
  PROVIDER_DEFAULT_EFFORTS,
  PROVIDER_META,
  type ProviderCapabilities,
  type ProviderName,
  type ProviderProbe,
  providers,
  REASONING_EFFORT_META,
  type ReasoningEffort,
  type Settings,
  STATES,
  STORAGE_LABELS,
  uploadBackupFile,
  useData,
  WEEKDAY_OPTIONS,
  WS_STATUS_LABELS,
} from "../api";
import {
  AlertCircleIcon,
  BellIcon,
  CalendarIcon,
  CheckCircleIcon,
  CpuIcon,
  DownloadIcon,
  LockIcon,
  LogOutIcon,
  PlusIcon,
  RefreshIcon,
  SendIcon,
  ServerIcon,
  ShieldIcon,
  SparklesIcon,
  TrashIcon,
  UploadIcon,
  UserIcon,
  WatchIcon,
} from "../components/Icons";
import {
  BottomSheet,
  PasswordInput,
  ProgressBar,
  StatusPill,
  statusTone,
  ToggleSwitch,
} from "../components/UiPrimitives";
import { GoalPredictionBlock } from "../components/GoalPredictionBlock";

type Props = {
  command: Command;
  tab: string;
  setTab: (tab: string) => void;
};

const COACH_PERSONAS = [
  {
    value: "专业严谨且有鼓励感的私教",
    title: "专业鼓励型私教（默认）",
    desc: "结构清晰、基于数据给出正向反馈与下一步建议",
  },
  {
    value: "硬核数据极客",
    title: "硬核数据极客",
    desc: "聚焦生理阈值、效率因子、解耦率与量化训练负荷",
  },
  {
    value: "严厉督促教练",
    title: "严厉督促教练",
    desc: "直指配速漂移、偷懒或顶心率问题，强调纪律执行",
  },
];

const API_PRESETS = [
  { label: "OpenAI", url: "https://api.openai.com/v1" },
  { label: "DeepSeek", url: "https://api.deepseek.com/v1" },
  { label: "本地 Ollama", url: "http://127.0.0.1:11434/v1" },
];

export default function SettingsPage(props: Props) {
  const settings = useData<Settings>("/settings");
  const [restoreGen, setRestoreGen] = useState(0);
  if (!settings.data) {
    return (
      <section className="surface-card p-8 text-center text-sm text-ink-muted">
        {settings.error?.message || "正在读取本地系统配置…"}
      </section>
    );
  }
  return (
    <SettingsForm
      key={restoreGen}
      {...props}
      initial={settings.data}
      onDataRestored={() => setRestoreGen((g) => g + 1)}
    />
  );
}

function SettingsForm({
  initial,
  tab,
  setTab,
  command,
  onDataRestored,
}: Props & { initial: Settings; onDataRestored: () => void }) {
  const [profile, setProfile] = useState(initial.profile);
  const initialPace = initial.profile.threshold_pace;
  const [paceMin, setPaceMin] = useState(
    initialPace != null && initialPace > 0 ? String(Math.floor(Math.round(initialPace) / 60)) : ""
  );
  const [paceSec, setPaceSec] = useState(
    initialPace != null && initialPace > 0
      ? String(Math.round(initialPace) % 60).padStart(2, "0")
      : ""
  );
  const [zonesText, setZonesText] = useState(initial.profile.zones.join(", "));
  const [ai, setAI] = useState<Settings["ai"]>(() =>
    initial.ai.active === "local_algo"
      ? { ...initial.ai, collaboration_mode: "local_only" }
      : initial.ai
  );
  const [editingProvider, setEditingProvider] = useState<AiProviderName>(() =>
    initial.ai.active === "local_algo" ? "llm_api" : initial.ai.active
  );
  const [testingAI, setTestingAI] = useState(false);
  const [testingLocal, setTestingLocal] = useState(false);
  const [refreshingCaps, setRefreshingCaps] = useState(false);
  const queryClient = useQueryClient();

  const [feishu, setFeishu] = useState(initial.feishu);
  const [whitelistText, setWhitelistText] = useState(initial.feishu.allowlist.join("\n"));

  // Phase 2: FIT device profile sync & web auth password state
  const [syncingRef, setSyncingRef] = useState(false);
  const [refPreview, setRefPreview] = useState<ProfileReferenceSync | null>(null);
  const [currentPwd, setCurrentPwd] = useState("");
  const [newPwd, setNewPwd] = useState("");
  const [confirmPwd, setConfirmPwd] = useState("");

  // Full data migration export / import state
  const [exportIncludeCreds, setExportIncludeCreds] = useState(true);
  const [exportingBackup, setExportingBackup] = useState(false);
  const [lastExport, setLastExport] = useState<BackupExportResult | null>(null);
  const [uploadingBackup, setUploadingBackup] = useState(false);
  const [backupUploadProgress, setBackupUploadProgress] = useState<{
    loaded: number;
    total: number;
  } | null>(null);
  const [dragOverBackup, setDragOverBackup] = useState(false);
  const [stagedBackup, setStagedBackup] = useState<BackupStagedPreview | null>(null);
  const [restoreIncludeCreds, setRestoreIncludeCreds] = useState(true);
  const [restoringBackup, setRestoringBackup] = useState(false);
  const backupInputRef = useRef<HTMLInputElement | null>(null);

  const [goalPreds, setGoalPreds] = useState<{
    hasAbility: boolean;
    items: (GoalPrediction | null)[];
  }>({ hasAbility: true, items: [] });

  const normalizedGoalsPayload = useMemo(
    () =>
      profile.goals.map((g) => ({
        name: g.name || "",
        date: g.date || "",
        type: g.type === "trail" ? "trail" : "road",
        distance_km: Number.isFinite(Number(g.distance_km))
          ? Math.max(0, Math.min(500, Number(g.distance_km)))
          : 0,
        elevation_m: Number.isFinite(Number(g.elevation_m))
          ? Math.max(0, Math.min(50000, Number(g.elevation_m)))
          : 0,
        target: g.target || "",
      })),
    [profile.goals]
  );
  const goalsPayloadKey = useMemo(
    () => JSON.stringify(normalizedGoalsPayload),
    [normalizedGoalsPayload]
  );

  useEffect(() => {
    if (tab !== "档案") return;
    const parsed = JSON.parse(goalsPayloadKey) as typeof normalizedGoalsPayload;
    if (parsed.length === 0) {
      setGoalPreds({ hasAbility: true, items: [] });
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api<GoalPredictResponse>("/goals/predict", "POST", { goals: parsed })
        .then((res) => {
          if (!cancelled) {
            setGoalPreds({ hasAbility: res.has_ability, items: res.predictions });
          }
        })
        .catch(() => {
          // Non-blocking preview; keep previous predictions if offline
        });
    }, 180);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [tab, goalsPayloadKey]);

  const probes = useData<ProviderProbe[]>("/ai/providers/probe", 0);
  const capsPath = `/ai/providers/${editingProvider}/capabilities`;
  const capabilities = useData<ProviderCapabilities>(
    capsPath,
    0,
    tab === "算法"
  );
  const authSession = useData<AuthSession>("/auth/session", 0, tab === "系统");
  const diag = useData<Diagnostics>("/diagnostics", tab === "系统" ? 5000 : 0, tab === "系统");

  const currentProviderCfg = ai.providers[editingProvider];
  const currentProbe = probes.data?.find((p) => p.provider === editingProvider);
  const localAlgoProbe = probes.data?.find((p) => p.provider === "local_algo");
  const effectiveCollabMode =
    ai.active === "local_algo" ? "local_only" : ai.collaboration_mode || "algo_anchored";
  const selectedAiActive: AiProviderName =
    ai.active === "local_algo" ? editingProvider : ai.active;
  const localAlgoModel = ai.providers.local_algo?.model || "balanced_v1";
  const currentCaps = capabilities.data;
  const discoveredModels = currentCaps?.models ?? [];
  const matchedModelOption = useMemo(
    () => discoveredModels.find((m) => m.id === currentProviderCfg.model) ?? null,
    [discoveredModels, currentProviderCfg.model]
  );

  // Seamless fallback for legacy antigravity extra_args: ["--effort", "high"]
  const effectiveEffort: ReasoningEffort = useMemo(() => {
    if (currentProviderCfg.reasoning_effort) {
      return currentProviderCfg.reasoning_effort;
    }
    if (editingProvider === "antigravity") {
      const args = currentProviderCfg.extra_args || [];
      const idx = args.indexOf("--effort");
      if (idx >= 0 && idx + 1 < args.length) {
        return args[idx + 1] as ReasoningEffort;
      }
    }
    return "";
  }, [currentProviderCfg.reasoning_effort, currentProviderCfg.extra_args, editingProvider]);

  const availableEfforts: ReasoningEffort[] = useMemo(() => {
    if (matchedModelOption?.efforts?.length) return matchedModelOption.efforts;
    if (currentCaps?.efforts?.length) return currentCaps.efforts;
    return PROVIDER_DEFAULT_EFFORTS[editingProvider];
  }, [matchedModelOption, currentCaps, editingProvider]);

  const patchLocalPreset = (preset: string) => {
    setAI((prev) => ({
      ...prev,
      providers: {
        ...prev.providers,
        local_algo: {
          ...prev.providers.local_algo,
          model: preset,
        },
      },
    }));
  };

  const patchProvider = <K extends keyof Settings["ai"]["providers"][ProviderName]>(
    key: K,
    value: Settings["ai"]["providers"][ProviderName][K]
  ) => {
    setAI((prev) => ({
      ...prev,
      providers: {
        ...prev.providers,
        [editingProvider]: {
          ...prev.providers[editingProvider],
          [key]: value,
        },
      },
    }));
  };

  const setReasoningEffort = (effort: ReasoningEffort) => {
    setAI((prev) => {
      const cur = prev.providers[editingProvider];
      let nextExtra = cur.extra_args || [];
      if (editingProvider === "antigravity" && nextExtra.includes("--effort")) {
        const cleaned: string[] = [];
        for (let i = 0; i < nextExtra.length; i += 1) {
          if (nextExtra[i] === "--effort") {
            i += 1;
            continue;
          }
          cleaned.push(nextExtra[i]);
        }
        nextExtra = cleaned;
      }
      return {
        ...prev,
        providers: {
          ...prev.providers,
          [editingProvider]: {
            ...cur,
            reasoning_effort: effort,
            extra_args: nextExtra,
          },
        },
      };
    });
  };

  const selectDiscoveredModel = (modelId: string) => {
    const picked = discoveredModels.find((m) => m.id === modelId);
    setAI((prev) => {
      const cur = prev.providers[editingProvider];
      let nextEffort: ReasoningEffort = cur.reasoning_effort || "";
      if (picked && nextEffort && picked.efforts.length > 0 && !picked.efforts.includes(nextEffort)) {
        nextEffort = "";
      }
      return {
        ...prev,
        providers: {
          ...prev.providers,
          [editingProvider]: {
            ...cur,
            model: modelId,
            reasoning_effort: nextEffort,
          },
        },
      };
    });
  };

  async function refreshCapabilities() {
    if (refreshingCaps) return;
    setRefreshingCaps(true);
    try {
      await command(
        editingProvider === "llm_api"
          ? "已从兼容接口拉取模型列表"
          : `已刷新 ${PROVIDER_META[editingProvider].label} 可用模型与思考强度`,
        async () => {
          if (editingProvider === "llm_api") {
            await saveAI();
          }
          const fresh = await api<ProviderCapabilities>(`${capsPath}?refresh=true`);
          queryClient.setQueryData([capsPath], fresh);
          if (fresh.error) {
            throw new Error(fresh.error);
          }
        }
      );
    } finally {
      setRefreshingCaps(false);
    }
  }

  const updateGoal = (index: number, key: keyof Goal, value: string | number) => {
    setProfile((prev) => ({
      ...prev,
      goals: prev.goals.map((g, i) => (i === index ? { ...g, [key]: value } : g)),
    }));
  };

  async function saveAI(): Promise<Settings["ai"]> {
    const payload: Settings["ai"] = {
      ...ai,
      collaboration_mode: effectiveCollabMode,
      active:
        effectiveCollabMode === "local_only"
          ? ai.active === "local_algo"
            ? editingProvider
            : ai.active
          : selectedAiActive,
    };
    const saved = await api<Settings["ai"]>("/settings/ai", "PUT", payload);
    setAI(saved);
    return saved;
  }

  async function saveFeishu(): Promise<Settings["feishu"]> {
    const saved = await api<Settings["feishu"]>("/settings/feishu", "PUT", {
      ...feishu,
      allowlist: whitelistText.split(/[\s,，]+/).filter(Boolean),
    });
    setFeishu(saved);
    return saved;
  }

  // Computed live HR Zone preview (custom or %HRR auto)
  const previewZones = useMemo(() => {
    const parsed = zonesText
      .split(/[\s,，]+/)
      .filter(Boolean)
      .map(Number);
    if (parsed.length === 4 && parsed.every((n) => Number.isFinite(n))) {
      return { custom: true, bounds: parsed };
    }
    const rest = profile.rest_hr || 60;
    const max = profile.max_hr || 190;
    const hrr = Math.max(20, max - rest);
    return {
      custom: false,
      bounds: [0.6, 0.7, 0.8, 0.9].map((r) => Math.round(rest + hrr * r)),
    };
  }, [zonesText, profile.rest_hr, profile.max_hr]);

  const storageEntries = useMemo(() => {
    if (!diag.data) return [];
    const items = [
      ...Object.entries(diag.data.storage),
      ["SQLite", diag.data.sqlite_bytes || 0] as [string, number],
    ];
    const total = items.reduce((s, [, v]) => s + v, 0) || 1;
    const colors = ["#2563EB", "#0D9488", "#F59E0B", "#E85D3F"];
    return items.map(([key, bytes], idx) => ({
      key,
      label: STORAGE_LABELS[key] ?? key,
      bytes,
      pct: (bytes / total) * 100,
      color: colors[idx % colors.length],
    }));
  }, [diag.data]);

  async function handleExportBackup() {
    if (exportingBackup) return;
    setExportingBackup(true);
    try {
      await command("全量迁移包已生成，正在开始下载", async () => {
        const res = await api<BackupExportResult>("/backup/export", "POST", {
          include_credentials: exportIncludeCreds,
        });
        setLastExport(res);
        const link = document.createElement("a");
        link.href = res.download_url;
        link.download = res.filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
      });
    } finally {
      setExportingBackup(false);
    }
  }

  async function handleBackupFileSelected(file: File | null | undefined) {
    if (!file || uploadingBackup || restoringBackup) return;
    setUploadingBackup(true);
    setBackupUploadProgress({ loaded: 0, total: file.size || 1 });
    try {
      await command("迁移包校验通过，请核对内容后确认导入", async () => {
        const preview = await uploadBackupFile(file, (loaded, total) => {
          setBackupUploadProgress({ loaded, total });
        });
        setStagedBackup(preview);
        setRestoreIncludeCreds(preview.includes_credentials);
      });
    } finally {
      setUploadingBackup(false);
      setBackupUploadProgress(null);
      if (backupInputRef.current) {
        backupInputRef.current.value = "";
      }
    }
  }

  function handleCancelStaged() {
    if (restoringBackup) return;
    const tok = stagedBackup?.token;
    setStagedBackup(null);
    if (tok) {
      api(`/backup/staged/${tok}`, "DELETE").catch(() => {});
    }
  }

  async function handleConfirmRestore() {
    if (!stagedBackup || restoringBackup) return;
    setRestoringBackup(true);
    const token = stagedBackup.token;
    const includeCreds = stagedBackup.includes_credentials ? restoreIncludeCreds : false;
    let restored = false;
    try {
      restored = await command("全量数据导入完成，全部记录与配置已更新", async () => {
        await api<BackupRestoreResult>("/backup/restore", "POST", {
          token,
          restore_credentials: includeCreds,
        });
        setStagedBackup(null);
      });
    } finally {
      setRestoringBackup(false);
    }
    if (restored) {
      onDataRestored();
    }
  }

  const navTabs = [
    { id: "档案", subtitle: "心率阈值与备赛目标", icon: <UserIcon size={16} /> },
    { id: "算法", subtitle: "本地评分模型与 AI 辅助评价", icon: <CpuIcon size={16} /> },
    { id: "飞书", subtitle: "推卡渠道与长连接指令", icon: <BellIcon size={16} /> },
    { id: "系统", subtitle: "健康状态、数据迁移与安全", icon: <ServerIcon size={16} /> },
  ];

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 sm:gap-5 items-start">
      {/* Left Navigation Rail (Sticky frosted horizontal tabs on mobile < lg) */}
      <aside className="sticky top-14 z-20 -mx-3.5 px-3.5 py-2 bg-canvas/95 backdrop-blur-md border-b border-slate-200/70 lg:static lg:mx-0 lg:border-0 lg:bg-white lg:backdrop-blur-none lg:surface-card lg:col-span-3 lg:p-2.5">
        <p className="hidden lg:block px-3 pt-1.5 pb-2 text-[11px] font-bold tracking-wider text-ink-subtle">
          系统设置
        </p>
        <div className="grid grid-cols-4 lg:grid-cols-1 gap-1 rounded-xl bg-slate-200/70 p-1 lg:bg-transparent lg:p-0">
          {navTabs.map((item) => {
            const active = tab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-label={item.id}
                onClick={() => setTab(item.id)}
                className={`flex items-center justify-center lg:justify-start gap-1.5 lg:gap-2.5 rounded-lg lg:rounded-xl px-2 lg:px-3 py-2 lg:py-2.5 text-left transition active:scale-[0.98] ${
                  active
                    ? "bg-white lg:bg-coral-soft text-coral font-bold lg:font-semibold shadow-card lg:shadow-none"
                    : "text-ink-muted hover:bg-slate-50 hover:text-ink"
                }`}
              >
                <span aria-hidden="true" className="hidden sm:inline-flex">
                  {item.icon}
                </span>
                <span className="min-w-0">
                  <span className="block text-xs sm:text-sm leading-tight">{item.id}</span>
                  <span
                    aria-hidden="true"
                    className={`hidden lg:block text-[11px] mt-0.5 truncate ${
                      active ? "text-coral/80" : "text-ink-subtle"
                    }`}
                  >
                    {item.subtitle}
                  </span>
                </span>
              </button>
            );
          })}
        </div>
      </aside>

      {/* Main Settings Content Panel */}
      <section className="surface-card lg:col-span-9 p-4 sm:p-6 space-y-6">
        {/* TAB 1: PROFILE */}
        {tab === "档案" && (
          <>
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
              <div>
                <h2 className="text-base font-bold text-ink">个人训练档案</h2>
                <p className="mt-0.5 text-xs text-ink-subtle">
                  用于心率区间切分、负荷估算与备赛倒计时；默认仅在本地计算，勾选下方授权后才会注入 AI 上下文。
                </p>
              </div>
              <button
                type="button"
                className="btn-secondary text-xs py-1.5"
                disabled={syncingRef}
                onClick={async () => {
                  setSyncingRef(true);
                  try {
                    await command("已从近期 FIT 提取手表生理心率参考（可确认后保存）", async () => {
                      const res = await api<ProfileReferenceSync>("/garmin/profile/sync", "POST");
                      setRefPreview(res);
                      setProfile((prev) => ({
                        ...prev,
                        max_hr: res.max_hr ?? prev.max_hr,
                        rest_hr: res.rest_hr ?? prev.rest_hr,
                        threshold_hr: res.threshold_hr ?? prev.threshold_hr,
                      }));
                      if (res.zones && res.zones.length === 4) {
                        setZonesText(res.zones.join(", "));
                      }
                    });
                  } finally {
                    setSyncingRef(false);
                  }
                }}
              >
                <WatchIcon size={14} />
                {syncingRef ? "正在同步…" : "同步手表心率设置"}
              </button>
            </div>

            {refPreview && (
              <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-2.5 text-xs text-emerald-950 flex flex-wrap items-center justify-between gap-2">
                <span>
                  已按 <strong className="font-mono">{refPreview.from_date}</strong> 佳明 FIT 内嵌设备参考填充表单：
                  {refPreview.max_hr ? ` 最大心率 ${refPreview.max_hr}` : ""}
                  {refPreview.rest_hr ? ` · 静息心率 ${refPreview.rest_hr}` : ""}
                  {refPreview.threshold_hr ? ` · 阈值心率 ${refPreview.threshold_hr}` : ""}
                  {refPreview.ftp_w ? ` · FTP ${refPreview.ftp_w}W` : ""}
                </span>
                <span className="text-[11px] font-semibold text-emerald-700">
                  请检查后点击底部「保存档案」生效
                </span>
              </div>
            )}

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3.5">
              <div>
                <label htmlFor="profile-max-hr" className="field-label">
                  最大心率
                </label>
                <input
                  id="profile-max-hr"
                  type="number"
                  min={60}
                  max={240}
                  className="field-input font-mono tabular-nums"
                  value={profile.max_hr}
                  onChange={(e) => setProfile({ ...profile, max_hr: Number(e.target.value) })}
                />
              </div>
              <div>
                <label htmlFor="profile-rest-hr" className="field-label">
                  静息心率
                </label>
                <input
                  id="profile-rest-hr"
                  type="number"
                  min={25}
                  max={130}
                  className="field-input font-mono tabular-nums"
                  value={profile.rest_hr}
                  onChange={(e) => setProfile({ ...profile, rest_hr: Number(e.target.value) })}
                />
              </div>
              <div>
                <label htmlFor="profile-threshold-hr" className="field-label">
                  乳酸阈值心率
                </label>
                <input
                  id="profile-threshold-hr"
                  type="number"
                  min={50}
                  max={235}
                  placeholder="可选"
                  className="field-input font-mono tabular-nums"
                  value={profile.threshold_hr ?? ""}
                  onChange={(e) =>
                    setProfile({
                      ...profile,
                      threshold_hr: e.target.value === "" ? null : Number(e.target.value),
                    })
                  }
                />
              </div>
              <div>
                <span className="field-label">乳酸阈值配速（分:秒 /km）</span>
                <div className="flex items-center rounded-xl border border-slate-200 bg-white px-2.5 py-2 text-sm text-ink transition hover:border-slate-300 focus-within:border-coral focus-within:ring-2 focus-within:ring-coral/15">
                  <input
                    id="profile-threshold-pace-min"
                    aria-label="乳酸阈值配速（分）"
                    type="text"
                    inputMode="numeric"
                    maxLength={2}
                    placeholder="4"
                    className="w-full min-w-0 bg-transparent text-center font-mono tabular-nums placeholder:text-slate-400 focus:outline-none"
                    value={paceMin}
                    onChange={(e) => setPaceMin(e.target.value.replace(/\D/g, "").slice(0, 2))}
                  />
                  <span className="px-1 font-mono font-bold text-slate-400 select-none">:</span>
                  <input
                    id="profile-threshold-pace-sec"
                    aria-label="乳酸阈值配速（秒）"
                    type="text"
                    inputMode="numeric"
                    maxLength={2}
                    placeholder="30"
                    className="w-full min-w-0 bg-transparent text-center font-mono tabular-nums placeholder:text-slate-400 focus:outline-none"
                    value={paceSec}
                    onChange={(e) => setPaceSec(e.target.value.replace(/\D/g, "").slice(0, 2))}
                    onBlur={() => {
                      if (paceSec !== "") {
                        const clamped = Math.min(59, Number(paceSec));
                        setPaceSec(String(clamped).padStart(2, "0"));
                      } else if (paceMin !== "") {
                        setPaceSec("00");
                      }
                    }}
                  />
                  <span className="pl-1 font-mono text-xs text-slate-400 select-none shrink-0">
                    /km
                  </span>
                </div>
              </div>
            </div>

            {/* HR Zones input + live visual preview */}
            <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <label htmlFor="profile-zones" className="text-xs font-bold text-ink">
                  五区间分界（4 个 bpm，留空按心率储备 %HRR 自动推算）
                </label>
                <StatusPill tone={previewZones.custom ? "coral" : "info"}>
                  {previewZones.custom ? "自定义区间" : "自动 %HRR 区间"}
                </StatusPill>
              </div>
              <input
                id="profile-zones"
                className="field-input font-mono"
                value={zonesText}
                placeholder="例如：135, 148, 161, 174"
                onChange={(e) => setZonesText(e.target.value)}
              />
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-1.5 text-center font-mono text-[11px] tabular-nums">
                {[
                  { z: "Z1 恢复", range: `< ${previewZones.bounds[0]}`, cls: "bg-slate-200/80 text-slate-700" },
                  { z: "Z2 有氧", range: `${previewZones.bounds[0]}–${previewZones.bounds[1]}`, cls: "bg-blue-100/80 text-blue-800" },
                  { z: "Z3 节奏", range: `${previewZones.bounds[1]}–${previewZones.bounds[2]}`, cls: "bg-emerald-100/80 text-emerald-800" },
                  { z: "Z4 阈值", range: `${previewZones.bounds[2]}–${previewZones.bounds[3]}`, cls: "bg-amber-100/90 text-amber-900" },
                  { z: "Z5 无氧", range: `≥ ${previewZones.bounds[3]}`, cls: "bg-coral-soft text-coral col-span-2 sm:col-span-1" },
                ].map((item) => (
                  <div key={item.z} className={`rounded-lg px-2 py-1.5 ${item.cls}`}>
                    <span className="block font-sans text-[10px] font-semibold">{item.z}</span>
                    <span className="block font-bold mt-0.5">{item.range}</span>
                  </div>
                ))}
              </div>
            </div>

            <div>
              <label htmlFor="profile-notes" className="field-label">
                近期疲劳、伤病或训练背景备注
              </label>
              <textarea
                id="profile-notes"
                rows={3}
                className="field-input"
                placeholder="例如：右小腿比目鱼肌轻微紧绷，近期以有氧打底为主，避免连续高强度…"
                value={profile.notes}
                onChange={(e) => setProfile({ ...profile, notes: e.target.value })}
              />
            </div>

            <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3.5">
              <ToggleSwitch
                checked={profile.share_profile}
                onChange={(checked) => setProfile({ ...profile, share_profile: checked })}
                label="允许 AI 复盘参考个人档案、备注与备赛目标"
                description="关闭时仅使用本次跑步的运动指标与历史成绩；开启后 AI 可结合备赛倒计时与伤病备注给出更贴合的建议。"
              />
            </div>

            {/* Race Goals */}
            <div className="space-y-3 pt-2 border-t border-slate-100">
              <div className="flex items-center justify-between">
                <div>
                  <h3 className="text-sm font-bold text-ink">备赛目标</h3>
                  <p className="text-xs text-ink-subtle">
                    每次打开页面按当前能力与近 6 周训练量实时测算完赛预估，无需写死过期成绩
                  </p>
                </div>
                <button
                  type="button"
                  className="btn-secondary text-xs py-1.5"
                  onClick={() =>
                    setProfile({
                      ...profile,
                      goals: [
                        ...profile.goals,
                        {
                          name: "",
                          date: "",
                          type: "road",
                          distance_km: 21.1,
                          elevation_m: 0,
                          target: "",
                        },
                      ],
                    })
                  }
                >
                  <PlusIcon size={14} />
                  添加赛事
                </button>
              </div>

              {profile.goals.length === 0 ? (
                <p className="rounded-xl border border-dashed border-slate-200 bg-slate-50/50 py-5 text-center text-xs text-ink-subtle">
                  暂未设置备赛目标，点击右上角「添加赛事」录入你的下一场比赛。
                </p>
              ) : (
                <div className="space-y-3">
                  {profile.goals.map((goal, idx) => {
                    const left = daysUntil(goal.date);
                    const livePred = goalPreds.items[idx] ?? null;
                    return (
                      <div
                        key={idx}
                        className="rounded-xl border border-slate-200 bg-slate-50/50 p-3.5 space-y-3"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-xs font-bold text-ink">
                              目标赛事 #{idx + 1}
                            </span>
                            {left != null && (
                              <StatusPill tone={left >= 0 ? "coral" : "neutral"}>
                                {left > 0 ? `距开赛 ${left} 天` : left === 0 ? "就在今天" : "已过赛期"}
                              </StatusPill>
                            )}
                            {goal.type === "trail" && livePred?.itra_category && (
                              <StatusPill tone="trail">
                                {livePred.itra_category} 组 · {livePred.itra_points} 分
                              </StatusPill>
                            )}
                          </div>
                          <button
                            type="button"
                            className="btn-ghost text-xs text-rose-600 hover:bg-rose-50 py-1 px-2 shrink-0"
                            onClick={() =>
                              setProfile({
                                ...profile,
                                goals: profile.goals.filter((_, i) => i !== idx),
                              })
                            }
                          >
                            <TrashIcon size={13} />
                            移除
                          </button>
                        </div>
                        <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                          <label className="block">
                            <span className="field-label">赛事名称</span>
                            <input
                              className="field-input"
                              value={goal.name}
                              placeholder="如 2026 崇礼 50K / 上海半马"
                              onChange={(e) => updateGoal(idx, "name", e.target.value)}
                            />
                          </label>
                          <label className="block">
                            <span className="field-label">比赛日期</span>
                            <input
                              type="date"
                              className="field-input font-mono"
                              value={goal.date}
                              onChange={(e) => updateGoal(idx, "date", e.target.value)}
                            />
                          </label>
                          <label className="block">
                            <span className="field-label">赛事类型</span>
                            <select
                              className="field-input"
                              value={goal.type}
                              onChange={(e) => updateGoal(idx, "type", e.target.value)}
                            >
                              <option value="road">路跑</option>
                              <option value="trail">越野</option>
                            </select>
                          </label>
                          <label className="block">
                            <span className="field-label">距离（km）</span>
                            <input
                              type="number"
                              step="0.1"
                              min={0}
                              className="field-input font-mono"
                              value={goal.distance_km}
                              onChange={(e) => updateGoal(idx, "distance_km", Number(e.target.value))}
                            />
                          </label>
                          <label className="block">
                            <span className="field-label">爬升（m）</span>
                            <input
                              type="number"
                              min={0}
                              className="field-input font-mono"
                              value={goal.elevation_m}
                              onChange={(e) => updateGoal(idx, "elevation_m", Number(e.target.value))}
                            />
                          </label>
                          <label className="block">
                            <span className="field-label">目标成绩</span>
                            <input
                              className="field-input font-mono"
                              value={goal.target}
                              placeholder="如 1:35:00 / 破4 / 6h30m"
                              onChange={(e) => updateGoal(idx, "target", e.target.value)}
                            />
                          </label>
                        </div>
                        <GoalPredictionBlock
                          prediction={livePred}
                          target={goal.target}
                          hasAbility={goalPreds.hasAbility}
                          compact
                        />
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="pt-3 border-t border-slate-100 flex justify-end">
              <button
                type="button"
                className="btn-primary w-full sm:w-auto"
                onClick={() =>
                  command("档案已保存", async () => {
                    let thresholdPace: number | null = null;
                    if (paceMin !== "" || paceSec !== "") {
                      const mins = paceMin === "" ? 0 : Number(paceMin);
                      const secs = paceSec === "" ? 0 : Number(paceSec);
                      if (secs < 0 || secs > 59) {
                        throw new Error("乳酸阈值配速的秒数需在 0–59 之间");
                      }
                      const total = mins * 60 + secs;
                      if (total <= 0) {
                        throw new Error("请输入大于 0 的乳酸阈值配速");
                      }
                      thresholdPace = total;
                      setPaceMin(String(mins));
                      setPaceSec(String(secs).padStart(2, "0"));
                    }
                    await api("/settings/profile", "PUT", {
                      ...profile,
                      threshold_pace: thresholdPace,
                      zones: zonesText
                        .split(/[\s,，]+/)
                        .filter(Boolean)
                        .map(Number),
                    });
                    setProfile((prev) => ({ ...prev, threshold_pace: thresholdPace }));
                  })
                }
              >
                <CheckCircleIcon size={15} />
                保存档案
              </button>
            </div>
          </>
        )}

        {/* TAB 2: ALGORITHM & AI AUXILIARY */}
        {tab === "算法" && (
          <>
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
              <div>
                <h2 className="text-base font-bold text-ink">评分算法与 AI 辅助引擎</h2>
                <p className="mt-0.5 text-xs text-ink-subtle">
                  算法为主、AI 为辅：本地运动生理算法始终优先完成双五维评分与初版复盘；启用 AI 协同模式时，AI 评价和重评会进入同一评分队列。
                </p>
              </div>
              <StatusPill tone={effectiveCollabMode === "local_only" ? "success" : "coral"} dot>
                {effectiveCollabMode === "local_only"
                  ? "纯本地算法运行"
                  : effectiveCollabMode === "algo_score_ai_review"
                    ? `算法定分 · ${PROVIDER_META[selectedAiActive].label} 评语`
                    : `算法为主 · ${PROVIDER_META[selectedAiActive].label} 修正`}
              </StatusPill>
            </div>

            {/* Block 1: Algorithm-First Collaboration Mode */}
            <div className="rounded-2xl border border-slate-200/90 bg-white p-4 space-y-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 flex-1 basis-52">
                  <h3 className="text-sm font-bold text-ink">算法与 AI 协同模式</h3>
                  <p className="mt-0.5 text-xs text-ink-subtle">
                    日常训练先显示本地初分，AI 评价按序执行。自动重试耗尽后以本地分数定稿，稍后可单独补评语。
                  </p>
                </div>
                <span className="shrink-0 rounded-full bg-slate-100 px-2.5 py-0.5 text-[11px] font-medium text-ink-muted">
                  当前模型：{formatLocalModelLabel(localAlgoModel)}
                </span>
              </div>

              <div
                role="radiogroup"
                aria-label="算法与 AI 评分协同方式"
                className="grid grid-cols-1 md:grid-cols-3 gap-2.5"
              >
                {COLLABORATION_MODES.map((mode) => {
                  const selected = effectiveCollabMode === mode.value;
                  return (
                    <button
                      key={mode.value}
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      onClick={() =>
                        setAI((prev) => ({
                          ...prev,
                          collaboration_mode: mode.value,
                          active:
                            mode.value !== "local_only" && prev.active === "local_algo"
                              ? editingProvider
                              : prev.active,
                        }))
                      }
                      className={`rounded-xl border p-3.5 text-left transition flex flex-col justify-between ${
                        selected
                          ? "border-coral bg-coral-soft/50 shadow-card"
                          : "border-slate-200 bg-slate-50/40 hover:border-slate-300 hover:bg-white"
                      }`}
                    >
                      <div>
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="text-xs font-bold text-ink">{mode.title}</span>
                          <StatusPill tone={selected ? "coral" : "neutral"}>
                            {mode.badge}
                          </StatusPill>
                        </div>
                        <p className="mt-1.5 text-[11px] leading-relaxed text-ink-muted">
                          {mode.desc}
                        </p>
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Block 2: Primary Local Sports-Science Algorithm Engine */}
            <div className="rounded-2xl border border-slate-200/90 bg-slate-50/60 p-4 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-bold text-ink">本地专业算法引擎</h3>
                    <StatusPill tone="success" dot>
                      主引擎 · 零延迟
                    </StatusPill>
                  </div>
                  <p className="mt-0.5 text-xs text-ink-subtle">
                    所有模式均由本地运动生理算法率先生成确定性五维分数、完赛预估与 ITRA 表现分基线。
                  </p>
                </div>
                <button
                  type="button"
                  className="btn-secondary py-1 px-3 text-xs"
                  disabled={testingLocal}
                  onClick={async () => {
                    setTestingLocal(true);
                    try {
                      await command("本地算法样例校验通过", async () => {
                        await saveAI();
                        await api("/ai/providers/test", "POST", { provider: "local_algo" });
                      });
                    } finally {
                      setTestingLocal(false);
                    }
                  }}
                >
                  <CheckCircleIcon size={13} />
                  {testingLocal
                    ? "校验中…"
                    : localAlgoProbe?.tested
                      ? `验证本地算法 · ${localAlgoProbe.latency_s ?? "0"}s`
                      : "验证本地算法"}
                </button>
              </div>

              <div className="space-y-2.5">
                <span className="field-label">本地算法权重风格</span>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {LOCAL_ALGO_PRESETS.map((preset) => {
                    const active = localAlgoModel === preset.value;
                    return (
                      <button
                        key={preset.value}
                        type="button"
                        onClick={() => patchLocalPreset(preset.value)}
                        className={`rounded-xl border p-3 text-left transition ${
                          active
                            ? "border-coral bg-coral-soft/50 shadow-card"
                            : "border-slate-200 bg-white hover:border-slate-300"
                        }`}
                      >
                        <p className="text-xs font-bold text-ink">{preset.label}</p>
                        <p className="mt-0.5 text-[11px] text-ink-muted leading-relaxed">
                          {preset.desc}
                        </p>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="space-y-1.5">
                <label htmlFor="itra-score-model" className="field-label">
                  越野跑 ITRA 表现分估算模型（单场与综合统一生效）
                </label>
                <select
                  id="itra-score-model"
                  className="field-input text-xs font-medium sm:max-w-md"
                  value={ai.itra_score_model ?? "wr_v2"}
                  onChange={(e) =>
                    setAI({ ...ai, itra_score_model: e.target.value as ItraScoreModel })
                  }
                >
                  {ITRA_SCORE_MODELS.map((item) => (
                    <option key={item.value} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </select>
                <p className="text-[11px] leading-relaxed text-ink-muted">
                  {
                    (
                      ITRA_SCORE_MODELS.find(
                        (item) => item.value === (ai.itra_score_model ?? "wr_v2")
                      ) ?? ITRA_SCORE_MODELS[0]
                    ).desc
                  }
                </p>
              </div>

              <details className="rounded-xl border border-slate-200/80 bg-white px-3.5 py-2.5 text-xs">
                <summary className="cursor-pointer font-bold text-ink">
                  查看内建运动科学文献模型（Daniels VDOT / Critical Speed / Strava GAP / ITRA / Banister）
                </summary>
                <div className="mt-2.5 grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1 text-[11px] text-ink-muted leading-relaxed">
                  <p>• <strong className="text-ink">Daniels &amp; Gilbert (1979/2014)</strong>：VO₂ 动力学、VDOT 与逆向 5K/10K/半马/全马完赛区间预测</p>
                  <p>• <strong className="text-ink">Swain (1997, ACSM) / Firstbeat</strong>：亚极量 %HRR ≈ %VO₂R 修正有效跑力</p>
                  <p>• <strong className="text-ink">Strava GAP (2017) &amp; ITRA 等强距离</strong>：坡度等强配速（GAP）、爬坡/下坡 VAM 与 20K–100K 越野完赛参考</p>
                  <p>• <strong className="text-ink">Friel &amp; Coggan</strong>：效率因子 EF、有氧解耦 Pw:Hr、跑步功率 NP / IF / VI / rTSS</p>
                  <p>• <strong className="text-ink">Banister (1991) &amp; Gabbett (2016)</strong>：指数 TRIMP、ATL/CTL/TSB 与 ACWR 疲劳风险</p>
                  <p>• <strong className="text-ink">Seiler (2010) &amp; Moore (2016)</strong>：80/20 强度意图识别与步频/触地/垂直步幅比经济性</p>
                </div>
              </details>
            </div>

            {/* Block 3: Auxiliary AI Review & Refinement Engine */}
            <div className="rounded-2xl border border-slate-200/90 bg-white p-4 space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-3.5">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-bold text-ink">AI 辅助评价引擎</h3>
                    <StatusPill tone={effectiveCollabMode === "local_only" ? "neutral" : "info"}>
                      {effectiveCollabMode === "local_only" ? "纯本地模式下待命" : "异步协同启用中"}
                    </StatusPill>
                  </div>
                  <p className="mt-0.5 text-xs text-ink-subtle">
                    支持 4 种 AI 渠道独立保存、随时切换；仅在本地算法出分后补充私教复盘，不会上传原始运动文件或 GPS 轨迹。
                  </p>
                </div>

                <div className="grid grid-cols-1 sm:flex sm:flex-wrap items-center gap-2.5 sm:gap-3 w-full sm:w-auto">
                  <label className="flex flex-col sm:flex-row sm:items-center gap-1.5 sm:gap-2 text-xs font-semibold text-ink-muted">
                    <span>辅助 AI 渠道</span>
                    <select
                      aria-label="辅助 AI Provider"
                      className="rounded-xl border border-slate-200 bg-white px-3 py-2 sm:py-1.5 text-base sm:text-xs font-semibold text-ink focus:border-coral focus:outline-none"
                      value={selectedAiActive}
                      onChange={(e) => {
                        const next = e.target.value as AiProviderName;
                        setAI({ ...ai, active: next });
                        setEditingProvider(next);
                      }}
                    >
                      {aiProviders.map((name) => (
                        <option key={name} value={name}>
                          {PROVIDER_META[name].label}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="flex flex-col sm:flex-row sm:items-center gap-1.5 sm:gap-2 text-xs font-semibold text-ink-muted">
                    <span>周期报告专用引擎</span>
                    <select
                      aria-label="周期报告专用 Provider"
                      className="rounded-xl border border-slate-200 bg-white px-3 py-2 sm:py-1.5 text-base sm:text-xs font-semibold text-ink focus:border-coral focus:outline-none"
                      value={ai.report_provider ?? ""}
                      onChange={(e) =>
                        setAI({
                          ...ai,
                          report_provider: e.target.value
                            ? (e.target.value as ProviderName)
                            : null,
                        })
                      }
                    >
                      <option value="">跟随当前算法/协同模式</option>
                      {providers.map((name) => (
                        <option key={name} value={name}>
                          {PROVIDER_META[name].label}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
              </div>

              {effectiveCollabMode === "local_only" && (
                <p className="rounded-xl border border-slate-200/80 bg-slate-50 px-3.5 py-2.5 text-xs text-ink-muted">
                  提示：当前为「纯本地算法」模式，单次跑步评分与复盘不会调用下方 AI Provider；下方配置将保留，切换回前两种 AI 协同模式或为周期报告单独指定 AI 时即刻生效。
                </p>
              )}

              {/* 4-AI-Provider Visual Status Grid */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {aiProviders.map((name) => {
                  const meta = PROVIDER_META[name];
                  const probe = probes.data?.find((p) => p.provider === name);
                  const isActive = selectedAiActive === name;
                  const isEditing = editingProvider === name;
                  return (
                    <button
                      key={name}
                      type="button"
                      onClick={() => setEditingProvider(name)}
                      className={`rounded-xl border p-3.5 text-left transition ${
                        isEditing
                          ? "border-coral bg-coral-soft/45 shadow-card"
                          : "border-slate-200 bg-white hover:border-slate-300"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-bold text-ink">{meta.label}</span>
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
                            {meta.badge}
                          </span>
                        </div>
                        {isActive && (
                          <StatusPill tone={effectiveCollabMode === "local_only" ? "neutral" : "coral"}>
                            {effectiveCollabMode === "local_only" ? "已选辅引擎" : "当前辅引擎"}
                          </StatusPill>
                        )}
                      </div>
                      <p className="mt-1 text-xs text-ink-muted">{meta.desc}</p>
                      <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                        <StatusPill tone={probe?.available ? "success" : "neutral"} dot>
                          {probe?.available ? "已安装 / 可执行" : "未探测 / 待配置"}
                        </StatusPill>
                        <StatusPill tone={probe?.tested ? "success" : "warning"}>
                          {probe?.tested
                            ? `样例通过 · ${probe.latency_s ?? "—"}s`
                            : "样例未验证"}
                        </StatusPill>
                      </div>
                    </button>
                  );
                })}
              </div>

              {/* Editing AI Provider Config Panel */}
              <div className="rounded-2xl border border-slate-200/90 bg-slate-50/60 p-4 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h4 className="text-sm font-bold text-ink">
                      配置 {PROVIDER_META[editingProvider].label}
                      <span className="ml-2 font-mono text-xs font-normal text-ink-subtle">
                        ({editingProvider})
                      </span>
                    </h4>
                    {currentProbe?.executable && (
                      <p className="mt-0.5 font-mono text-[11px] text-ink-subtle">
                        探测路径：{currentProbe.executable}
                      </p>
                    )}
                  </div>
                  {selectedAiActive !== editingProvider && (
                    <button
                      type="button"
                      className="btn-secondary py-1 px-3 text-xs"
                      onClick={() => setAI({ ...ai, active: editingProvider })}
                    >
                      设为辅助 AI 引擎
                    </button>
                  )}
                </div>

                {/* Discovered Models Selector + Manual Override */}
                <div className="rounded-xl border border-slate-200/80 bg-white p-3.5 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <p className="text-xs font-bold text-ink">可用模型与手动覆盖</p>
                      <p className="text-[11px] text-ink-subtle mt-0.5">
                        {capabilities.isLoading
                          ? `正在从本机 ${PROVIDER_META[editingProvider].label} 探测可用模型…`
                          : discoveredModels.length > 0
                            ? `已探测 ${discoveredModels.length} 个可用模型${
                                currentCaps?.source === "local_catalog"
                                  ? "（读取自本机 Codex 目录）"
                                  : currentCaps?.source === "http_api"
                                    ? "（来自接口 /models）"
                                    : "（来自本机 CLI）"
                              }${currentCaps?.cached ? " · 缓存" : ""}`
                            : editingProvider === "llm_api"
                              ? "可直接填写模型名，或点击右侧从接口 /models 拉取列表"
                              : currentCaps?.error || "可直接手填模型名，或点击刷新从本机 CLI 读取"}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="btn-secondary min-h-[34px] sm:min-h-0 py-1 px-2.5 text-xs shrink-0"
                      disabled={refreshingCaps || capabilities.isFetching}
                      onClick={() => void refreshCapabilities()}
                    >
                      <RefreshIcon
                        size={13}
                        className={refreshingCaps || capabilities.isFetching ? "animate-spin" : ""}
                      />
                      {refreshingCaps
                        ? "读取中…"
                        : editingProvider === "llm_api"
                          ? "拉取接口模型"
                          : "刷新模型列表"}
                    </button>
                  </div>

                  {currentCaps?.error && discoveredModels.length === 0 && (
                    <p className="rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-1.5 text-[11px] text-amber-900">
                      {currentCaps.error}
                    </p>
                  )}

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    {discoveredModels.length > 0 && (
                      <label className="block">
                        <span className="field-label">从已探测模型中选择</span>
                        <select
                          aria-label="从已探测模型中选择"
                          className="field-input font-mono text-base sm:text-xs"
                          value={
                            currentProviderCfg.model === ""
                              ? ""
                              : matchedModelOption
                                ? currentProviderCfg.model
                                : "__custom__"
                          }
                          onChange={(e) => {
                            if (e.target.value !== "__custom__") {
                              selectDiscoveredModel(e.target.value);
                            }
                          }}
                        >
                          <option value="">
                            {currentCaps?.default_model
                              ? `使用 CLI 默认（${currentCaps.default_model}）`
                              : "使用 CLI / 接口默认模型"}
                          </option>
                          {currentProviderCfg.model && !matchedModelOption && (
                            <option value="__custom__">
                              自定义：{currentProviderCfg.model}
                            </option>
                          )}
                          {discoveredModels.map((item) => {
                            const suffix =
                              item.label !== item.id ? ` (${item.id})` : "";
                            const ctx = item.context_window
                              ? ` · ${Math.round(item.context_window / 1000)}K`
                              : "";
                            return (
                              <option key={item.id} value={item.id}>
                                {item.label}
                                {suffix}
                                {ctx}
                              </option>
                            );
                          })}
                        </select>
                      </label>
                    )}

                    <label className={`block ${discoveredModels.length === 0 ? "sm:col-span-2" : ""}`}>
                      <span className="field-label">
                        模型名称
                        {discoveredModels.length > 0 && (
                          <span className="ml-1 font-normal text-ink-subtle">（支持手动微调）</span>
                        )}
                      </span>
                      <input
                        className="field-input font-mono text-base sm:text-xs"
                        value={currentProviderCfg.model}
                        placeholder={
                          editingProvider === "llm_api"
                            ? "例如 gpt-4.1-mini / deepseek-chat"
                            : currentCaps?.default_model
                              ? `留空使用默认：${currentCaps.default_model}`
                              : "留空使用 CLI 默认模型"
                        }
                        onChange={(e) => patchProvider("model", e.target.value)}
                      />
                    </label>
                  </div>

                  {matchedModelOption && (matchedModelOption.description || matchedModelOption.context_window) && (
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-ink-muted">
                      {matchedModelOption.context_window && (
                        <span className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-ink">
                          上下文 {Math.round(matchedModelOption.context_window / 1000)}K
                        </span>
                      )}
                      {matchedModelOption.default_effort && (
                        <span className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-ink">
                          默认档位 {matchedModelOption.default_effort}
                        </span>
                      )}
                      {matchedModelOption.description && (
                        <span className="truncate">{matchedModelOption.description}</span>
                      )}
                    </div>
                  )}
                </div>

                {/* First-class Thinking / Reasoning Effort Picker */}
                {availableEfforts.length > 0 && (
                  <div className="rounded-xl border border-slate-200/80 bg-white p-3.5 space-y-2.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-bold text-ink">思考深度</span>
                      {(matchedModelOption?.default_effort || currentCaps?.default_effort) && (
                        <span className="font-mono text-[11px] text-ink-subtle">
                          模型默认：{matchedModelOption?.default_effort || currentCaps?.default_effort}
                        </span>
                      )}
                    </div>

                    <div
                      role="radiogroup"
                      aria-label="思考强度"
                      className="flex flex-wrap gap-1.5"
                    >
                      {(["", ...availableEfforts] as ReasoningEffort[]).map((level) => {
                        const selected = effectiveEffort === level;
                        const meta = REASONING_EFFORT_META[level];
                        return (
                          <button
                            key={level || "default"}
                            type="button"
                            role="radio"
                            aria-checked={selected}
                            onClick={() => setReasoningEffort(level)}
                            className={`inline-flex items-center gap-1 rounded-xl border px-3 py-2 sm:py-1.5 text-xs transition active:scale-[0.98] ${
                              selected
                                ? "border-coral bg-coral-soft font-bold text-coral shadow-card"
                                : "border-slate-200 bg-slate-50/60 font-medium text-ink-muted hover:border-slate-300 hover:bg-white hover:text-ink"
                            }`}
                          >
                            <span>{meta.short}</span>
                            {level && (
                              <span className="font-mono text-[10px] opacity-75">{level}</span>
                            )}
                          </button>
                        );
                      })}
                    </div>

                    <p className="text-[11px] leading-relaxed text-ink-subtle">
                      {(effectiveEffort && matchedModelOption?.effort_descriptions?.[effectiveEffort]) ||
                        REASONING_EFFORT_META[effectiveEffort]?.desc}
                      {editingProvider === "antigravity" &&
                        matchedModelOption?.default_effort &&
                        !effectiveEffort &&
                        `（当前所选模型名称已内置 ${matchedModelOption.default_effort} 档位，保持「默认」即可或点选上方档位显式覆盖）`}
                    </p>
                  </div>
                )}

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                  {editingProvider === "llm_api" ? (
                    <>
                      <label className="block">
                        <span className="field-label">兼容 API Base URL</span>
                        <input
                          className="field-input font-mono text-base sm:text-xs"
                          value={currentProviderCfg.base_url}
                          onChange={(e) => patchProvider("base_url", e.target.value)}
                        />
                        <span className="mt-1.5 flex flex-wrap gap-1">
                          {API_PRESETS.map((preset) => (
                            <button
                              key={preset.label}
                              type="button"
                              onClick={() => patchProvider("base_url", preset.url)}
                              className="rounded-md bg-white border border-slate-200 px-2 py-0.5 text-[10px] text-ink-muted hover:border-coral hover:text-coral"
                            >
                              {preset.label}
                            </button>
                          ))}
                        </span>
                      </label>
                      <div>
                        <label htmlFor="llm-api-key" className="field-label">
                          API Key（本机脱敏保存）
                        </label>
                        <PasswordInput
                          id="llm-api-key"
                          value={currentProviderCfg.api_key}
                          onChange={(v) => patchProvider("api_key", v)}
                          placeholder="sk-..."
                        />
                      </div>
                    </>
                  ) : (
                    <label className="block">
                      <span className="field-label">CLI 可执行路径（留空自动探测 PATH）</span>
                      <input
                        className="field-input font-mono text-base sm:text-xs"
                        placeholder={currentProbe?.executable || "由服务端 PATH 自动探测"}
                        value={currentProviderCfg.executable}
                        onChange={(e) => patchProvider("executable", e.target.value)}
                      />
                    </label>
                  )}

                  {editingProvider === "traecli" && (
                    <label className="block">
                      <span className="field-label">CLI Profile（可选 -p 参数）</span>
                      <input
                        className="field-input font-mono text-base sm:text-xs"
                        value={currentProviderCfg.profile}
                        placeholder="留空忽略用户配置"
                        onChange={(e) => patchProvider("profile", e.target.value)}
                      />
                      {Boolean(currentCaps?.profiles?.length) && (
                        <span className="mt-1.5 flex flex-wrap gap-1">
                          {currentCaps!.profiles.map((prof) => (
                            <button
                              key={prof}
                              type="button"
                              onClick={() => patchProvider("profile", prof)}
                              className="rounded-md bg-white border border-slate-200 px-2 py-0.5 font-mono text-[10px] text-ink-muted hover:border-coral hover:text-coral"
                            >
                              {prof}
                            </button>
                          ))}
                        </span>
                      )}
                    </label>
                  )}

                  {(editingProvider === "traecli" || editingProvider === "codex") && (
                    <label className="block">
                      <span className="field-label">终端输出颜色（可选）</span>
                      <select
                        className="field-input font-mono text-base sm:text-xs"
                        value={(currentProviderCfg.extra_args || []).join(" ")}
                        onChange={(e) =>
                          patchProvider(
                            "extra_args",
                            e.target.value ? e.target.value.split(" ") : []
                          )
                        }
                      >
                        <option value="">使用默认值</option>
                        {["--color never", "--color auto"].map((flag) => (
                          <option key={flag} value={flag}>
                            {flag}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-1">
                  <label className="block">
                    <span className="field-label">超时（秒）</span>
                    <input
                      type="number"
                      min={5}
                      max={1200}
                      className="field-input font-mono tabular-nums"
                      value={currentProviderCfg.timeout_s}
                      onChange={(e) => patchProvider("timeout_s", Number(e.target.value))}
                    />
                  </label>
                  <label className="block">
                    <span className="field-label">串行冷却（秒）</span>
                    <input
                      type="number"
                      step="0.5"
                      min={0}
                      max={120}
                      className="field-input font-mono tabular-nums"
                      value={currentProviderCfg.cooldown_s}
                      onChange={(e) => patchProvider("cooldown_s", Number(e.target.value))}
                    />
                  </label>
                  <label className="block">
                    <span className="field-label">最大重试（0–2）</span>
                    <input
                      type="number"
                      min={0}
                      max={2}
                      className="field-input font-mono tabular-nums"
                      value={currentProviderCfg.retries}
                      onChange={(e) => patchProvider("retries", Number(e.target.value))}
                    />
                  </label>
                  {editingProvider === "llm_api" && (
                    <label className="block">
                      <span className="field-label">温度（Temperature）</span>
                      <input
                        type="number"
                        step="0.1"
                        min={0}
                        max={2}
                        className="field-input font-mono tabular-nums"
                        value={currentProviderCfg.temperature}
                        onChange={(e) => patchProvider("temperature", Number(e.target.value))}
                      />
                    </label>
                  )}
                </div>
              </div>
            </div>

            {/* Coach Persona & Prompt */}
            <div className="space-y-3">
              <p className="text-sm font-bold text-ink">AI 私教人设与附加评价指令</p>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                {COACH_PERSONAS.map((persona) => (
                  <button
                    key={persona.value}
                    type="button"
                    onClick={() => setAI({ ...ai, coach: persona.value })}
                    className={`rounded-xl border p-3 text-left transition ${
                      ai.coach === persona.value
                        ? "border-coral bg-coral-soft/50"
                        : "border-slate-200 bg-white hover:border-slate-300"
                    }`}
                  >
                    <p className="text-xs font-bold text-ink">{persona.title}</p>
                    <p className="mt-1 text-[11px] leading-relaxed text-ink-muted">
                      {persona.desc}
                    </p>
                  </button>
                ))}
              </div>
              <label className="block">
                <span className="field-label">附加自定义评价指令（可选）</span>
                <textarea
                  rows={3}
                  className="field-input"
                  placeholder="例如：更看重夏训心率控制，对高温高湿环境下配速略慢适当宽容…"
                  value={ai.prompt}
                  onChange={(e) => setAI({ ...ai, prompt: e.target.value })}
                />
              </label>
            </div>

            <div className="pt-3 border-t border-slate-100 flex flex-col-reverse sm:flex-row sm:flex-wrap sm:items-center sm:justify-end gap-2.5">
              <button
                type="button"
                className="btn-secondary w-full sm:w-auto"
                disabled={testingAI}
                onClick={async () => {
                  setTestingAI(true);
                  try {
                    await command("真实样例已通过校验", async () => {
                      await saveAI();
                      await api("/ai/providers/test", "POST", { provider: editingProvider });
                    });
                  } finally {
                    setTestingAI(false);
                  }
                }}
              >
                <SparklesIcon size={15} />
                {testingAI ? "正在运行样例校验…" : "保存并测试样例"}
              </button>
              <button
                type="button"
                className="btn-primary w-full sm:w-auto"
                disabled={testingAI}
                onClick={() =>
                  command("算法与引擎配置已保存；新任务立即生效", async () => {
                    await saveAI();
                  })
                }
              >
                <CheckCircleIcon size={15} />
                保存引擎配置
              </button>
            </div>
          </>
        )}

        {/* TAB 3: FEISHU */}
        {tab === "飞书" && (
          <>
            <div className="border-b border-slate-100 pb-4">
              <h2 className="text-base font-bold text-ink">飞书推送与长连接指令</h2>
              <p className="mt-0.5 text-xs text-ink-subtle">
                支持群机器人 Webhook 单向推卡，或自建应用私聊 + WebSocket 长连接收发指令（全程免公网 IP）。
              </p>
            </div>

            {/* Channel Mode Radio Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              {(
                [
                  ["off", "关闭推送", "仅在本地 Web 控制台查看分析结果"],
                  ["webhook", "群机器人 Webhook", "配置最快，支持加签单向推送交互卡片"],
                  ["app_bot", "自建应用私聊", "支持私聊战报卡 + 手机发「同步」指令触发"],
                ] as const
              ).map(([mode, title, desc]) => (
                <button
                  key={mode}
                  type="button"
                  onClick={() => setFeishu({ ...feishu, mode })}
                  className={`rounded-xl border p-3.5 text-left transition ${
                    feishu.mode === mode
                      ? "border-coral bg-coral-soft/50"
                      : "border-slate-200 bg-white hover:border-slate-300"
                  }`}
                >
                  <p className="text-xs font-bold text-ink">{title}</p>
                  <p className="mt-1 text-[11px] leading-relaxed text-ink-muted">{desc}</p>
                </button>
              ))}
            </div>

            {feishu.mode === "webhook" && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5 rounded-2xl border border-slate-200/80 bg-slate-50/60 p-4">
                <div>
                  <label htmlFor="fs-webhook" className="field-label">
                    Webhook 推送地址
                  </label>
                  <PasswordInput
                    id="fs-webhook"
                    value={feishu.webhook}
                    onChange={(v) => setFeishu({ ...feishu, webhook: v })}
                    placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..."
                  />
                </div>
                <div>
                  <label htmlFor="fs-secret" className="field-label">
                    安全加签密钥（可选）
                  </label>
                  <PasswordInput
                    id="fs-secret"
                    value={feishu.signing_secret}
                    onChange={(v) => setFeishu({ ...feishu, signing_secret: v })}
                    placeholder="机器人安全设置中的签名校验密钥"
                  />
                </div>
                <div className="sm:col-span-2">
                  <label htmlFor="fs-dashboard-w" className="field-label">
                    看板详情跳转地址（可选，如局域网或 Tailscale URL）
                  </label>
                  <input
                    id="fs-dashboard-w"
                    className="field-input font-mono text-xs"
                    value={feishu.dashboard_url}
                    placeholder="http://100.x.x.x:8080"
                    onChange={(e) => setFeishu({ ...feishu, dashboard_url: e.target.value })}
                  />
                </div>
              </div>
            )}

            {feishu.mode === "app_bot" && (
              <div className="space-y-4">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5 rounded-2xl border border-slate-200/80 bg-slate-50/60 p-4">
                  <label className="block">
                    <span className="field-label">应用 App ID</span>
                    <input
                      className="field-input font-mono text-xs"
                      value={feishu.app_id}
                      placeholder="cli_xxxxxxxxxxxx"
                      onChange={(e) => setFeishu({ ...feishu, app_id: e.target.value })}
                    />
                  </label>
                  <div>
                    <label htmlFor="fs-app-secret" className="field-label">
                      应用 App Secret
                    </label>
                    <PasswordInput
                      id="fs-app-secret"
                      value={feishu.app_secret}
                      onChange={(v) => setFeishu({ ...feishu, app_secret: v })}
                      placeholder="应用凭证密钥"
                    />
                  </div>
                  <label className="block">
                    <span className="field-label">默认接收人 Open ID</span>
                    <input
                      className="field-input font-mono text-xs"
                      value={feishu.open_id}
                      placeholder="ou_xxxxxxxxxxxx"
                      onChange={(e) => setFeishu({ ...feishu, open_id: e.target.value })}
                    />
                  </label>
                  <label className="block">
                    <span className="field-label">看板详情跳转地址（可选）</span>
                    <input
                      className="field-input font-mono text-xs"
                      value={feishu.dashboard_url}
                      placeholder="http://100.x.x.x:8080"
                      onChange={(e) => setFeishu({ ...feishu, dashboard_url: e.target.value })}
                    />
                  </label>
                </div>

                {/* Long-connection command panel */}
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 space-y-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <ToggleSwitch
                      checked={feishu.ws_enabled}
                      onChange={(checked) => setFeishu({ ...feishu, ws_enabled: checked })}
                      label="启用飞书长连接消息指令（免公网 IP）"
                      description="在飞书开发者后台开启「使用长连接接收事件」，订阅 im.message.receive_v1 并发布版本"
                    />
                  </div>

                  <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
                    <span>支持指令：</span>
                    {["同步", "sync", "拉取最新", "状态", "status", "周报", "weekly", "帮助", "help"].map((cmd) => (
                      <code
                        key={cmd}
                        className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-ink"
                      >
                        {cmd}
                      </code>
                    ))}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    <label className="block sm:col-span-2">
                      <span className="field-label">
                        允许发送指令的用户 Open ID 白名单（每行一个）
                      </span>
                      <textarea
                        rows={3}
                        className="field-input font-mono text-xs"
                        placeholder="ou_xxxxxxxxxxxxxxxx"
                        value={whitelistText}
                        onChange={(e) => setWhitelistText(e.target.value)}
                      />
                    </label>
                    <label className="block">
                      <span className="field-label">防连点冷却（秒）</span>
                      <input
                        type="number"
                        min={1}
                        max={86400}
                        className="field-input font-mono tabular-nums"
                        value={feishu.cooldown_s}
                        onChange={(e) => setFeishu({ ...feishu, cooldown_s: Number(e.target.value) })}
                      />
                      <span className="mt-1 block text-[11px] text-ink-subtle">
                        默认 120 秒，防止重复触发佳明拉取
                      </span>
                    </label>
                  </div>
                </div>
              </div>
            )}

            {/* Weekly / Monthly Scheduled Periodic Report Push (Default OFF) */}
            <div className="rounded-2xl border border-slate-200/90 bg-slate-50/50 p-4 space-y-4">
              <div className="flex items-center gap-2">
                <CalendarIcon size={16} className="text-coral" />
                <div>
                  <h3 className="text-xs font-bold text-ink">周报 / 月报定时自动生成与推卡</h3>
                  <p className="text-[11px] text-ink-subtle">
                    默认关闭，开启后按计划自动汇总并推送，不影响日常同步。
                  </p>
                </div>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="rounded-xl border border-slate-200/80 bg-white p-3.5 space-y-3">
                  <ToggleSwitch
                    checked={Boolean(feishu.weekly_report_enabled)}
                    onChange={(checked) =>
                      setFeishu({ ...feishu, weekly_report_enabled: checked })
                    }
                    label="启用定时周报推送"
                    description="自动汇总本周训练量、80/20 强度与 AI 复盘"
                  />
                  <div className="grid grid-cols-2 gap-2.5">
                    <label className="block">
                      <span className="field-label">每周推送日</span>
                      <select
                        className="field-input text-xs py-1.5"
                        value={feishu.weekly_report_day || "sun"}
                        disabled={!feishu.weekly_report_enabled}
                        onChange={(e) =>
                          setFeishu({
                            ...feishu,
                            weekly_report_day: e.target.value as Settings["feishu"]["weekly_report_day"],
                          })
                        }
                      >
                        {WEEKDAY_OPTIONS.map((opt) => (
                          <option key={opt.value} value={opt.value}>
                            {opt.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="block">
                      <span className="field-label">推送时间</span>
                      <input
                        type="time"
                        className="field-input text-xs py-1.5 font-mono"
                        value={feishu.weekly_report_time || "21:00"}
                        disabled={!feishu.weekly_report_enabled}
                        onChange={(e) =>
                          setFeishu({ ...feishu, weekly_report_time: e.target.value })
                        }
                      />
                    </label>
                  </div>
                </div>

                <div className="rounded-xl border border-slate-200/80 bg-white p-3.5 space-y-3">
                  <ToggleSwitch
                    checked={Boolean(feishu.monthly_report_enabled)}
                    onChange={(checked) =>
                      setFeishu({ ...feishu, monthly_report_enabled: checked })
                    }
                    label="启用定时月报推送"
                    description="自动汇总上个完整自然月的趋势与备赛节奏"
                  />
                  <div className="grid grid-cols-2 gap-2.5">
                    <label className="block">
                      <span className="field-label">每月几号（1–28）</span>
                      <input
                        type="number"
                        min={1}
                        max={28}
                        className="field-input text-xs py-1.5 font-mono"
                        value={feishu.monthly_report_day ?? 1}
                        disabled={!feishu.monthly_report_enabled}
                        onChange={(e) =>
                          setFeishu({
                            ...feishu,
                            monthly_report_day: Math.max(1, Math.min(28, Number(e.target.value) || 1)),
                          })
                        }
                      />
                    </label>
                    <label className="block">
                      <span className="field-label">推送时间</span>
                      <input
                        type="time"
                        className="field-input text-xs py-1.5 font-mono"
                        value={feishu.monthly_report_time || "09:00"}
                        disabled={!feishu.monthly_report_enabled}
                        onChange={(e) =>
                          setFeishu({ ...feishu, monthly_report_time: e.target.value })
                        }
                      />
                    </label>
                  </div>
                </div>
              </div>
            </div>

            <div className="pt-3 border-t border-slate-100 flex flex-col-reverse sm:flex-row sm:flex-wrap sm:items-center sm:justify-end gap-2.5">
              <button
                type="button"
                className="btn-secondary w-full sm:w-auto"
                disabled={feishu.mode === "off"}
                onClick={() =>
                  command("测试卡已入发件箱，请前往同步中心查看投递状态", async () => {
                    await saveFeishu();
                    await api("/feishu/test-card", "POST");
                  })
                }
              >
                <SendIcon size={14} />
                保存并发送测试卡
              </button>
              <button
                type="button"
                className="btn-primary w-full sm:w-auto"
                onClick={() =>
                  command("飞书配置已保存", async () => {
                    await saveFeishu();
                  })
                }
              >
                <CheckCircleIcon size={15} />
                保存飞书配置
              </button>
            </div>
          </>
        )}

        {/* TAB 4: SYSTEM HEALTH & DIAGNOSTICS */}
        {tab === "系统" && (
          <>
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
              <div className="flex-1 min-w-[240px]">
                <h2 className="text-base font-bold text-ink">本机运行状态与存储</h2>
                <p className="mt-0.5 text-xs text-ink-subtle">
                  服务运行在本机，导出的诊断信息已自动去除密码、密钥与位置隐私。
                </p>
              </div>
              <a
                href={prefix + "/diagnostics"}
                download="chasqui-diagnostics.json"
                className="btn-primary shrink-0"
              >
                <DownloadIcon size={15} />
                导出诊断信息
              </a>
            </div>

            {!diag.data ? (
              <p className="py-6 text-center text-sm text-ink-subtle">正在采集本机运行状态…</p>
            ) : (
              <div className="space-y-5">
                {/* Health KPI Row */}
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3.5">
                    <span className="text-[11px] text-ink-subtle">服务状态</span>
                    <div className="mt-1">
                      <StatusPill tone="success" dot>
                        运行正常 · v{diag.data.health.version}
                      </StatusPill>
                    </div>
                  </div>
                  <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3.5">
                    <span className="text-[11px] text-ink-subtle">本地数据库</span>
                    <div className="mt-1">
                      <StatusPill
                        tone={
                          ["ok", "sqlite-wal"].includes(diag.data.health.database)
                            ? "success"
                            : "warning"
                        }
                        dot
                      >
                        {["ok", "sqlite-wal"].includes(diag.data.health.database)
                          ? "运行正常"
                          : diag.data.health.database}
                      </StatusPill>
                    </div>
                  </div>
                  <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3.5">
                    <span className="text-[11px] text-ink-subtle">磁盘剩余可用</span>
                    <p className="mt-1 font-mono text-sm font-bold text-ink tabular-nums">
                      {formatBytes(diag.data.health.free_bytes)}
                    </p>
                  </div>
                  <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3.5">
                    <span className="text-[11px] text-ink-subtle">飞书长连接</span>
                    <div className="mt-1">
                      <StatusPill tone={statusTone(diag.data.ws)} dot>
                        {WS_STATUS_LABELS[diag.data.ws] ?? diag.data.ws}
                      </StatusPill>
                    </div>
                  </div>
                </div>

                {/* Storage breakdown */}
                <div className="rounded-2xl border border-slate-200/80 bg-white p-4 space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-bold text-ink">本地数据目录占用分布</h3>
                    <span className="font-mono text-xs text-ink-muted tabular-nums">
                      合计 {formatBytes(storageEntries.reduce((s, e) => s + e.bytes, 0))}
                    </span>
                  </div>

                  {/* Stacked SVG proportional bar */}
                  <div className="w-full overflow-hidden rounded-full bg-slate-100">
                    <svg
                      viewBox="0 0 100 8"
                      preserveAspectRatio="none"
                      className="block w-full"
                      height={8}
                      aria-hidden="true"
                    >
                      {(() => {
                        let cursor = 0;
                        return storageEntries.map((item) => {
                          const x = cursor;
                          cursor += item.pct;
                          return (
                            <rect
                              key={item.key}
                              x={x}
                              y={0}
                              width={item.pct}
                              height={8}
                              fill={item.color}
                            />
                          );
                        });
                      })()}
                    </svg>
                  </div>

                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                    {storageEntries.map((item) => (
                      <div key={item.key} className="rounded-xl bg-slate-50 p-3">
                        <span className="text-[11px] text-ink-subtle">{item.label}</span>
                        <p className="mt-0.5 font-mono text-sm font-bold text-ink tabular-nums">
                          {formatBytes(item.bytes)}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Full Server Data Migration (Export / Import) */}
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 sm:p-5 space-y-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="flex items-start gap-2.5 min-w-0 flex-1">
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-road-soft text-road">
                        <ServerIcon size={16} />
                      </span>
                      <div className="min-w-0">
                        <h3 className="text-sm font-bold text-ink">全量数据迁移</h3>
                        <p className="text-xs text-ink-subtle mt-0.5 leading-relaxed">
                          更换服务器或备份整机数据时，可导出单个压缩文件，在新服务器手动上传即可完整还原。
                        </p>
                      </div>
                    </div>
                    <StatusPill tone="info" className="shrink-0">
                      离线文件迁移
                    </StatusPill>
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
                    {/* Export column */}
                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-4 flex flex-col justify-between gap-3.5">
                      <div className="space-y-3">
                        <div className="flex items-center justify-between gap-2">
                          <h4 className="text-xs font-bold text-ink">导出迁移包</h4>
                          <span className="text-[11px] font-mono text-ink-subtle">.zip</span>
                        </div>
                        <p className="text-xs text-ink-muted leading-relaxed">
                          打包全部跑步记录、原始运动文件、历史评分、周期复盘及个人配置；不会包含本机控制台访问密码。
                        </p>
                        <div className="rounded-xl border border-slate-200/80 bg-white p-3">
                          <ToggleSwitch
                            checked={exportIncludeCreds}
                            onChange={setExportIncludeCreds}
                            disabled={exportingBackup}
                            label="同时导出佳明、AI 与飞书密钥"
                            description="开启后在新服务器导入即可直接恢复同步与推送；仅做数据归档时可关闭。"
                          />
                        </div>
                      </div>

                      <div className="space-y-2.5">
                        {lastExport && (
                          <div className="rounded-xl border border-emerald-200 bg-emerald-50/70 px-3 py-2 text-[11px] text-emerald-900 leading-relaxed">
                            已导出{" "}
                            <strong className="font-mono break-all">{lastExport.filename}</strong>
                            <span className="inline-block whitespace-nowrap ml-1">
                              （{formatBytes(lastExport.size_bytes)} · {lastExport.counts.activities}{" "}
                              条记录）
                            </span>
                          </div>
                        )}
                        <button
                          type="button"
                          className="btn-primary w-full"
                          disabled={exportingBackup || uploadingBackup || restoringBackup}
                          onClick={handleExportBackup}
                        >
                          <DownloadIcon size={15} />
                          {exportingBackup ? "正在打包迁移文件…" : "打包并导出迁移包"}
                        </button>
                      </div>
                    </div>

                    {/* Import column */}
                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-4 flex flex-col justify-between gap-3.5">
                      <div className="space-y-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <h4 className="text-xs font-bold text-ink">导入迁移包</h4>
                          <span className="text-[11px] text-ink-subtle">先核对再覆盖</span>
                        </div>
                        <p className="text-xs text-ink-muted leading-relaxed">
                          上传旧服务器导出的迁移包，核对数据条目后一键替换本机数据；当前访问密码保持不变。
                        </p>
                      </div>

                      <div>
                        <input
                          ref={backupInputRef}
                          id="backup-upload-input"
                          type="file"
                          accept=".zip,application/zip"
                          className="sr-only"
                          disabled={uploadingBackup || restoringBackup || exportingBackup}
                          onChange={(e) => handleBackupFileSelected(e.target.files?.[0])}
                        />
                        <label
                          htmlFor="backup-upload-input"
                          onDragOver={(e) => {
                            e.preventDefault();
                            if (!uploadingBackup && !restoringBackup) setDragOverBackup(true);
                          }}
                          onDragLeave={() => setDragOverBackup(false)}
                          onDrop={(e) => {
                            e.preventDefault();
                            setDragOverBackup(false);
                            const file = e.dataTransfer.files?.[0];
                            if (file) void handleBackupFileSelected(file);
                          }}
                          className={`flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-4 py-5 text-center transition ${
                            uploadingBackup || restoringBackup || exportingBackup
                              ? "border-slate-200 bg-white/60 opacity-70 cursor-not-allowed"
                              : dragOverBackup
                                ? "border-coral bg-coral-soft/50 cursor-pointer"
                                : "border-slate-300 bg-white hover:border-coral/70 hover:bg-coral-soft/20 cursor-pointer"
                          }`}
                        >
                          {uploadingBackup ? (
                            <div className="w-full space-y-2">
                              <p className="text-xs font-semibold text-ink">
                                {backupUploadProgress &&
                                backupUploadProgress.loaded >= backupUploadProgress.total
                                  ? "文件已上传，正在校验完整性…"
                                  : "正在上传迁移包…"}
                              </p>
                              <ProgressBar
                                value={backupUploadProgress?.loaded ?? 0}
                                max={backupUploadProgress?.total ?? 100}
                                tone="coral"
                                indeterminate={Boolean(
                                  backupUploadProgress &&
                                    backupUploadProgress.loaded >= backupUploadProgress.total
                                )}
                              />
                              {backupUploadProgress && (
                                <p className="font-mono text-[11px] text-ink-subtle tabular-nums">
                                  {formatBytes(backupUploadProgress.loaded)} /{" "}
                                  {formatBytes(backupUploadProgress.total)}
                                </p>
                              )}
                            </div>
                          ) : (
                            <>
                              <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-100 text-ink mb-2">
                                <UploadIcon size={18} />
                              </span>
                              <span className="text-xs font-semibold text-ink">
                                点击选择或拖入迁移包（.zip）
                              </span>
                              <span className="mt-1 text-[11px] text-ink-subtle">
                                上传后先展示数据清单，不会立即覆盖现有记录
                              </span>
                            </>
                          )}
                        </label>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Confirm Restore BottomSheet */}
                <BottomSheet
                  open={Boolean(stagedBackup)}
                  onClose={handleCancelStaged}
                  title="确认导入全量迁移包"
                  subtitle={
                    stagedBackup
                      ? `导出于 ${formatDateTime(stagedBackup.created_at)} · ${formatBytes(stagedBackup.size_bytes)}${stagedBackup.app_version ? ` · v${stagedBackup.app_version}` : ""}`
                      : undefined
                  }
                  icon={<ServerIcon size={18} className="text-road" />}
                  maxWidthClass="md:max-w-lg"
                  historyKey="backup-restore"
                  role="alertdialog"
                  footer={
                    <div className="flex flex-col-reverse sm:flex-row sm:items-center sm:justify-end gap-2.5">
                      <button
                        type="button"
                        className="btn-secondary w-full sm:w-auto"
                        disabled={restoringBackup}
                        onClick={handleCancelStaged}
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        className="btn-coral w-full sm:w-auto"
                        disabled={restoringBackup}
                        onClick={handleConfirmRestore}
                      >
                        <UploadIcon size={14} />
                        {restoringBackup ? "正在安全导入…" : "确认覆盖并导入"}
                      </button>
                    </div>
                  }
                >
                  {stagedBackup && (
                    <div className="space-y-4">
                      <div>
                        <p className="text-xs font-semibold text-ink mb-2">迁移包数据清单</p>
                        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                          <div className="rounded-xl bg-slate-50 border border-slate-100 p-2.5 text-center">
                            <span className="block text-[11px] text-ink-subtle">跑步记录</span>
                            <span className="mt-0.5 block font-mono text-base font-bold text-ink tabular-nums">
                              {stagedBackup.counts.activities}
                            </span>
                          </div>
                          <div className="rounded-xl bg-slate-50 border border-slate-100 p-2.5 text-center">
                            <span className="block text-[11px] text-ink-subtle">已评分</span>
                            <span className="mt-0.5 block font-mono text-base font-bold text-ink tabular-nums">
                              {stagedBackup.counts.evaluations}
                            </span>
                          </div>
                          <div className="rounded-xl bg-slate-50 border border-slate-100 p-2.5 text-center">
                            <span className="block text-[11px] text-ink-subtle">周期复盘</span>
                            <span className="mt-0.5 block font-mono text-base font-bold text-ink tabular-nums">
                              {stagedBackup.counts.periodic_reports}
                            </span>
                          </div>
                          <div className="rounded-xl bg-slate-50 border border-slate-100 p-2.5 text-center">
                            <span className="block text-[11px] text-ink-subtle">原始文件</span>
                            <span className="mt-0.5 block font-mono text-base font-bold text-ink tabular-nums">
                              {stagedBackup.counts.raw_fit_files}
                            </span>
                          </div>
                        </div>
                      </div>

                      <div className="rounded-xl border border-amber-200 bg-amber-50/80 p-3 flex items-start gap-2.5 text-xs text-amber-950 leading-relaxed">
                        <AlertCircleIcon size={16} className="mt-0.5 text-amber-600 shrink-0" />
                        <div className="space-y-1">
                          <p className="font-semibold">导入前请确认</p>
                          {stagedBackup.current_counts.activities > 0 ? (
                            <p>
                              当前服务器已有{" "}
                              <strong className="font-mono">
                                {stagedBackup.current_counts.activities}
                              </strong>{" "}
                              条跑步记录和{" "}
                              <strong className="font-mono">
                                {stagedBackup.current_counts.periodic_reports}
                              </strong>{" "}
                              份周期复盘。继续导入将用迁移包完全替换现有数据；本机控制台访问密码会继续保留，不会退出登录。
                            </p>
                          ) : (
                            <p>
                              当前服务器暂无跑步记录，导入后将完整还原迁移包内的所有记录与配置；本机控制台访问密码会继续保留。
                            </p>
                          )}
                        </div>
                      </div>

                      {stagedBackup.includes_credentials ? (
                        <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-3.5">
                          <ToggleSwitch
                            checked={restoreIncludeCreds}
                            onChange={setRestoreIncludeCreds}
                            disabled={restoringBackup}
                            label="同时恢复佳明、AI 与飞书密钥"
                            description="关闭时将保留当前服务器已配置的外部服务密钥。"
                          />
                        </div>
                      ) : (
                        <p className="rounded-xl border border-slate-200/80 bg-slate-50/70 px-3.5 py-2.5 text-xs text-ink-muted">
                          此迁移包未包含外部服务密钥，导入后将保留当前服务器现有的密钥配置。
                        </p>
                      )}
                    </div>
                  )}
                </BottomSheet>

                {/* Single-User Web Password & LAN Security Panel */}
                <div className="rounded-2xl border border-slate-200/90 bg-white p-4 sm:p-5 space-y-4">
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-start gap-2.5 min-w-0 flex-1">
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-coral-soft text-coral">
                        <LockIcon size={16} />
                      </span>
                      <div className="min-w-0">
                        <h3 className="text-sm font-bold text-ink">访问密码保护</h3>
                        <p className="text-xs text-ink-subtle mt-0.5">
                          在局域网或远程访问时建议开启；修改密码或退出后，其他设备需重新登录。
                        </p>
                      </div>
                    </div>
                    <StatusPill tone={authSession.data?.enabled ? "success" : "neutral"} dot className="shrink-0">
                      {authSession.data?.enabled ? "密码保护已开启" : "仅本机免密访问"}
                    </StatusPill>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    {authSession.data?.enabled && (
                      <div>
                        <label htmlFor="auth-current-pwd" className="field-label">
                          当前密码
                        </label>
                        <PasswordInput
                          id="auth-current-pwd"
                          value={currentPwd}
                          onChange={setCurrentPwd}
                          placeholder="输入当前访问密码"
                        />
                      </div>
                    )}
                    <div>
                      <label htmlFor="auth-new-pwd" className="field-label">
                        {authSession.data?.enabled ? "新访问密码（≥ 8 位）" : "设置访问密码（≥ 8 位）"}
                      </label>
                      <PasswordInput
                        id="auth-new-pwd"
                        value={newPwd}
                        onChange={setNewPwd}
                        placeholder="至少 8 位字符"
                      />
                    </div>
                    <div>
                      <label htmlFor="auth-confirm-pwd" className="field-label">
                        确认新密码
                      </label>
                      <PasswordInput
                        id="auth-confirm-pwd"
                        value={confirmPwd}
                        onChange={setConfirmPwd}
                        placeholder="再次输入新密码"
                      />
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <p className="text-[11px] text-ink-subtle">
                      远程访问建议通过 Tailscale 或 HTTPS 反向代理接入本机服务。
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      {authSession.data?.enabled && (
                        <>
                          <button
                            type="button"
                            className="btn-secondary py-1.5 px-3 text-xs"
                            onClick={() =>
                              command("已作废全部会话并退出登录", async () => {
                                await api("/auth/logout", "POST");
                                window.location.reload();
                              })
                            }
                          >
                            <LogOutIcon size={13} />
                            退出全部设备
                          </button>
                          <button
                            type="button"
                            className="btn-danger py-1.5 px-3 text-xs"
                            disabled={!currentPwd}
                            onClick={() =>
                              command("已关闭控制台密码保护", async () => {
                                await api("/auth/password", "PUT", {
                                  enabled: false,
                                  current_password: currentPwd,
                                });
                                setCurrentPwd("");
                                setNewPwd("");
                                setConfirmPwd("");
                              })
                            }
                          >
                            关闭密码保护
                          </button>
                        </>
                      )}
                      <button
                        type="button"
                        className="btn-primary py-1.5 px-3.5 text-xs"
                        disabled={!newPwd || newPwd.length < 8}
                        onClick={() =>
                          command(
                            authSession.data?.enabled
                              ? "访问密码已更新，旧设备 Cookie 已作废"
                              : "控制台访问密码已启用",
                            async () => {
                              if (newPwd !== confirmPwd) {
                                throw new Error("两次输入的新密码不一致");
                              }
                              await api("/auth/password", "PUT", {
                                enabled: true,
                                new_password: newPwd,
                                current_password: currentPwd || null,
                              });
                              setCurrentPwd("");
                              setNewPwd("");
                              setConfirmPwd("");
                            }
                          )
                        }
                      >
                        <LockIcon size={13} />
                        {authSession.data?.enabled ? "更新访问密码" : "启用访问密码"}
                      </button>
                    </div>
                  </div>
                </div>

                {/* Task breakdown & recent sanitized events */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <div className="rounded-2xl border border-slate-200/80 bg-white p-4 space-y-2.5">
                    <h3 className="text-xs font-bold text-ink">历史任务状态统计</h3>
                    {diag.data.tasks.length === 0 ? (
                      <p className="text-xs text-ink-subtle">暂无任务记录</p>
                    ) : (
                      <div className="flex flex-wrap gap-2">
                        {diag.data.tasks.map((t) => (
                          <StatusPill key={t.status} tone={statusTone(t.status)} dot>
                            {STATES[t.status] ?? t.status} · {t.count}
                          </StatusPill>
                        ))}
                      </div>
                    )}
                  </div>

                  <div className="rounded-2xl border border-slate-200/80 bg-slate-50/70 p-4 flex items-start gap-2.5 text-xs text-ink-muted">
                    <ShieldIcon size={16} className="mt-0.5 text-emerald-600" />
                    <div className="space-y-1 leading-relaxed">
                      <p className="font-bold text-ink">本机隐私保护</p>
                      <p>
                        所有跑步记录、GPS 轨迹与账号凭据均仅保存在本机受限目录中，不会上传到第三方云端。
                      </p>
                    </div>
                  </div>
                </div>

                {diag.data.recent_events.length > 0 && (
                  <details className="rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs">
                    <summary className="cursor-pointer font-semibold text-ink-muted">
                      查看近期运行记录（{diag.data.recent_events.length} 条）
                    </summary>
                    <div className="mt-3 max-h-56 overflow-y-auto thin-scroll space-y-1.5 text-[11px]">
                      {diag.data.recent_events.map((ev, idx) => {
                        let summaryText = ev.payload_json;
                        let stageLabel = formatTaskStage(ev.event_type);
                        try {
                          const parsed = JSON.parse(ev.payload_json) as Record<string, unknown>;
                          if (parsed.stage) stageLabel = formatTaskStage(String(parsed.stage));
                          if (parsed.message) summaryText = String(parsed.message);
                          else if (parsed.status) summaryText = STATES[String(parsed.status)] ?? String(parsed.status);
                        } catch {
                          // keep fallback text
                        }
                        return (
                          <div
                            key={idx}
                            className="flex items-start gap-2 border-b border-slate-100 pb-1.5"
                          >
                            <span className="font-mono text-ink-subtle shrink-0 tabular-nums">
                              {formatDateTime(ev.created_at)}
                            </span>
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-ink shrink-0">
                              {stageLabel}
                            </span>
                            <span className="text-ink-muted break-words">{summaryText}</span>
                          </div>
                        );
                      })}
                    </div>
                  </details>
                )}
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}
