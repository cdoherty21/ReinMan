import { expect, test } from "@playwright/test";

test("retry queues only the selected failed document", async ({ page }) => {
  let queued = false;
  await page.route("**/api/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") {
      return route.fulfill({ json: { authenticated: true, authRequired: true } });
    }
    if (path === "/api/documents/5/retry") {
      expect(route.request().method()).toBe("POST");
      queued = true;
      return route.fulfill({ json: { queued: true } });
    }
    if (path === "/api/documents") {
      return route.fulfill({ json: { rows: [
        { id: 5, filename: "failed.pdf", uploaded_at: "2026-11-29T19:00:00Z",
          status: queued ? "pending" : "error", error: queued ? null : "Extraction timed out" },
        { id: 6, filename: "good.pdf", uploaded_at: "2026-11-29T19:00:00Z", status: "processed" },
      ] } });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/documents");
  await expect(page.getByRole("button", { name: /Retry scan for good.pdf/ })).toHaveCount(0);
  await page.getByRole("button", { name: "Retry scan for failed.pdf" }).click();
  await expect(page.getByRole("status")).toContainText("failed.pdf queued for another scan.");
  await expect(page.getByText("Awaiting automatic scan")).toBeVisible();
  await expect(page.getByRole("button", { name: /Retry scan/ })).toHaveCount(0);
});
