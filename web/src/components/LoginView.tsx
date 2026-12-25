import { useState, type FormEvent } from "react";
import { api } from "../api";
import { AlertCircleIcon, LockIcon, ShieldIcon } from "./Icons";
import { PasswordInput } from "./UiPrimitives";

export default function LoginView({ onSuccess }: { onSuccess: () => void }) {
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!password || submitting) return;
    setSubmitting(true);
    setError("");
    try {
      await api("/auth/login", "POST", { password });
      setPassword("");
      onSuccess();
    } catch (err) {
      setError(err instanceof Error ? err.message : "访问密码验证失败");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="min-h-screen bg-canvas flex flex-col items-center justify-center p-4">
      <div className="w-full max-w-md space-y-6">
        <div className="flex flex-col items-center text-center">
          <img
            src="/chasqui-lockup.svg"
            alt="Chasqui"
            width={168}
            height={48}
            className="h-11 w-auto"
          />
          <p className="mt-2.5 text-xs font-mono tracking-wider uppercase text-ink-subtle">
            LOCAL RUNNING TELEMETRY CONSOLE
          </p>
        </div>

        <form
          onSubmit={handleSubmit}
          className="surface-card p-6 sm:p-7 space-y-5 shadow-float border-slate-200/90"
        >
          <div className="flex items-center gap-3">
            <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-coral-soft text-coral">
              <LockIcon size={18} />
            </span>
            <div>
              <h1 className="text-base font-bold text-ink">控制台访问认证</h1>
              <p className="text-xs text-ink-subtle mt-0.5">
                本实例已开启单用户密码保护，请验证后查看本地训练数据
              </p>
            </div>
          </div>

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-800"
            >
              <AlertCircleIcon size={15} className="mt-0.5 text-rose-600" />
              <span>{error}</span>
            </div>
          )}

          <div>
            <label htmlFor="console-login-password" className="field-label">
              访问密码
            </label>
            <PasswordInput
              id="console-login-password"
              value={password}
              onChange={setPassword}
              autoComplete="current-password"
              placeholder="输入控制台访问密码"
            />
          </div>

          <button
            type="submit"
            disabled={!password || submitting}
            className="btn-coral w-full py-2.5"
          >
            <LockIcon size={15} />
            {submitting ? "正在验证…" : "解锁工作台"}
          </button>

          <div className="flex items-start gap-2 rounded-xl bg-slate-50 px-3 py-2.5 text-[11px] leading-relaxed text-ink-subtle">
            <ShieldIcon size={14} className="mt-0.5 text-emerald-600 shrink-0" />
            <span>
              采用本地 scrypt 密钥派生与 HttpOnly 会话 Cookie，连续输错 5 次自动触发 15 分钟 IP 限流保护。
            </span>
          </div>
        </form>
      </div>
    </div>
  );
}
