import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";

async function assertNoHorizontalOverflow(page: Page, label: string) {
  const { scrollWidth, innerWidth } = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(
    scrollWidth,
    `${label}: horizontal overflow detected (scrollWidth=${scrollWidth} > innerWidth=${innerWidth})`
  ).toBeLessThanOrEqual(innerWidth + 1);
}

test("移动端优先：PWA 清单、底部导航栏、无横向溢出、Overlay 返回关闭与防误退出守卫", async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const cspViolations: string[] = [];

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

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  // 1. Verify PWA manifest & viewport-fit=cover
  const viewportMeta = await page.locator('meta[name="viewport"]').getAttribute("content");
  expect(viewportMeta).toContain("viewport-fit=cover");
  const manifestHref = await page.locator('link[rel="manifest"]').getAttribute("href");
  expect(manifestHref).toBe("/manifest.webmanifest");
  const manifestRes = await page.request.get(manifestHref!);
  expect(manifestRes.ok()).toBe(true);
  const manifestJson = (await manifestRes.json()) as { display: string; short_name: string };
  expect(manifestJson.display).toBe("standalone");
  expect(manifestJson.short_name).toBe("Chasqui");

  // 2. Fixed bottom tab bar visible on mobile; desktop segmented nav hidden
  const mobileNav = page.getByRole("navigation", { name: "移动端主导航", exact: true });
  const desktopNav = page.getByRole("navigation", { name: "主导航", exact: true });
  await expect(mobileNav).toBeVisible();
  await expect(desktopNav).toBeHidden();
  await assertNoHorizontalOverflow(page, "mobile home 390px");

  // 3. Switch across sibling tabs (should stay flat in history — 1 Back returns straight to Home!)
  await mobileNav.getByRole("button", { name: "跑步记录", exact: true }).click();
  await expect(page).toHaveURL(/#\/activities$/);
  await assertNoHorizontalOverflow(page, "mobile activities 390px");

  // 4. Open Filter Bottom Sheet -> browser Back closes sheet WITHOUT leaving #/activities
  await page.getByRole("button", { name: "打开筛选与排序面板" }).click();
  const filterDialog = page.getByRole("dialog");
  await expect(filterDialog).toBeVisible();
  await expect(filterDialog.getByText("筛选与排序")).toBeVisible();

  await page.goBack();
  await expect(filterDialog).toBeHidden();
  await expect(page).toHaveURL(/#\/activities$/);

  // 5. Switch to Sync Center -> verify 3-section switcher & no overflow
  await mobileNav.getByRole("button", { name: "同步中心", exact: true }).click();
  await expect(page).toHaveURL(/#\/sync$/);
  await expect(page.getByRole("tablist", { name: "同步中心分区" })).toBeVisible();
  await assertNoHorizontalOverflow(page, "mobile sync import 390px");
  await page.getByRole("tab", { name: /任务与日志/ }).click();
  await assertNoHorizontalOverflow(page, "mobile sync tasks 390px");
  await page.getByRole("tab", { name: /重评与策略/ }).click();
  await assertNoHorizontalOverflow(page, "mobile sync policy 390px");

  // 6. Switch to Settings -> sub-tab URL sync, reasoning effort selection & reload preservation
  await mobileNav.getByRole("button", { name: "系统设置", exact: true }).click();
  await expect(page).toHaveURL(/#\/settings$/);
  await page.getByRole("button", { name: "算法", exact: true }).click();
  await expect(page).toHaveURL(/#\/settings\/algorithm$/);
  const effortGroup = page.getByRole("radiogroup", { name: "思考强度" });
  await expect(effortGroup).toBeVisible();
  const highEffort = effortGroup.getByRole("radio", { name: /高 high/ });
  await highEffort.click();
  await expect(highEffort).toBeChecked();
  await page.getByRole("button", { name: "保存引擎配置" }).click();
  await expect(page.getByRole("status")).toContainText("算法与引擎配置已保存");
  await assertNoHorizontalOverflow(page, "mobile settings 算法 390px");
  await page.reload();
  await expect(page).toHaveURL(/#\/settings\/algorithm$/);
  await expect(page.getByText("算法与 AI 协同模式")).toBeVisible();
  await expect(page.getByRole("radiogroup", { name: "思考强度" }).getByRole("radio", { name: /高 high/ })).toBeChecked();

  // 7. Single Back from sibling tab returns directly to Home (#/) instead of replaying all tabs!
  await page.goBack();
  await expect(page).toHaveURL(/(#\/|\/)$/);
  await expect(mobileNav).toBeVisible();

  // 8. Root exit guard: 1st Back at Home stays inside Chasqui and shows toast
  await page.goBack();
  await expect(page.getByRole("status")).toContainText("再按一次返回将退出当前页面");
  await expect(mobileNav).toBeVisible();

  // 9. Verify tiny 320px width also has zero horizontal overflow
  await page.setViewportSize({ width: 320, height: 568 });
  await assertNoHorizontalOverflow(page, "mobile home 320px");

  const collectedCsp = await page.evaluate(
    () => (window as unknown as { __cspViolations?: string[] }).__cspViolations ?? []
  );
  cspViolations.push(...collectedCsp);

  expect(consoleErrors, "Console errors must be 0").toEqual([]);
  expect(pageErrors, "Page errors must be 0").toEqual([]);
  expect(cspViolations, "CSP violations must be 0").toEqual([]);
});

test("移动端全链路：直达详情与返回栈、筛选保留、飞书深链回退、周期复盘主从切换无死循环", async ({
  page,
  context,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  const mobileNav = page.getByRole("navigation", { name: "移动端主导航" });

  // 1. Configure mock HTTP model & import synthetic ZIP on mobile
  await mobileNav.getByRole("button", { name: "系统设置", exact: true }).click();
  await page.getByRole("button", { name: "算法", exact: true }).click();
  await page.getByLabel("模型名称").fill("mobile-fixture");
  await page.getByLabel("兼容 API Base URL").fill("http://127.0.0.1:18743/v1");
  await page.getByRole("button", { name: "保存并测试样例" }).click();
  await expect(page.getByRole("status")).toContainText("真实样例已通过");

  await mobileNav.getByRole("button", { name: "同步中心", exact: true }).click();
  await page.getByLabel("ZIP 导入日期范围").selectOption("custom");
  await page.getByLabel("开始日期", { exact: true }).fill("2025-06-01");
  await page.getByLabel("结束日期", { exact: true }).fill("2025-06-01");
  const buffer = execFileSync("../.venv/bin/python", [
    "-c",
    "import sys;sys.path.insert(0,'../tests');from conftest import export_zip;sys.stdout.buffer.write(export_zip())",
  ]);
  await page.locator("input[type=file]").setInputFiles({
    name: "mobile-synthetic.zip",
    mimeType: "application/zip",
    buffer,
  });
  await expect(page.getByRole("heading", { name: "浏览器样例基线" })).toBeVisible({
    timeout: 20000,
  });

  // 2. Dashboard on mobile with real data: zero overflow, 2x2 race predictions, 4 canvases
  await mobileNav.getByRole("button", { name: "能力总览", exact: true }).click();
  await expect(page.getByText("路跑综合能力分")).toBeVisible();
  await page.getByRole("button", { name: "全部", exact: true }).click();
  await expect.poll(() => page.locator("canvas").count()).toBeGreaterThanOrEqual(4);
  await assertNoHorizontalOverflow(page, "mobile dashboard with data");

  // 3. Activities mobile cards: search -> tap card -> DIRECTLY opens full ActivityDetail (no drawer hop!)
  await mobileNav.getByRole("button", { name: "跑步记录", exact: true }).click();
  const searchBox = page.getByLabel("搜索跑步标题或评语");
  await searchBox.fill("六月");
  await expect(page.getByRole("heading", { name: "六月晨跑" })).toBeVisible();
  await page.getByRole("button", { name: /六月晨跑/ }).first().click();

  await expect(page).toHaveURL(/#\/activities\/.+/);
  const detailUrl = page.url();
  // Bottom tab bar hides on sub-page; native Back header is shown
  await expect(mobileNav).toBeHidden();
  await expect(page.getByRole("button", { name: "返回跑步记录" })).toBeVisible();
  await expect(page.getByText("FIT 多维时序剖析曲线")).toBeVisible();
  await expect(page.getByText("每公里分段明细（Splits）")).toBeVisible();
  await assertNoHorizontalOverflow(page, "mobile activity detail");

  // Press Back -> returns to #/activities with search filter preserved!
  await page.goBack();
  await expect(page).toHaveURL(/#\/activities$/);
  await expect(mobileNav).toBeVisible();
  await expect(page.getByLabel("搜索跑步标题或评语")).toHaveValue("六月");

  // 4. Mobile Reports Master-Detail (NO back-button trap!)
  await mobileNav.getByRole("button", { name: "周期复盘", exact: true }).click();
  await expect(page).toHaveURL(/#\/reports$/);

  // Open Generate Report bottom sheet -> Back closes sheet cleanly
  await page.getByRole("button", { name: "手动生成周期报告" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(page).toHaveURL(/#\/reports$/);

  // Actually generate weekly report for 2025-06-01
  await page.getByRole("button", { name: "手动生成周期报告" }).click();
  const genDialog = page.getByRole("dialog");
  await genDialog.getByLabel(/目标日期/).fill("2025-06-01");
  await genDialog.getByRole("button", { name: "立即生成" }).click();
  await expect(page.getByRole("heading", { name: "浏览器样例周报" }).first()).toBeVisible({
    timeout: 20000,
  });
  await expect(page).toHaveURL(/#\/reports\/.+/);
  await expect(mobileNav).toBeHidden();
  await assertNoHorizontalOverflow(page, "mobile report reader");

  // Press Back -> returns cleanly to #/reports archive list and STAYS there (no auto-redirect loop!)
  await page.goBack();
  await expect(page).toHaveURL(/#\/reports$/);
  await expect(mobileNav).toBeVisible();
  await expect(page.getByText("周期训练复盘归档")).toBeVisible();
  // Wait briefly to prove no auto-select loop redirects back to #/reports/<id>
  await page.waitForTimeout(350);
  await expect(page).toHaveURL(/#\/reports$/);

  // 5. Simulate Feishu Card Deep Link: open a fresh mobile page directly to #/activities/<id>
  const deepPage = await context.newPage();
  await deepPage.setViewportSize({ width: 390, height: 844 });
  await deepPage.goto(detailUrl);
  await expect(deepPage.getByText("FIT 多维时序剖析曲线")).toBeVisible();
  await expect(deepPage.getByRole("button", { name: "返回跑步记录" })).toBeVisible();

  // 1st Back: goes to Activities list (does NOT exit!)
  await deepPage.goBack();
  await expect(deepPage).toHaveURL(/#\/activities$/);
  await expect(deepPage.getByRole("navigation", { name: "移动端主导航" })).toBeVisible();

  // 2nd Back: goes to Home dashboard (does NOT exit!)
  await deepPage.goBack();
  await expect(deepPage).toHaveURL(/#\/$/);
  await expect(deepPage.getByText("路跑综合能力分")).toBeVisible();

  // 3rd Back: root exit guard prevents accidental exit!
  await deepPage.goBack();
  await expect(deepPage.getByRole("status")).toContainText("再按一次返回将退出当前页面");
  await expect(deepPage.getByText("路跑综合能力分")).toBeVisible();

  await deepPage.close();
});
