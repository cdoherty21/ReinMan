import { test, expect } from "@playwright/test";

const status = (over: Record<string, unknown> = {}) => ({
  guard: {
    paused: false, pauseReason: null, publicAccess: "private", verifiedAt: null, verified: false,
    storedBytes: 0, effective: { bytes: 0, classA: 0, classB: 0 }, internal: { classA: 0, classB: 0 },
    cloudflare: { bytes: null, classA: null, classB: null },
    limits: { bytes: 8e9, classA: 800000, classB: 8000000, verifyHours: 48 }, percent: 0, level: 0,
  },
  d1: { bytes: 210911232, engineRowsWrittenToday: 1234 },
  limits: [{ key: "imports_paused", value: 0, note: "" }, { key: "d1_storage_bytes", value: 400000000, note: "" }],
  archive: { documents: 0, objects: 0, logical_bytes: 0, stored_bytes: 0, verified: 0, released: 0, releasable: 0, last_stored: null, last_verified: null },
  documents: [{ status: "processed", n: 271 }], records: { races: 690, historical_winners: 5445, originals_in_d1: 250 },
  lastTraining: null, warnings: [], snapshots: [], log: [], failedImports: [],
  incompleteUploads: [{ id: 121, filename: "partial.pdf", size_bytes: 4093705, stored: 1572864 }], bucketBound: true,
  ...over,
});

for (const viewport of [{ width: 1280, height: 900 }, { width: 390, height: 844 }]) {
  test(`Storage & Infrastructure reports unmeasured values honestly and fails closed (${viewport.width}px)`, async ({ page }) => {
    await page.setViewportSize(viewport);
    const posted: string[] = [];
    await page.route("**/api/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
      if (path === "/api/integrations") return route.fulfill({ json: { statuses: {}, checkedAt: null, rotationEnabled: false } });
      if (path === "/api/infra/status") return route.fulfill({ json: status() });
      if (route.request().method() === "POST") { posted.push(path); return route.fulfill({ json: { ok: true } }); }
      return route.fulfill({ status: 404, json: {} });
    });
    page.on("dialog", (d) => d.accept());
    await page.goto("/settings");
    await expect(page.getByRole("heading", { name: "Storage & Infrastructure" })).toBeVisible();
    await expect(page.getByText("Stopped: Cloudflare usage not verified recently (fails closed)")).toBeVisible();
    await expect(page.getByText("Unavailable (no recent Cloudflare measurement)", { exact: false })).toBeVisible();
    await expect(page.getByText("not a billing cap enforced by Cloudflare", { exact: false })).toBeVisible();
    await expect(page.getByText("Not measured today").first()).toBeVisible();
    await expect(page.getByText("1 upload never finished. Upload the same files again to complete them.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Nothing to release yet" })).toBeDisabled();
    await page.getByRole("button", { name: "Pause R2" }).click();
    await expect.poll(() => posted).toContain("/api/infra/r2/pause");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    await page.screenshot({ path: `test-results/infra-${viewport.width}.png`, fullPage: true });
  });
}

test("release shows how many are left and says when everything is released", async ({ page }) => {
  let left = 30;
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
    if (path === "/api/integrations") return route.fulfill({ json: { statuses: {}, checkedAt: null, rotationEnabled: false } });
    if (path === "/api/infra/status") return route.fulfill({ json: status({ archive: { documents: 248, objects: 248, logical_bytes: 1, stored_bytes: 1,
      verified: 248, released: 248 - left, releasable: left, last_stored: null, last_verified: null } }) });
    if (path === "/api/infra/archive/release") {
      const n = Math.min(25, left); left -= n;
      return route.fulfill({ json: { released: n, remaining: left, message: left ? `Released ${n}. ${left} left; press again to continue.` : `Released ${n}. All verified originals are now served from R2.` } });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  page.on("dialog", (d) => d.accept());
  await page.goto("/settings");
  await page.getByRole("button", { name: "Release verified D1 copies (30 left)" }).click();
  await expect(page.getByText("Released 25. 5 left; press again to continue.")).toBeVisible();
  await page.getByRole("button", { name: "Release verified D1 copies (5 left)" }).click();
  await expect(page.getByText("All verified originals are now served from R2.")).toBeVisible();
  await expect(page.getByRole("button", { name: "All released (248 served from R2)" })).toBeDisabled();
});
