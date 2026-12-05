import assert from "node:assert/strict";
import { randomBytes } from "node:crypto";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { checkBudget, listJsFiles } from "./check-bundle-size.mjs";

function fixture() {
  const dir = mkdtempSync(join(tmpdir(), "bundle-"));
  mkdirSync(join(dir, "assets"));
  writeFileSync(join(dir, "assets", "small.js"), "console.log('hi');".repeat(10));
  writeFileSync(join(dir, "assets", "style.css"), "body{}");
  return dir;
}

test("finds JavaScript files in nested folders only", () => {
  const files = listJsFiles(fixture());
  assert.equal(files.length, 1);
  assert.ok(files[0].endsWith("small.js"));
});

test("passes when under budget", () => {
  const result = checkBudget(fixture(), 150);
  assert.equal(result.ok, true);
  assert.match(result.message, /budget 150 KB/);
});

test("fails when over budget", () => {
  const dir = fixture();
  // Random bytes do not compress, so 20 KB stays about 20 KB gzipped.
  writeFileSync(join(dir, "assets", "big.js"), randomBytes(20 * 1024));
  const result = checkBudget(dir, 10);
  assert.equal(result.ok, false);
  assert.ok(result.kb > 10);
});

test("fails when no JavaScript was built", () => {
  const dir = mkdtempSync(join(tmpdir(), "empty-"));
  const result = checkBudget(dir, 150);
  assert.equal(result.ok, false);
  assert.match(result.message, /No JavaScript/);
});
