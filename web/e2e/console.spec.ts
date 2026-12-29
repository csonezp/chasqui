import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";

test("品牌标识：桌面与手机页眉、浏览器图标和桌面快捷图标", async ({ page }) => {
  await page.goto("/");
  const logo = page.getByRole("banner").getByRole("img", { name: "Chasqui", exact: true });
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 800 });
    await expect(logo).toBeInViewport({ ratio: 1 });
    await expect
      .poll(() =>
        logo.evaluate(
          (el) => el instanceof HTMLImageElement && el.complete && el.naturalWidth > 0
        )
      )
      .toBe(true);
  }
  const icon = page.locator('link[rel="icon"]');
  await expect(icon).toHaveAttribute("href", "/favicon.svg");
  const favicon = await page.request.get((await icon.getAttribute("href"))!);
  expect(favicon.ok()).toBe(true);
  expect(favicon.headers()["content-type"]).toContain("image/svg+xml");
  const touch = page.locator('link[rel="apple-touch-icon"]');
  await expect(touch).toHaveAttribute("sizes", "180x180");
  const png = await page.request.get((await touch.getAttribute("href"))!);
  expect(png.ok()).toBe(true);
  expect(png.headers()["content-type"]).toContain("image/png");
  const bytes = await png.body();
  expect([bytes.readUInt32BE(16), bytes.readUInt32BE(20)]).toEqual([180, 180]);
});

test("本机控制台：冷启动首页引导、保存档案、刷新、空状态和 ZIP 校验", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveTitle(/Chasqui/);
  // Cold start shows 3-step onboarding rather than fake charts
  await expect(page.getByText("立即导入佳明 ZIP 或同步数据")).toBeVisible();
  await expect(page.getByRole("button", { name: "从旧服务器迁移导入" })).toBeVisible();

  await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "系统设置", exact: true }).click();
  await page.getByLabel("最大心率", { exact: true }).fill("184");
  await page.getByRole("button", { name: "保存档案", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("档案已保存");

  await page.reload();
  await expect(page.getByLabel("最大心率", { exact: true })).toHaveValue("184");

  await page.getByRole("button", { name: "算法", exact: true }).click();
  await expect(page.getByLabel("辅助 AI Provider").locator("option")).toHaveCount(4);
  await expect(page.getByLabel("周期报告专用 Provider")).toBeVisible();
  const anchoredRadio = page.getByRole("radio", { name: /本地算法为主 \+ AI 修正评价/ });
  const scoreOnlyRadio = page.getByRole("radio", { name: /纯本地打分 \+ AI 评语/ });
  const localOnlyRadio = page.getByRole("radio", { name: /纯本地算法/ });
  await expect(anchoredRadio).toBeChecked();
  await scoreOnlyRadio.click();
  await expect(scoreOnlyRadio).toBeChecked();
  await localOnlyRadio.click();
  await expect(localOnlyRadio).toBeChecked();
  await anchoredRadio.click();
  await expect(anchoredRadio).toBeChecked();

  await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "跑步记录", exact: true }).click();
  await expect(page.getByText("没有匹配的跑步记录。")).toBeVisible();

  await page.getByRole("navigation", { name: "主导航" }).getByRole("button", { name: "同步中心", exact: true }).click();
  await expect(page.getByRole("heading", { name: "历史全量导入" })).toBeVisible();
  const uploadRequest = page.waitForRequest((request) => new URL(request.url()).pathname.endsWith("/imports/zip"));
  await page.locator("input[type=file]").setInputFiles({
    name: "invalid.zip",
    mimeType: "application/zip",
    buffer: Buffer.from("not a zip"),
  });
  await expect(page.getByRole("status")).toContainText("不是有效的 ZIP 包");
  expect(new URL((await uploadRequest).url()).searchParams.get("recent_three_months")).toBe("true");
});

