import { test, expect } from "@playwright/test";
import sodium from "libsodium-wrappers";

test("Account Settings shows checked statuses and sends sealed key replacements", async ({ page }) => {
  await sodium.ready;
  const pair = sodium.crypto_box_keypair();
  const variant = sodium.base64_variants.ORIGINAL;
  const key = sodium.to_base64(pair.publicKey, variant);
  let decrypted: string | undefined;
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/session") return route.fulfill({ json: { authenticated: true, authRequired: true } });
    if (path === "/api/integrations") return route.fulfill({
      json: { statuses: { formfav: "connected", sportstatsapi: "restricted" },
        collections: { sportstatsapi: [{ date: "2026-11-29", requests: 2, matched: 3, unmatched: 1, conflicts: 0 }] },
        checkedAt: "2026-11-29T12:00:00Z", rotationEnabled: true },
    });
    if (path === "/api/integrations/public-key")
      return route.fulfill({ json: { key, key_id: "test-key-id" } });
    if (path === "/api/integrations/formfav") {
      const { encrypted_value, key_id } = route.request().postDataJSON();
      expect(key_id).toBe("test-key-id");
      expect(route.request().postData()).not.toContain("synthetic-api-key");
      decrypted = sodium.crypto_box_seal_open(
        sodium.from_base64(encrypted_value, variant), pair.publicKey, pair.privateKey, "text",
      );
      return route.fulfill({ json: { saved: true } });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/stables");
  await page.getByLabel("Account menu").click();
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Integrations" })).toBeVisible();
  const formfav = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "FormFav" }) });
  await expect(formfav.getByText("Connected", { exact: true })).toBeVisible();
  await expect(page.getByText("Plan or access restricted")).toBeVisible();
  await expect(page.getByRole("article").filter({ has: page.getByRole("heading", { name: "SportStatsAPI" }) }))
    .toContainText("2 API requests · 3 matched · 1 unmatched · 0 conflicts");
  await formfav.getByRole("button", { name: "Rotate key" }).click();
  await page.getByLabel("New API key").fill("synthetic-api-key");
  await formfav.getByRole("button", { name: "Save key" }).click();
  await expect(formfav.getByText("Awaiting next check")).toBeVisible();
  expect(decrypted).toBe("synthetic-api-key");
});
