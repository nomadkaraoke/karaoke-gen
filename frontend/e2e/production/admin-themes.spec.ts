import { test, expect } from "@playwright/test";

/**
 * Admin theme management, production (read-only: nothing is saved).
 *
 * - The public theme list only has published themes (no tenant portal themes).
 * - /admin/themes lists every theme, including unpublished and portal themes.
 * - Opening the editor on the default theme renders a server preview.
 *
 * Run with:
 *   KARAOKE_ADMIN_TOKEN=xxx npx playwright test e2e/production/admin-themes.spec.ts \
 *     --config=playwright.production.config.ts --reporter=list
 */

const PROD_URL = "https://gen.nomadkaraoke.com";
const API_URL = "https://api.nomadkaraoke.com";
const adminToken = process.env.KARAOKE_ADMIN_TOKEN || "";

test("public theme list only offers published themes", async ({ request }) => {
  const body = await (await request.get(`${API_URL}/api/themes`)).json();
  const themes = body.themes as Array<{ id: string; published: boolean }>;
  expect(themes.length).toBeGreaterThan(0);
  expect(themes.every((t) => t.published)).toBe(true);
  // Tenant portal themes are never public.
  for (const id of ["randy-vild", "vocalstar", "singa"]) {
    expect(themes.map((t) => t.id)).not.toContain(id);
  }
});

test.describe("Admin themes page", () => {
  test.beforeEach(async ({ page }) => {
    test.skip(!adminToken, "Set KARAOKE_ADMIN_TOKEN to run admin checks");
    await page.addInitScript((t) => localStorage.setItem("karaoke_access_token", t), adminToken);
  });

  test("lists every theme and previews one in the editor", async ({ page }) => {
    await page.goto(`${PROD_URL}/admin/themes`);
    await expect(page.getByRole("heading", { name: "Themes" })).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("theme-row-nomad")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("theme-row-randy-vild")).toContainText("portal only");

    await page.getByTestId("edit-nomad").click();
    const editor = page.getByTestId("tenant-theme-editor");
    await expect(editor.getByText("Edit theme: Nomad Karaoke")).toBeVisible();
    await expect(editor.getByTestId("preview-title_card")).toHaveAttribute("src", /^data:image\/jpeg;base64,/, {
      timeout: 60_000,
    });
    // Close without saving.
    await editor.getByRole("button", { name: "Close", exact: true }).first().click();
  });
});