test("Phase 2 全链路：导入 FIT、能力总览 ECharts（0 CSP 报错）、秒级详情、周报复盘与密码门禁", async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const cspViolations: string[] = [];
  const externalRequests: string[] = [];

  await page.addInitScript(() => {
    (window as unknown as { __cspViolations: string[] }).__cspViolations = [];
    document.addEventListener("securitypolicyviolation", (ev) => {
      (window as unknown as { __cspViolations: string[] }).__cspViolations.push(
        `${ev.violatedDirective}:${ev.blockedURI}`
      );
    });
  });

  page.on("console", (msg) => {
    if (msg.type() === "error") consoleErrors.push(msg.text());
  });
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("request", (req) => {
    const url = req.url();
    if (url.startsWith("http://") || url.startsWith("https://")) {
      if (!url.startsWith("http://127.0.0.1") && !url.startsWith("http://localhost")) {
        externalRequests.push(url);
      }
    }
  });

  const nav = page.getByRole("navigation", { name: "主导航" });

  // 1. Configure mock HTTP model & test sample
  await page.goto("/");
  await nav.getByRole("button", { name: "系统设置", exact: true }).click();
  await page.getByRole("button", { name: "算法", exact: true }).click();
  await page.getByLabel("模型名称").fill("browser-fixture");
  await page.getByLabel("兼容 API Base URL").fill("http://127.0.0.1:18743/v1");
  await page.getByRole("button", { name: "保存并测试样例" }).click();
  await expect(page.getByRole("status")).toContainText("真实样例已通过");

  // 2. Upload nested official synthetic ZIP & wait for published baseline
  await nav.getByRole("button", { name: "同步中心", exact: true }).click();
  const zipRange = page.getByLabel("ZIP 导入日期范围");
  await expect(zipRange).toHaveValue("recent");
  await zipRange.selectOption("custom");
  await expect(page.locator("input[type=file]")).toBeDisabled();
  await page.getByLabel("开始日期", { exact: true }).fill("2025-06-01");
  await page.getByLabel("结束日期", { exact: true }).fill("2025-06-01");
  const buffer = execFileSync("../.venv/bin/python", [
    "-c",
    "import sys;sys.path.insert(0,'../tests');from conftest import export_zip;sys.stdout.buffer.write(export_zip())",
  ]);
  await page.locator("input[type=file]").setInputFiles({
    name: "official-synthetic.zip",
    mimeType: "application/zip",
    buffer,
  });
  await expect(page.getByRole("heading", { name: "浏览器样例基线" })).toBeVisible({
    timeout: 20000,
  });

  // 3. Dashboard overview renders dual-ability scores & all 4 ECharts canvases cleanly
  await nav.getByRole("button", { name: "能力总览", exact: true }).click();
  await expect(page.getByText("路跑综合能力分")).toBeVisible();
  await expect(page.getByText("五维能力雷达图")).toBeVisible();
  await page.getByRole("button", { name: "全部", exact: true }).click();
  await expect.poll(() => page.locator("canvas").count()).toBeGreaterThanOrEqual(4);

  // 3b. Race Goals live local prediction in Settings (live preview) and Dashboard (on-open calculation)
  await page.getByRole("button", { name: "管理目标", exact: true }).click();
  await page.getByRole("button", { name: "添加赛事" }).click();
  await page.getByLabel("赛事名称").fill("2027 崇礼 50K");
  await page.getByLabel("比赛日期").fill("2027-07-10");
  await page.getByLabel("赛事类型").selectOption("trail");
  await page.getByLabel("距离（km）").fill("50");
  await page.getByLabel("爬升（m）").fill("2500");
  await page.getByLabel("目标成绩").fill("7h30m");
  await expect(page.getByText("当前能力实时预估")).toBeVisible();
  await expect(page.getByText("M 组 · 3 分")).toBeVisible();
  await expect(page.getByText("预计 ITRA")).toBeVisible();
  await page.getByRole("button", { name: "保存档案", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("档案已保存");

  await nav.getByRole("button", { name: "能力总览", exact: true }).click();
  await expect(page.getByText("备赛目标与实时预估")).toBeVisible();
  await expect(page.getByText("2027 崇礼 50K")).toBeVisible();
  await expect(page.getByText("目标成绩")).toBeVisible();
  await expect(page.getByText("7h30m")).toBeVisible();
  await expect(page.getByText("当前能力实时预估")).toBeVisible();
  await expect(page.getByText("M 组 · 3 分")).toBeVisible();
  await expect(page.getByText("当前备赛准备度")).toBeVisible();

  // 4. Activities full-DB list + preview drawer + full detail page deep link
  await nav.getByRole("button", { name: "跑步记录", exact: true }).click();
  await page.getByRole("button", { name: "六月晨跑" }).click();
  const drawer = page.getByRole("dialog");
  await expect(drawer.getByText("能力 60 / 执行 85")).toBeVisible();
  await expect(drawer.getByText(/10\.20 km/)).toBeVisible();

  // Open full activity detail page from drawer
  await drawer.getByRole("button", { name: /完整秒级详情/ }).click();
  await expect(page).toHaveURL(/#\/activities\//);
  await expect(page.getByText("FIT 多维时序剖析曲线")).toBeVisible();
  await expect(page.getByText("每公里分段明细（Splits）")).toBeVisible();
  await expect.poll(() => page.locator("canvas").count()).toBeGreaterThanOrEqual(1);

  // 5. Periodic Reports: generate weekly report for 2025-06-01 & verify reader
  await nav.getByRole("button", { name: "周期复盘", exact: true }).click();
  await expect(page.getByText("周期训练复盘归档")).toBeVisible();
  await page.getByRole("button", { name: "手动生成周期报告" }).click();
  const modal = page.getByRole("dialog");
  await modal.getByLabel(/目标日期/).fill("2025-06-01");
  await modal.getByRole("button", { name: "立即生成" }).click();
  await expect(page.getByRole("heading", { name: "浏览器样例周报" }).first()).toBeVisible({
    timeout: 20000,
  });
  await expect(page.getByText(/有效心率覆盖率/)).toBeVisible();

  // 6. Enable Web Password, verify logout blocks with LoginView, log back in, disable
  await nav.getByRole("button", { name: "系统设置", exact: true }).click();
  await page.getByRole("button", { name: "系统", exact: true }).click();
  await page.getByLabel("设置访问密码（≥ 8 位）").fill("chasqui-e2e-2026");
  await page.getByLabel("确认新密码").fill("chasqui-e2e-2026");
  await page.getByRole("button", { name: "启用访问密码" }).click();
  await expect(page.getByRole("status")).toContainText("控制台访问密码已启用");

  await page.getByRole("button", { name: "退出登录" }).click();
  await expect(page.getByRole("heading", { name: "控制台访问认证" })).toBeVisible();
  await page.getByLabel("访问密码").fill("chasqui-e2e-2026");
  await page.getByRole("button", { name: "解锁工作台" }).click();
  await expect(page.getByRole("heading", { name: "控制台访问认证" })).toBeHidden();

  // 6b. Full Data Migration (export -> download -> upload preview -> confirm restore with password preserved)
  await expect(page.getByRole("heading", { name: "全量数据迁移" })).toBeVisible();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "打包并导出迁移包" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/^chasqui-backup-.*\.zip$/);
  const backupPath = await download.path();
  expect(backupPath).toBeTruthy();
  await expect(page.getByText(/已导出 chasqui-backup-/)).toBeVisible();

  await page.locator("#backup-upload-input").setInputFiles(backupPath!);
  const restoreDialog = page.getByRole("alertdialog");
  await expect(restoreDialog.getByText("确认导入全量迁移包")).toBeVisible();
  await expect(restoreDialog.getByText("迁移包数据清单")).toBeVisible();
  await expect(restoreDialog.getByText(/当前服务器已有/)).toBeVisible();
  await restoreDialog.getByRole("button", { name: "确认覆盖并导入" }).click();
  await expect(page.getByRole("status")).toContainText("全量数据导入完成");
  await expect(restoreDialog).toBeHidden();
  // Still logged in and web password preserved
  await expect(page.getByText("密码保护已开启")).toBeVisible();

  // Disable password to leave clean state
  await page.getByLabel("当前密码").fill("chasqui-e2e-2026");
  await page.getByRole("button", { name: "关闭密码保护" }).click();
  await expect(page.getByRole("status")).toContainText("已关闭控制台密码保护");

  // Strict security & privacy assertions
  const collectedCsp = await page.evaluate(
    () => (window as unknown as { __cspViolations?: string[] }).__cspViolations ?? []
  );
  cspViolations.push(...collectedCsp);

  expect(consoleErrors, "Console errors must be 0").toEqual([]);
  expect(pageErrors, "Page errors must be 0").toEqual([]);
  expect(cspViolations, "CSP violations must be 0").toEqual([]);
  expect(externalRequests, "Offline mode must make 0 external requests").toEqual([]);
});
