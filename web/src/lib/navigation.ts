import { useEffect, useRef, useState } from "react";

export type SettingsTabId = "档案" | "算法" | "飞书" | "系统";

export type RouteState =
  | { page: "能力总览"; hash: "#/" }
  | { page: "跑步记录"; hash: "#/activities" }
  | { page: "活动详情"; activityId: string; hash: string }
  | { page: "周期复盘"; reportId: string; hash: string }
  | { page: "同步中心"; hash: "#/sync" }
  | { page: "系统设置"; settingsTab: SettingsTabId; hash: string };

export interface ChasquiHistoryState {
  __chasqui: true;
  kind: "sentinel" | "page" | "overlay";
  idx: number;
  hash: string;
  /** True when this entry is a non-home root tab sitting directly above Home (#/). */
  isTabOnTopOfHome?: boolean;
  /** Context about the previous screen for smart in-app Back buttons. */
  fromHash?: string;
  fromLabel?: string;
  /** Unique identifier when kind === "overlay". */
  overlayId?: string;
}

const SETTINGS_SLUG_TO_TAB: Record<string, SettingsTabId> = {
  profile: "档案",
  algorithm: "算法",
  algo: "算法",
  ai: "算法",
  feishu: "飞书",
  system: "系统",
};

const SETTINGS_TAB_TO_HASH: Record<SettingsTabId, string> = {
  档案: "#/settings",
  算法: "#/settings/algorithm",
  飞书: "#/settings/feishu",
  系统: "#/settings/system",
};

export function settingsTabToHash(tab: string): string {
  return SETTINGS_TAB_TO_HASH[tab as SettingsTabId] ?? "#/settings";
}

