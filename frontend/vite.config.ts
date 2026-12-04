import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// 开发时把接口转发给本机的中枢（vp-center serve 默认 8000 端口）。
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "src") } },
  server: { proxy: { "/api": process.env.VP_CENTER_URL ?? "http://127.0.0.1:8000" } },
  build: {
    rolldownOptions: {
      output: {
        // React 和路由很少变，单独打包：页面发版后浏览器里缓存的这一份还能接着用
        codeSplitting: {
          groups: [
            {
              name: "react",
              test: /node_modules[\\/](react|react-dom|react-router|scheduler)[\\/]/,
            },
          ],
        },
      },
    },
  },
});
