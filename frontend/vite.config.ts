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
    // demo.localhost on this computer; demo.192-168-1-23.nip.io from a phone on the same Wi-Fi
    // (npm run dev:phone, see docs/phone-testing.md). Any other Host header is refused.
    allowedHosts: [".localhost", ".nip.io"],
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
