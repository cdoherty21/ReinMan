import { test, expect } from "@playwright/test";

async function mockApi(page: import("@playwright/test").Page) {
  await page.route("**/api/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
    return route.fulfill({ status: 404, json: { error: "not found" } });
  });
}

test("desktop: the account menu opens on hover and closes when the pointer leaves or after a click away", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await mockApi(page);
  await page.goto("/stables");
  const toggle = page.getByLabel("Account menu");
  const settings = page.getByRole("link", { name: "Settings", exact: true });
  await toggle.hover();
  await expect(settings).toBeVisible();
  await page.mouse.move(10, 600);
  await expect(settings).toBeHidden();
  await toggle.click();
  await expect(settings).toBeVisible();
  await page.mouse.click(10, 600);
  await expect(settings).toBeHidden();
  await toggle.click();
  await page.keyboard.press("Escape");
  await expect(settings).toBeHidden();
});

test("mobile: tapping the account menu opens it and tapping anywhere else closes it", async ({ browser }) => {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  const page = await context.newPage();
  await mockApi(page);
  await page.goto("/stables");
  await page.getByLabel("Menu", { exact: true }).tap();
  const settings = page.getByRole("link", { name: "Settings", exact: true });
  await page.getByLabel("Account menu").tap();
  await expect(settings).toBeVisible();
  await page.locator("main").tap({ position: { x: 20, y: 20 } });
  await expect(settings).toBeHidden();
  await context.close();
});
