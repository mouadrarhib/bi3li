import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      "^/api/v1/ws$": { target: "http://127.0.0.1:8002", ws: true },
      "/api": "http://127.0.0.1:8002",
    },
  },
});
