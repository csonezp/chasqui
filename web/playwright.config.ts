import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir:"./e2e", workers:1, retries:0,
  use:{baseURL:"http://127.0.0.1:18742",channel:process.env.PLAYWRIGHT_CHANNEL || undefined},
  webServer:{command:"../.venv/bin/python ../tests/serve_browser_fixture.py",url:"http://127.0.0.1:18742/api/v1/health",reuseExistingServer:false}
});
