import { defineConfig } from "vite";

export default defineConfig({
  publicDir: "../assets/logo",
  server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8080" } },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/echarts") || id.includes("node_modules/zrender")) {
            return "vendor-echarts";
          }
          if (id.includes("node_modules/react") || id.includes("node_modules/@tanstack")) {
            return "vendor-react";
          }
        },
      },
    },
  },
});