export function normalizeHash(rawHash: string): string {
  const cleaned = (rawHash || "").replace(/^#/, "").replace(/\/+$/, "") || "/";
  if (cleaned === "/" || cleaned === "/dashboard") return "#/";
  if (cleaned === "/activities") return "#/activities";
  if (cleaned.startsWith("/activities/")) {
    const id = cleaned.slice("/activities/".length);
    return id ? `#/activities/${id}` : "#/activities";
  }
  if (cleaned === "/reports") return "#/reports";
  if (cleaned.startsWith("/reports/")) {
    const id = cleaned.slice("/reports/".length);
    return id ? `#/reports/${id}` : "#/reports";
  }
  if (cleaned === "/sync") return "#/sync";
  if (cleaned === "/settings") return "#/settings";
  if (cleaned.startsWith("/settings/")) {
    const slug = cleaned.slice("/settings/".length).toLowerCase();
    const tab = SETTINGS_SLUG_TO_TAB[slug];
    return tab ? SETTINGS_TAB_TO_HASH[tab] : "#/settings";
  }
  return "#/";
}

export function parseRoute(rawHash: string): RouteState {
  const normalized = normalizeHash(rawHash);
  const cleaned = normalized.slice(1); // starts with "/"
  if (cleaned === "/") {
    return { page: "能力总览", hash: "#/" };
  }
  if (cleaned === "/activities") {
    return { page: "跑步记录", hash: "#/activities" };
  }
  if (cleaned.startsWith("/activities/")) {
    const id = decodeURIComponent(cleaned.slice("/activities/".length));
    if (id) return { page: "活动详情", activityId: id, hash: normalized };
  }
  if (cleaned === "/reports") {
    return { page: "周期复盘", reportId: "", hash: "#/reports" };
  }
  if (cleaned.startsWith("/reports/")) {
    const id = decodeURIComponent(cleaned.slice("/reports/".length));
    if (id) return { page: "周期复盘", reportId: id, hash: normalized };
  }
  if (cleaned === "/sync") {
    return { page: "同步中心", hash: "#/sync" };
  }
  if (cleaned === "/settings") {
    return { page: "系统设置", settingsTab: "档案", hash: "#/settings" };
  }
  if (cleaned.startsWith("/settings/")) {
    const slug = cleaned.slice("/settings/".length).toLowerCase();
    const tab = SETTINGS_SLUG_TO_TAB[slug] ?? "档案";
    return { page: "系统设置", settingsTab: tab, hash: SETTINGS_TAB_TO_HASH[tab] };
  }
  return { page: "能力总览", hash: "#/" };
}

export function isRootTabRoute(route: RouteState): boolean {
  if (route.page === "活动详情") return false;
  if (route.page === "周期复盘" && route.reportId) return false;
  return true;
}

export function routeLabel(route: RouteState): string {
  switch (route.page) {
    case "能力总览":
      return "能力总览";
    case "跑步记录":
      return "跑步记录";
    case "活动详情":
      return "活动详情";
    case "周期复盘":
      return "周期复盘";
    case "同步中心":
      return "同步中心";
    case "系统设置":
      return "系统设置";
  }
}

export function isMobileViewport(): boolean {
  if (typeof window === "undefined") return false;
  return window.matchMedia("(max-width: 767px), (pointer: coarse)").matches;
}

function isChasquiState(val: unknown): val is ChasquiHistoryState {
  return Boolean(val && typeof val === "object" && (val as ChasquiHistoryState).__chasqui === true);
}

function urlForHash(hash: string): string {
  const base = window.location.pathname + window.location.search;
  return hash === "#/" && !window.location.hash ? base : base + hash;
}

interface OverlayEntry {
  id: string;
  onClose: () => void;
}

type RouteListener = () => void;
type ExitPromptListener = (message: string) => void;

class MobileSafeNavigator {
  private initialized = false;
  private route: RouteState = parseRoute(typeof window !== "undefined" ? window.location.hash : "#/");
  private currentState: ChasquiHistoryState | null = null;
  private routeListeners = new Set<RouteListener>();
  private exitPromptListeners = new Set<ExitPromptListener>();
  private overlayStack: OverlayEntry[] = [];
  private scrollPositions = new Map<string, number>();
  private exitArmUntil = 0;
  private expectedPopOverlayIds = new Set<string>();
  private pendingOverlayPops = 0;
  private afterOverlayPopQueue: (() => void)[] = [];
  private pendingScrollRestoreHash: string | null = null;

  init() {
    if (this.initialized || typeof window === "undefined") return;
    this.initialized = true;

    const initialHash = normalizeHash(window.location.hash);
    const existing = window.history.state;

    if (isChasquiState(existing)) {
      // Restored after reload or bfcache: keep existing stack intact
      if (existing.kind === "overlay") {
        // Reloading while an overlay was open: turn it back into the underlying page
        const pageState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx: existing.idx,
          hash: initialHash,
          isTabOnTopOfHome: existing.isTabOnTopOfHome,
          fromHash: existing.fromHash,
          fromLabel: existing.fromLabel,
        };
        window.history.replaceState(pageState, "", window.location.href);
        this.currentState = pageState;
      } else if (existing.kind === "sentinel") {
        // Landed directly on sentinel: push active home right on top
        const homeState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx: existing.idx + 1,
          hash: initialHash,
        };
        window.history.pushState(homeState, "", urlForHash(initialHash));
        this.currentState = homeState;
      } else {
        this.currentState = { ...existing, hash: initialHash };
      }
      this.route = parseRoute(initialHash);
    } else {
      // Fresh entry into the app: build a clean parent chain so Back never unexpectedly exits
      const mobile = isMobileViewport();
      const parsed = parseRoute(initialHash);
      let idx = 0;

      const seedRoot = () => {
        if (mobile) {
          const sentinel: ChasquiHistoryState = {
            __chasqui: true,
            kind: "sentinel",
            idx: 0,
            hash: "#/",
          };
          window.history.replaceState(sentinel, "", urlForHash("#/"));
          idx = 1;
          const home: ChasquiHistoryState = {
            __chasqui: true,
            kind: "page",
            idx,
            hash: "#/",
          };
          window.history.pushState(home, "", urlForHash("#/"));
          this.currentState = home;
        } else {
          const home: ChasquiHistoryState = {
            __chasqui: true,
            kind: "page",
            idx: 0,
            hash: "#/",
          };
          window.history.replaceState(home, "", urlForHash("#/"));
          idx = 0;
          this.currentState = home;
        }
      };

      if (parsed.page === "能力总览") {
        seedRoot();
      } else if (parsed.page === "活动详情") {
        // Deep-linked from Feishu card or bookmark: seed Home -> Activities -> Detail
        seedRoot();
        idx += 1;
        const listState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx,
          hash: "#/activities",
          isTabOnTopOfHome: true,
          fromHash: "#/",
          fromLabel: "能力总览",
        };
        window.history.pushState(listState, "", urlForHash("#/activities"));
        idx += 1;
        const detailState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx,
          hash: initialHash,
          fromHash: "#/activities",
          fromLabel: "跑步记录",
        };
        window.history.pushState(detailState, "", urlForHash(initialHash));
        this.currentState = detailState;
      } else if (parsed.page === "周期复盘" && parsed.reportId) {
        // Deep-linked report: seed Home -> Reports -> Report Detail
        seedRoot();
        idx += 1;
        const listState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx,
          hash: "#/reports",
          isTabOnTopOfHome: true,
          fromHash: "#/",
          fromLabel: "能力总览",
        };
        window.history.pushState(listState, "", urlForHash("#/reports"));
        idx += 1;
        const detailState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx,
          hash: initialHash,
          fromHash: "#/reports",
          fromLabel: "周期复盘",
        };
        window.history.pushState(detailState, "", urlForHash(initialHash));
        this.currentState = detailState;
      } else {
        // Landed on a non-home root tab (#/activities, #/reports, #/sync, #/settings)
        seedRoot();
        idx += 1;
        const tabState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx,
          hash: initialHash,
          isTabOnTopOfHome: true,
          fromHash: "#/",
          fromLabel: "能力总览",
        };
        window.history.pushState(tabState, "", urlForHash(initialHash));
        this.currentState = tabState;
      }
      this.route = parsed;
    }

    window.addEventListener("popstate", this.handlePopState);
    window.addEventListener("hashchange", this.handleHashChange);
  }

  getRoute(): RouteState {
    return this.route;
  }

  getBackContext(): { fromHash: string; fromLabel: string; canPop: boolean } {
    const st = this.currentState;
    if (st?.fromHash && st?.fromLabel) {
      return { fromHash: st.fromHash, fromLabel: st.fromLabel, canPop: st.idx > 0 };
    }
    if (this.route.page === "活动详情") {
      return { fromHash: "#/activities", fromLabel: "跑步记录", canPop: Boolean(st && st.idx > 0) };
    }
    if (this.route.page === "周期复盘" && this.route.reportId) {
      return { fromHash: "#/reports", fromLabel: "周期复盘", canPop: Boolean(st && st.idx > 0) };
    }
    return { fromHash: "#/", fromLabel: "能力总览", canPop: Boolean(st && st.idx > 0) };
  }

  subscribe(listener: RouteListener): () => void {
    this.routeListeners.add(listener);
    return () => this.routeListeners.delete(listener);
  }

  subscribeExitPrompt(listener: ExitPromptListener): () => void {
    this.exitPromptListeners.add(listener);
    return () => this.exitPromptListeners.delete(listener);
  }

  private emitRoute() {
    this.routeListeners.forEach((fn) => fn());
  }

  private emitExitPrompt(msg: string) {
    this.exitPromptListeners.forEach((fn) => fn(msg));
  }

  private saveCurrentScroll() {
    if (typeof window === "undefined") return;
    this.scrollPositions.set(this.route.hash, window.scrollY);
  }

  private restoreScroll(hash: string) {
    const saved = this.scrollPositions.get(hash);
    if (saved == null) return;
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        window.scrollTo({ top: saved, behavior: "auto" });
      });
    });
  }

  private closeAllOverlaysSilently() {
    while (this.overlayStack.length > 0) {
      const top = this.overlayStack.pop()!;
      top.onClose();
    }
  }

  /**
   * Switch to one of the 5 top-level tabs cleanly without bloating the back stack.
   * Non-home tabs sit 1 level above Home (#/), so pressing Back from any tab returns to Home.
   */
  navigateTab(rawHash: string) {
    if (this.pendingOverlayPops > 0) {
      this.afterOverlayPopQueue.push(() => this.navigateTab(rawHash));
      return;
    }
    const targetHash = normalizeHash(rawHash);
    const targetRoute = parseRoute(targetHash);

    // If an overlay is open, replace it cleanly or close it
    if (this.overlayStack.length > 0) {
      this.closeAllOverlaysSilently();
    }

    if (targetHash === this.route.hash) {
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }

    this.saveCurrentScroll();
    const cur = this.currentState;
    const curIdx = cur?.idx ?? 0;

    // Going to Home (#/) from a sibling tab sitting right on top of Home: pop back!
    if (targetRoute.page === "能力总览" && cur?.isTabOnTopOfHome) {
      this.pendingScrollRestoreHash = "#/";
      window.history.back();
      return;
    }

    // Switching between two non-home root tabs (e.g. Activities -> Reports): replace so stack stays flat!
    if (
      targetRoute.page !== "能力总览" &&
      isRootTabRoute(targetRoute) &&
      cur?.isTabOnTopOfHome &&
      isRootTabRoute(this.route)
    ) {
      const nextState: ChasquiHistoryState = {
        __chasqui: true,
        kind: "page",
        idx: curIdx,
        hash: targetHash,
        isTabOnTopOfHome: true,
        fromHash: "#/",
        fromLabel: "能力总览",
      };
      window.history.replaceState(nextState, "", urlForHash(targetHash));
      this.currentState = nextState;
      this.route = targetRoute;
      this.emitRoute();
      window.scrollTo({ top: 0, behavior: "auto" });
      return;
    }

    // Navigating from Home (#/) to a non-home root tab: push 1 level above Home
    const nextState: ChasquiHistoryState = {
      __chasqui: true,
      kind: "page",
      idx: curIdx + 1,
      hash: targetHash,
      isTabOnTopOfHome: this.route.page === "能力总览" && targetRoute.page !== "能力总览",
      fromHash: this.route.hash,
      fromLabel: routeLabel(this.route),
    };
    window.history.pushState(nextState, "", urlForHash(targetHash));
    this.currentState = nextState;
    this.route = targetRoute;
    this.emitRoute();
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  /**
   * Push a detail screen (ActivityDetail, Report reader) or general route onto the history stack.
   */
  navigate(rawHash: string, options?: { replace?: boolean }) {
    if (this.pendingOverlayPops > 0) {
      this.afterOverlayPopQueue.push(() => this.navigate(rawHash, options));
      return;
    }
    const targetHash = normalizeHash(rawHash);
    const targetRoute = parseRoute(targetHash);

    if (isRootTabRoute(targetRoute) && !options?.replace) {
      this.navigateTab(targetHash);
      return;
    }

    if (targetHash === this.route.hash && !options?.replace) {
      return;
    }

    this.saveCurrentScroll();
    const cur = this.currentState;
    const curIdx = cur?.idx ?? 0;

    if (options?.replace) {
      const nextState: ChasquiHistoryState = {
        __chasqui: true,
        kind: "page",
        idx: curIdx,
        hash: targetHash,
        isTabOnTopOfHome: cur?.isTabOnTopOfHome,
        fromHash: cur?.fromHash,
        fromLabel: cur?.fromLabel,
      };
      window.history.replaceState(nextState, "", urlForHash(targetHash));
      this.currentState = nextState;
      this.route = targetRoute;
      this.emitRoute();
      return;
    }

    const nextState: ChasquiHistoryState = {
      __chasqui: true,
      kind: "page",
      idx: curIdx + 1,
      hash: targetHash,
      fromHash: this.route.hash,
      fromLabel: routeLabel(this.route),
    };
    window.history.pushState(nextState, "", urlForHash(targetHash));
    this.currentState = nextState;
    this.route = targetRoute;
    this.emitRoute();
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  /**
   * Replace the currently open overlay history entry directly with a detail route
   * (e.g. clicking "完整秒级详情" inside ActivityDetailDrawer so Back returns to Activities, not the drawer).
   */
  replaceOverlayWithRoute(overlayId: string, rawHash: string) {
    const targetHash = normalizeHash(rawHash);
    const targetRoute = parseRoute(targetHash);
    this.overlayStack = this.overlayStack.filter((item) => item.id !== overlayId);
    this.expectedPopOverlayIds.delete(overlayId);
    this.saveCurrentScroll();

    const cur = this.currentState;
    const nextState: ChasquiHistoryState = {
      __chasqui: true,
      kind: "page",
      idx: cur?.idx ?? 1,
      hash: targetHash,
      fromHash: this.route.hash,
      fromLabel: routeLabel(this.route),
    };
    window.history.replaceState(nextState, "", urlForHash(targetHash));
    this.currentState = nextState;
    this.route = targetRoute;
    this.emitRoute();
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  /**
   * Navigate back cleanly using real browser history when possible.
   */
  back(fallbackHash = "#/activities") {
    const cur = this.currentState;
    if (cur && cur.idx > 0 && cur.kind === "page") {
      this.pendingScrollRestoreHash = cur.fromHash ?? normalizeHash(fallbackHash);
      window.history.back();
      return;
    }
    this.navigate(fallbackHash, { replace: true });
  }

  /**
   * Push an overlay (modal, drawer, bottom sheet) onto browser history so phone Back closes it.
   */
  pushOverlay(overlayId: string, onClose: () => void) {
    if (this.pendingOverlayPops > 0) {
      this.afterOverlayPopQueue.push(() => this.pushOverlay(overlayId, onClose));
      return;
    }
    if (this.overlayStack.some((item) => item.id === overlayId)) return;
    this.overlayStack.push({ id: overlayId, onClose });
    const cur = this.currentState;
    const nextState: ChasquiHistoryState = {
      __chasqui: true,
      kind: "overlay",
      idx: (cur?.idx ?? 0) + 1,
      hash: this.route.hash,
      isTabOnTopOfHome: cur?.isTabOnTopOfHome,
      fromHash: cur?.fromHash,
      fromLabel: cur?.fromLabel,
      overlayId,
    };
    window.history.pushState(nextState, "", window.location.href);
    this.currentState = nextState;
  }

  /**
   * Remove an overlay when closed via UI (X button, backdrop, swipe down, confirm action).
   * Pops the matching history entry cleanly if it's currently on top.
   */
  popOverlay(overlayId: string) {
    const exists = this.overlayStack.some((item) => item.id === overlayId);
    if (!exists) return;
    this.overlayStack = this.overlayStack.filter((item) => item.id !== overlayId);
    const cur = window.history.state;
    if (isChasquiState(cur) && cur.kind === "overlay" && cur.overlayId === overlayId) {
      this.expectedPopOverlayIds.add(overlayId);
      this.pendingOverlayPops += 1;
      window.history.back();
    }
  }

  private flushAfterOverlayPop() {
    if (this.pendingOverlayPops > 0 || this.afterOverlayPopQueue.length === 0) return;
    const tasks = this.afterOverlayPopQueue.splice(0);
    for (const task of tasks) {
      task();
    }
  }

  private handlePopState = (ev: PopStateEvent) => {
    const incoming = ev.state;
    const prevState = this.currentState;

    // 1. Was an overlay closed programmatically via popOverlay()? Ignore synthetic popstate.
    if (
      prevState?.kind === "overlay" &&
      prevState.overlayId &&
      this.expectedPopOverlayIds.has(prevState.overlayId)
    ) {
      this.expectedPopOverlayIds.delete(prevState.overlayId);
      this.pendingOverlayPops = Math.max(0, this.pendingOverlayPops - 1);
      if (isChasquiState(incoming)) {
        this.currentState = incoming;
      }
      this.flushAfterOverlayPop();
      return;
    }

    // 2. Did the user press phone Back / edge-swipe while an overlay was open?
    if (this.overlayStack.length > 0) {
      const incomingOverlayId =
        isChasquiState(incoming) && incoming.kind === "overlay" ? incoming.overlayId : null;
      const top = this.overlayStack[this.overlayStack.length - 1];
      if (top && top.id !== incomingOverlayId) {
        this.overlayStack.pop();
        if (isChasquiState(incoming)) {
          this.currentState = incoming;
        }
        top.onClose();
        return;
      }
    }

    // 3. Mobile root exit guard sentinel ("再按一次返回退出")
    if (isChasquiState(incoming) && incoming.kind === "sentinel") {
      const now = Date.now();
      if (now > this.exitArmUntil) {
        this.exitArmUntil = now + 2600;
        const restoredHome: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx: incoming.idx + 1,
          hash: "#/",
        };
        window.history.pushState(restoredHome, "", urlForHash("#/"));
        this.currentState = restoredHome;
        this.route = parseRoute("#/");
        this.emitRoute();
        this.emitExitPrompt("再按一次返回将退出当前页面");
        return;
      }
      // Second back press within 2.6s: let the browser actually exit
      this.exitArmUntil = 0;
      this.currentState = incoming;
      window.history.back();
      return;
    }

    // 4. Normal page pop / forward navigation
    const nextHash =
      isChasquiState(incoming) && incoming.hash
        ? normalizeHash(incoming.hash)
        : normalizeHash(window.location.hash);
    const nextRoute = parseRoute(nextHash);

    this.currentState = isChasquiState(incoming)
      ? { ...incoming, hash: nextHash }
      : {
          __chasqui: true,
          kind: "page",
          idx: Math.max(0, (prevState?.idx ?? 1) - 1),
          hash: nextHash,
        };
    this.route = nextRoute;
    this.emitRoute();

    const restoreTarget = this.pendingScrollRestoreHash ?? nextHash;
    this.pendingScrollRestoreHash = null;
    this.restoreScroll(restoreTarget);
  };

  private handleHashChange = () => {
    // Handle manual address-bar hash edits not driven by pushState/popstate
    const nextHash = normalizeHash(window.location.hash);
    if (nextHash !== this.route.hash) {
      this.closeAllOverlaysSilently();
      this.route = parseRoute(nextHash);
      const cur = window.history.state;
      if (!isChasquiState(cur)) {
        const nextState: ChasquiHistoryState = {
          __chasqui: true,
          kind: "page",
          idx: (this.currentState?.idx ?? 0) + 1,
          hash: nextHash,
        };
        window.history.replaceState(nextState, "", window.location.href);
        this.currentState = nextState;
      }
      this.emitRoute();
    }
  };
}

export const navigator = new MobileSafeNavigator();

/**
 * Subscribe to the mobile-safe route state and exit-guard toast notifications.
 */
export function useNavigation() {
  useEffect(() => {
    navigator.init();
  }, []);

  // Ensure initial render already matches URL hash even before effect runs
  const [route, setRoute] = useState<RouteState>(() => {
    navigator.init();
    return navigator.getRoute();
  });
  const [exitNotice, setExitNotice] = useState("");

  useEffect(() => {
    const unsubRoute = navigator.subscribe(() => setRoute(navigator.getRoute()));
    const unsubExit = navigator.subscribeExitPrompt((msg) => {
      setExitNotice(msg);
    });
    return () => {
      unsubRoute();
      unsubExit();
    };
  }, []);

  useEffect(() => {
    if (!exitNotice) return;
    const timer = window.setTimeout(() => setExitNotice(""), 2500);
    return () => window.clearTimeout(timer);
  }, [exitNotice]);

  return {
    route,
    backContext: navigator.getBackContext(),
    exitNotice,
    clearExitNotice: () => setExitNotice(""),
    navigate: (hash: string, opts?: { replace?: boolean }) => navigator.navigate(hash, opts),
    navigateTab: (hash: string) => navigator.navigateTab(hash),
    back: (fallbackHash?: string) => navigator.back(fallbackHash),
  };
}

let overlaySeq = 0;

/**
 * Sync any modal, bottom sheet, or drawer with the browser History stack so that
 * pressing the mobile hardware Back button or swiping from the left screen edge
 * closes the overlay cleanly instead of exiting the page.
 */
export function useOverlayHistory(open: boolean, onClose: () => void, keyPrefix = "overlay") {
  const idRef = useRef<string>("");
  if (!idRef.current) {
    overlaySeq += 1;
    idRef.current = `${keyPrefix}-${overlaySeq}`;
  }
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const id = idRef.current;
    if (!open) return;
    navigator.pushOverlay(id, () => onCloseRef.current());
    return () => {
      navigator.popOverlay(id);
    };
  }, [open]);

  return idRef.current;
}
