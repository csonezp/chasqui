import { useEffect, useState, type ReactNode } from "react";
import { AlertCircleIcon, CheckCircleIcon, CloseIcon, EyeIcon, EyeOffIcon } from "./Icons";

export type Tone = "neutral" | "success" | "warning" | "danger" | "info" | "coral" | "road" | "trail";

const TONE_STYLES: Record<Tone, string> = {
  neutral: "bg-slate-100 text-slate-700 border-slate-200",
  success: "bg-emerald-50 text-emerald-700 border-emerald-200",
  warning: "bg-amber-50 text-amber-800 border-amber-200",
  danger: "bg-rose-50 text-rose-700 border-rose-200",
  info: "bg-blue-50 text-blue-700 border-blue-200",
  coral: "bg-coral-soft text-coral border-coral-border",
  road: "bg-road-soft text-road border-road-border",
  trail: "bg-trail-soft text-trail border-trail-border",
};

const DOT_STYLES: Record<Tone, string> = {
  neutral: "bg-slate-400",
  success: "bg-emerald-500",
  warning: "bg-amber-500",
  danger: "bg-rose-500",
  info: "bg-blue-500",
  coral: "bg-coral",
  road: "bg-road",
  trail: "bg-trail",
};

export function StatusPill({
  tone = "neutral",
  dot = false,
  pulse = false,
  children,
  className = "",
}: {
  tone?: Tone;
  dot?: boolean;
  pulse?: boolean;
  children: ReactNode;
  className?: string;
}) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium whitespace-nowrap ${TONE_STYLES[tone]} ${className}`}
    >
      {dot && (
        <span
          className={`h-1.5 w-1.5 rounded-full ${DOT_STYLES[tone]} ${pulse ? "animate-pulse-dot" : ""}`}
        />
      )}
      {children}
    </span>
  );
}

export function statusTone(status: string): Tone {
  switch (status) {
    case "completed":
    case "ready":
    case "sent":
    case "online":
      return "success";
    case "running":
    case "queued":
    case "sending":
    case "connecting":
      return "info";
    case "paused":
    case "interrupted":
    case "pending_ai":
    case "pending":
    case "uncertain":
    case "reconnecting":
      return "warning";
    case "failed":
    case "conflict":
    case "error":
      return "danger";
    default:
      return "neutral";
  }
}

export function subtypeTone(subtype: string): Tone {
  switch (subtype) {
    case "road_run":
      return "road";
    case "trail_run":
      return "trail";
    case "track_run":
      return "coral";
    default:
      return "neutral";
  }
}

const BAR_FILL: Record<Tone, string> = {
  neutral: "#64748B",
  success: "#10B981",
  warning: "#F59E0B",
  danger: "#EF4444",
  info: "#2563EB",
  coral: "#E85D3F",
  road: "#2563EB",
  trail: "#0D9488",
};

/** CSP-safe horizontal bar rendered via SVG geometry (zero inline CSS styles). */
export function ProgressBar({
  value,
  max = 100,
  tone = "coral",
  height = 8,
  indeterminate = false,
  className = "",
}: {
  value: number;
  max?: number;
  tone?: Tone;
  height?: number;
  indeterminate?: boolean;
  className?: string;
}) {
  const safeMax = max > 0 ? max : 100;
  const pct = indeterminate ? 38 : Math.max(0, Math.min(100, (value / safeMax) * 100));
  return (
    <div className={`w-full overflow-hidden rounded-full bg-slate-100 ${className}`}>
      <svg
        viewBox={`0 0 100 ${height}`}
        preserveAspectRatio="none"
        className={`block w-full ${indeterminate ? "animate-pulse" : ""}`}
        height={height}
        aria-hidden="true"
      >
        <rect
          x={0}
          y={0}
          width={pct}
          height={height}
          rx={height / 2}
          fill={BAR_FILL[tone]}
        />
      </svg>
    </div>
  );
}

export function ToggleSwitch({
  checked,
  onChange,
  label,
  description,
  disabled = false,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  description?: string;
  disabled?: boolean;
}) {
  return (
    <label
      className={`flex items-start gap-3 select-none ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
    >
      <span className="relative mt-0.5 inline-flex shrink-0 items-center">
        <input
          type="checkbox"
          className="peer sr-only"
          checked={checked}
          disabled={disabled}
          onChange={(e) => onChange(e.target.checked)}
        />
        <span className="h-5 w-9 rounded-full bg-slate-200 transition peer-checked:bg-coral peer-focus-visible:ring-2 peer-focus-visible:ring-coral/30" />
        <span className="pointer-events-none absolute left-0.5 h-4 w-4 rounded-full bg-white shadow-sm transition-transform peer-checked:translate-x-4" />
      </span>
      <span className="text-sm leading-snug">
        <span className="block font-medium text-ink">{label}</span>
        {description && <span className="block text-xs text-ink-subtle mt-0.5">{description}</span>}
      </span>
    </label>
  );
}

