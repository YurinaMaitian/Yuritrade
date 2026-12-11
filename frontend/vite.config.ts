import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { fileURLToPath } from "url";

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },   // v229.1: __dirname→import.meta 兼容写法
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:8899", changeOrigin: true } },
  },
});
