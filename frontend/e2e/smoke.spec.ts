import { expect, test } from "@playwright/test";

test.describe("home page", () => {
  test("shows the product name and a connection status", async ({ page }) => {
    await page.route("**/api/health", (route) =>
      route.fulfill({ json: { status: "ok" } }),
    );
    await page.goto("/");
    await expect(page.getByRole("heading", { level: 1, name: "PartTrail" })).toBeVisible();
    await expect(page.getByRole("status")).toContainText("Connected");
  });

  test("explains when the server is down", async ({ page }) => {
    await page.route("**/api/health", (route) => route.abort());
    await page.goto("/");
    await expect(page.getByRole("status")).toContainText("Can't reach the server");
  });

  test("fits the screen without sideways scrolling", async ({ page }) => {
    await page.goto("/");
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
