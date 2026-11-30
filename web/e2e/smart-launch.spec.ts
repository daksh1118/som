import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const SMART_PORT = Number(process.env.SOM_E2E_SMART_PORT ?? 18090);
const ISS = `http://127.0.0.1:${SMART_PORT}/fhir`;
const WITH_DB = Boolean(process.env.SOM_E2E_DATABASE_URL);

async function launch(page: Page): Promise<void> {
  await page.goto(`/launch.html?iss=${encodeURIComponent(ISS)}&launch=e2e-launch-1`);
  // launch.html → discovery → /auth/authorize → back to "/" with code → token exchange (PKCE S256).
  await expect(page.getByLabel("Medicine").first()).toBeVisible({ timeout: 30_000 });
}

async function addDraft(page: Page, text: string): Promise<void> {
  await page.getByLabel("Medicine").first().fill(text);
}

test("EHR launch → live check against the real API → tiered alerts, coverage and synthetic banner", async ({ page }) => {
  await launch(page);
  // The code and state never remain in the address bar after the exchange.
  expect(page.url()).not.toContain("code=");
  await addDraft(page, "Synbrufen 400");
  // Patient p1 takes warfarin: the draft NSAID must raise an interaction from stored history.
  await expect(page.getByRole("region", { name: /High priority/ })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("SYNTHETIC KNOWLEDGE BASE — NOT FOR CLINICAL USE.").first()).toBeVisible();
  // Never "no problems found" on an incomplete check.
  await expect(page.getByText("No potential medication problems found")).toHaveCount(0);
  await expect(page.getByText(/Check incomplete|potential medication problem/).first()).toBeVisible();
});

test("real-browser accessibility: no axe violations, including colour contrast (jsdom cannot check it)", async ({ page }) => {
  await launch(page);
  await addDraft(page, "Synbrufen 400");
  await expect(page.getByRole("region", { name: /High priority/ })).toBeVisible({ timeout: 30_000 });
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
  expect(results.violations.map((v) => `${v.id}: ${v.nodes.length}`)).toEqual([]);
});

test("reflow at 320 CSS px: no horizontal scrolling of the page (WCAG 1.4.10)", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await launch(page);
  await addDraft(page, "Synbrufen 400");
  await expect(page.getByRole("region", { name: /High priority/ })).toBeVisible({ timeout: 30_000 });
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
});

test("a forged redirect (unknown state) is refused with a clear message", async ({ page }) => {
  await page.goto("/?code=forged&state=not-from-this-tab");
  await expect(page.getByText(/does not match a launch from this browser tab/)).toBeVisible();
});

test("override with a coded reason is recorded (needs PostgreSQL)", async ({ page }) => {
  test.skip(!WITH_DB, "set SOM_E2E_DATABASE_URL to run the persisted-actions flow");
  await launch(page);
  await addDraft(page, "Synbrufen 400");
  const high = page.getByRole("region", { name: /High priority/ });
  await expect(high).toBeVisible({ timeout: 30_000 });
  const card = high.getByRole("article").first();
  await card.getByRole("button", { name: "Override…" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.locator("label.radio").first().click(); // what a user clicks (the input is visually hidden)
  await dialog.getByRole("button", { name: "Record override" }).click();
  await expect(card.getByRole("status")).toContainText("Overridden");
});