export function PasswordInput({
  value,
  onChange,
  placeholder,
  autoComplete = "off",
  id,
}: {
  value: string;
  onChange: (val: string) => void;
  placeholder?: string;
  autoComplete?: string;
  id?: string;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="relative">
      <input
        id={id}
        type={visible ? "text" : "password"}
        className="field-input pr-10 font-mono text-xs"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        autoComplete={autoComplete}
      />
      <button
        type="button"
        tabIndex={-1}
        aria-label={visible ? "隐藏内容" : "显示内容"}
        onClick={() => setVisible((v) => !v)}
        className="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
      >
        {visible ? <EyeOffIcon size={15} /> : <EyeIcon size={15} />}
      </button>
    </div>
  );
}

export function Toast({
  message,
  isError,
  onClose,
}: {
  message: string;
  isError: boolean;
  onClose: () => void;
}) {
  useEffect(() => {
    if (!message || isError) return;
    const timer = window.setTimeout(onClose, 5500);
    return () => window.clearTimeout(timer);
  }, [message, isError, onClose]);

  if (!message) return null;
  return (
    <div className="fixed bottom-5 left-1/2 -translate-x-1/2 z-50 max-w-md w-[calc(100vw-2rem)] sm:w-auto">
      <aside
        role="status"
        className={`flex items-start gap-3 rounded-2xl border px-4 py-3 shadow-float backdrop-blur-sm ${
          isError
            ? "border-rose-200 bg-rose-50/95 text-rose-900"
            : "border-emerald-200 bg-emerald-50/95 text-emerald-950"
        }`}
      >
        {isError ? (
          <AlertCircleIcon size={18} className="mt-0.5 text-rose-600" />
        ) : (
          <CheckCircleIcon size={18} className="mt-0.5 text-emerald-600" />
        )}
        <p className="text-sm font-medium leading-snug flex-1">{message}</p>
        <button
          type="button"
          aria-label="关闭提示"
          onClick={onClose}
          className="rounded-lg p-0.5 opacity-60 transition hover:opacity-100"
        >
          <CloseIcon size={15} />
        </button>
      </aside>
    </div>
  );
}

export function ConfirmModal({
  open,
  title,
  description,
  confirmLabel = "确认执行",
  danger = false,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: string;
  description: string;
  confirmLabel?: string;
  danger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onCancel]);

  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/45 p-4 backdrop-blur-[2px]"
      onClick={onCancel}
    >
      <div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-modal-title"
        className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-6 shadow-float"
        onClick={(e) => e.stopPropagation()}
      >
        <h3 id="confirm-modal-title" className="text-base font-bold text-ink">
          {title}
        </h3>
        <p className="mt-2 text-sm leading-relaxed text-ink-muted">{description}</p>
        <div className="mt-5 flex items-center justify-end gap-2.5">
          <button type="button" className="btn-secondary" onClick={onCancel}>
            取消
          </button>
          <button
            type="button"
            className={danger ? "btn-coral" : "btn-primary"}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 bg-slate-50/70 px-6 py-10 text-center">
      <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-2xl bg-white text-slate-400 shadow-card border border-slate-200/80">
        {icon}
      </div>
      <p className="text-sm font-semibold text-ink">{title}</p>
      {description && <p className="mt-1 max-w-sm text-xs text-ink-subtle">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
