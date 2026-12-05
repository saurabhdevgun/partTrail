// Fails the build when the gzipped JavaScript shipped to browsers exceeds the budget.
// Usage: node scripts/check-bundle-size.mjs <dist-dir> <budget-kb>
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

export function listJsFiles(dir) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) out.push(...listJsFiles(path));
    else if (name.endsWith(".js")) out.push(path);
  }
  return out;
}

export function gzippedKb(files) {
  const bytes = files.reduce((sum, f) => sum + gzipSync(readFileSync(f), { level: 9 }).length, 0);
  return Math.round((bytes / 1024) * 10) / 10;
}

export function checkBudget(dir, budgetKb) {
  const files = listJsFiles(dir);
  if (files.length === 0) return { ok: false, kb: 0, message: `No JavaScript found in ${dir}` };
  const kb = gzippedKb(files);
  const ok = kb <= budgetKb;
  return { ok, kb, message: `JS bundle ${kb} KB gzipped (budget ${budgetKb} KB)` };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [dir = "dist", budget = "150"] = process.argv.slice(2);
  const result = checkBudget(dir, Number(budget));
  console.log(result.message);
  process.exit(result.ok ? 0 : 1);
}
