/** Accessibility, keyboard use, small screens and speed, on every screen.
 *
 * - axe-core checks each screen (and its important states) against WCAG 2.2 A and AA: contrast,
 *   labels, names, landmarks, headings, ARIA. Any finding fails, with what and where.
 * - Keyboard: Tab reaches everything, focus is always visible, and never lands on something hidden.
 * - 320 px wide (a small phone, or 400% zoom): nothing needs scrolling sideways (WCAG 1.4.10).
 * - Speed: on a slow phone connection with a slowed-down processor, each screen shows its heading
 *   within the budget.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import { fakeServer } from "./fake-server";

const PAGES = [
  "/",
  "/customers",
  "/customers/c-58",
  "/customers/c-58?part=bc3030",
  "/parts",
  "/parts/p-11",
  "/ask",
  "/documents",
  "/documents/d-1",
  "/settings",
];

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function settled(page: Page): Promise<void> {
  await page.waitForLoadState("networkidle");
  await expect(page.locator("h1").first()).toBeVisible();
}

async function axe(page: Page): Promise<string[]> {
  const results = await new AxeBuilder({ page }).withTags(WCAG).analyze();
  return results.violations.map(
    (v) => `${v.id} (${v.impact}): ${v.help}; ${v.nodes.length} place(s), first ${v.nodes[0]?.target.join(" ")}`,
  );
}

test.describe("accessibility (WCAG 2.2 AA)", () => {
  for (const path of PAGES) {
    test(`${path}`, async ({ page }) => {
      await fakeServer(page);
      await page.goto(path);
      await settled(page);
      expect(await axe(page)).toEqual([]);
    });
  }

  test("sign-in screen", async ({ page }) => {
    await fakeServer(page, { signedIn: false, mfaRequired: false });
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
    expect(await axe(page)).toEqual([]);
  });

  test("an answer in the chat, and the search results open", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/ask");
    await page.getByRole("button", { name: "Who owes me money?" }).click();
    await expect(page.getByRole("cell", { name: "Ridgeway Haulage" })).toBeVisible();
    expect(await axe(page)).toEqual([]);
    await page.goto("/");
    await settled(page);
    await page.getByRole("combobox").fill("ridge");
    await expect(page.getByRole("listbox")).toBeVisible();
    expect(await axe(page)).toEqual([]);
  });

  test("a draft after it went to QuickBooks", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/documents/d-1");
    await page.getByRole("button", { name: "Confirm and add to QuickBooks" }).click();
    await expect(page.getByText(/Added to QuickBooks/)).toBeVisible();
    expect(await axe(page)).toEqual([]);
  });
});

test.describe("keyboard", () => {
  for (const path of PAGES) {
    test(`${path}: Tab reaches the content, focus always shows`, async ({ page }) => {
      await fakeServer(page);
      await page.goto(path);
      await settled(page);
      const seen = new Set<string>();
      const problems: string[] = [];
      for (let n = 0; n < 80; n++) {
        await page.keyboard.press("Tab");
        const stop = await page.evaluate(() => {
          const el = document.activeElement as HTMLElement | null;
          if (!el || el === document.body) return null;
          const box = el.getBoundingClientRect();
          const style = getComputedStyle(el);
          const outlined = style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0;
          const shadowed = style.boxShadow !== "none";
          // A field without its own outline shows focus on its frame (focus-within), or on the
          // label drawn for it (a file picker's "Choose files").
          const framed = !!el.parentElement?.closest("[class*='focus-within:']");
          const label = el.id ? document.querySelector(`label[for="${el.id}"]`) : null;
          const labelled = !!label && getComputedStyle(label).outlineStyle !== "none";
          const name = `${el.tagName.toLowerCase()} "${(el.getAttribute("aria-label") ?? el.textContent ?? "").trim().slice(0, 30)}"`;
          return {
            key: `${name}@${Math.round(box.x)},${Math.round(box.y)}`,
            name,
            visible: (box.width > 1 && box.height > 1) || labelled,
            shows: outlined || shadowed || framed || labelled,
          };
        });
        if (!stop) continue;
        if (seen.has(stop.key)) break; // back to the start
        seen.add(stop.key);
        if (!stop.visible) problems.push(`${stop.name} gets focus but can't be seen`);
        else if (!stop.shows) problems.push(`${stop.name} shows no focus`);
      }
      expect(problems).toEqual([]);
      expect(seen.size).toBeGreaterThan(3);
    });
  }

  test("the skip link jumps past the menu", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/parts");
    await settled(page);
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#main$/);
  });

  test("the search bar works without a mouse", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/");
    await settled(page);
    await page.keyboard.press("Control+k");
    await page.keyboard.type("maple");
    await expect(page.getByRole("option", { name: /Maple Freight/ })).toBeVisible();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/customers\//);
  });
});

test.describe("small screens (320 px, or 400% zoom)", () => {
  test.use({ viewport: { width: 320, height: 640 } });
  for (const path of PAGES) {
    test(`${path} fits without sideways scrolling`, async ({ page }) => {
      await fakeServer(page);
      await page.goto(path);
      await settled(page);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);
    });
  }
});

test.describe("speed on a slow phone connection", () => {
  const BUDGET_MS = 3500;

  for (const path of ["/", "/customers", "/parts", "/ask", "/documents"]) {
    test(`${path} shows its heading within ${BUDGET_MS / 1000} s`, async ({ page, browserName }) => {
      test.skip(browserName !== "chromium", "network and processor slowdown need Chromium");
      const cdp = await page.context().newCDPSession(page);
      // Roughly a phone on a weak 4G signal in a parts yard: slow processor, slow network.
      await cdp.send("Network.enable");
      await cdp.send("Network.emulateNetworkConditions", {
        offline: false,
        latency: 150,
        downloadThroughput: (1.6 * 1024 * 1024) / 8,
        uploadThroughput: (750 * 1024) / 8,
      });
      await cdp.send("Emulation.setCPUThrottlingRate", { rate: 4 });
      await fakeServer(page);
      const started = Date.now();
      await page.goto(path);
      await expect(page.locator("h1").first()).toBeVisible({ timeout: BUDGET_MS * 2 });
      const took = Date.now() - started;
      console.log(`${path}: heading after ${took} ms`);
      expect(took).toBeLessThanOrEqual(BUDGET_MS);
    });
  }
});
