/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The production build is written into the Python package so a wheel serves the UI itself.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../backend/src/stray_control/web", emptyOutDir: true },
  server: { host: "127.0.0.1", proxy: { "/api": "http://127.0.0.1:8765" } },
  test: { environment: "node" },
});
