import { expect, test } from "@playwright/test";
import { fakeServer } from "./fake-server";

test.describe("signing in", () => {
  test("with a password and a code", async ({ page }) => {
    await fakeServer(page, { signedIn: false, mfaRequired: true });
    await page.goto("/");
    await page.getByLabel("Email").fill("olive@acme.example");
    await page.getByLabel("Password").fill("wrong");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert")).toHaveText("Wrong email or password.");

    await page.getByLabel("Password").fill("correct horse battery");
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.getByLabel("6-digit code").fill("123456");
    await page.getByRole("button", { name: "Continue" }).click();
    await expect(page.getByRole("heading", { name: /, Olive$/ })).toBeVisible();
  });

  test("and out again", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/");
    await page.getByRole("button", { name: "Account: Olive Grant" }).click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  });
});

test.describe("customers", () => {
  test("search, open, and filter invoices by part number", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/customers");
    if ((page.viewportSize()?.width ?? 0) >= 768) {
      await expect(page.getByText("Synced 4 min ago")).toBeVisible();
    }
    await page.getByLabel("Search customers by name, phone, email or city").fill("ridge");
    await expect(page).toHaveURL(/q=ridge/);
    await page.locator('a[href="/customers/c-58"]:visible').first().click();

    await expect(page.getByRole("heading", { name: "Ridgeway Haulage" })).toBeVisible();
    await expect(page.getByText("$6,120.00")).toBeVisible();
    await page.getByLabel("Show only invoices with this part number").fill("bc3030");
    await page.getByLabel("Show only invoices with this part number").press("Enter");
    await expect(page.getByText("Last price for BC-3030")).toBeVisible();
    await expect(page.getByText("1 of 2 invoices include BC-3030")).toBeVisible();
    await expect(page).toHaveURL(/part=bc3030/);

    // The filtered view survives a reload and Back.
    await page.reload();
    await expect(page.getByText("Last price for BC-3030")).toBeVisible();
    await page.goBack();
    await expect(page.getByText("Last price for BC-3030")).toHaveCount(0);
  });

  test("the search bar finds a customer", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/");
    await page.getByRole("combobox").fill("maple");
    await page.getByRole("option", { name: /Maple Freight/ }).click();
    await expect(page).toHaveURL(/\/customers\/c-61$/);
  });
});

test.describe("home, parts and settings", () => {
  test("the dashboard shows today's numbers", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/");
    await expect(page.getByText("$4,820")).toBeVisible();
    await expect(page.getByText("+8% on last month so far")).toBeVisible();
    await page.getByRole("button", { name: "12 months" }).click();
    await page.getByRole("region", { name: "Running low" }).getByRole("link", { name: /BC-3030/ }).click();
    await expect(page.getByRole("heading", { name: "BC-3030" })).toBeVisible();
  });

  test("a part's prices, and what a customer paid", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/parts");
    await page.getByLabel("Search parts by part number or name").fill("bc 3030");
    await expect(page).toHaveURL(/q=bc/);
    await page.locator('a[href="/parts/p-11"]:visible').first().click();
    await page.getByLabel("Customer name").fill("ridge");
    await expect(page.getByText("Ridgeway Haulage", { exact: true }).first()).toBeVisible();
    await page.getByRole("link", { name: "Every invoice with BC-3030 for them →" }).click();
    await expect(page.getByText("Last price for BC-3030")).toBeVisible();
  });

  test("settings show the QuickBooks link, the company and the team", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/settings/quickbooks?connected=1");
    await expect(page.getByText(/QuickBooks is connected/)).toBeVisible();
    await expect(page.getByText("Sandbox Trucks Ltd")).toBeVisible();
    await expect(page.getByLabel("Time zone")).toHaveValue("America/Toronto");
    await expect(page.getByRole("region", { name: "Team" }).getByText("Olive Grant")).toBeVisible();
    await expect(page.getByLabel("Turn on the AI assistant")).not.toBeChecked();
  });
});

test.describe("layout", () => {
  for (const path of ["/", "/customers", "/customers/c-58?part=bc3030", "/parts", "/parts/p-11", "/settings"]) {
    test(`${path} fits the screen without sideways scrolling`, async ({ page }) => {
      await fakeServer(page);
      await page.goto(path);
      await page.waitForLoadState("networkidle");
      // Name the innermost elements wider than the screen, so a failure says what to fix.
      const offenders = await page.evaluate(() => {
        const width = Math.min(window.screen.width, document.documentElement.clientWidth);
        const sticksOut = (el: Element) => el.getBoundingClientRect().right > width + 1;
        return [...document.querySelectorAll("body *")]
          .filter((el) => sticksOut(el) && !el.closest("nav.fixed"))
          .filter((el) => !el.parentElement?.closest(".overflow-x-auto, .overflow-hidden, .sr-only"))
          .filter((el) => ![...el.children].some(sticksOut))
          .slice(0, 8)
          .map((el) => {
            const box = el.getBoundingClientRect();
            const name = typeof el.className === "string" ? el.className : "";
            return `${el.tagName.toLowerCase()}.${name} "${(el.textContent ?? "").slice(0, 40)}" ${Math.round(box.left)}–${Math.round(box.right)}px`;
          });
      });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow, offenders.join("\n")).toBeLessThanOrEqual(0);
    });
  }

  test("everything can be reached with the keyboard", async ({ page }) => {
    await fakeServer(page);
    await page.goto("/customers");
    await expect(page.getByRole("heading", { name: "Customers" })).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
    await page.keyboard.press("Control+k");
    await expect(page.getByRole("combobox")).toBeFocused();
  });

  test("explains when the server is down", async ({ page }) => {
    await page.route("**/api/**", (route) => route.abort());
    await page.goto("/");
    await expect(page.getByRole("alert")).toContainText("Can't reach PartTrail");
  });
});
