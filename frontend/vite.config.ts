/// <reference types="vitest/config" />
import preact from "@preact/preset-vite";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [preact(), tailwindcss()],
  server: {
    // Local dev: the browser calls /api on the same origin; Vite forwards to FastAPI.
    // Keep the browser's Host header: the API reads the company from the subdomain.
    proxy: { "/api": { target: "http://localhost:8000", changeOrigin: false } },
  },
  build: {
    target: "es2022",
    sourcemap: false,
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.{ts,tsx}"],
  },
});
