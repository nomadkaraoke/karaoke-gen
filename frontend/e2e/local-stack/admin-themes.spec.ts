/**
 * Admin theme management on the local stack (real backend, fake workers):
 * create a theme as a copy, edit + save it in the shared theme editor, publish
 * it (it then appears in the customer theme list), unpublish it again, and
 * apply it to a job waiting for review from the admin job page.
 */
import { expect, test } from '@playwright/test';
import { API_URL, scenario, signInAs } from './stack';

const ADMIN_TOKEN = process.env.LOCAL_STACK_ADMIN_TOKEN || 'local-stack-admin';
const SHOTS = process.env.ADMIN_THEMES_SCREENSHOT_DIR;

async function publicThemeIds(request: import('@playwright/test').APIRequestContext): Promise<string[]> {
  const body = await (await request.get(`${API_URL}/api/themes`)).json();
  return body.themes.map((t: { id: string }) => t.id);
}

test('admin creates, edits, publishes and applies a theme', async ({ page, request }) => {
  test.setTimeout(180_000);
  const name = `E2E Theme ${Date.now().toString(36)}`;
  await signInAs(page, { email: 'admin', session_token: ADMIN_TOKEN, credits: 0 });

  await page.goto('/admin/themes');
  await expect(page.getByRole('heading', { name: 'Themes' })).toBeVisible();
  await expect(page.locator('[data-testid^="theme-row-"]').first()).toBeVisible({ timeout: 30_000 });
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/themes-list.png`, fullPage: true });

  // Create (copy of the default theme) -> the editor opens on it
  await page.getByTestId('new-theme').click();
  await page.getByLabel('Name').fill(name);
  await page.getByTestId('create-theme').click();
  const editor = page.getByTestId('tenant-theme-editor');
  await expect(editor.getByText(`Edit theme: ${name}`)).toBeVisible();
  await expect(editor.getByRole('tab').first()).toBeVisible({ timeout: 30_000 });
  if (SHOTS) {
    await page.waitForTimeout(4_000); // let the server preview render
    await page.screenshot({ path: `${SHOTS}/theme-editor.png` });
  }

  // Edit the end-screen closing message and save
  await editor.getByRole('tab', { name: 'End screen' }).click();
  await editor.getByRole('textbox', { name: 'Closing message', exact: true }).fill('MERRY CHRISTMAS');
  await editor.getByRole('button', { name: 'Save theme', exact: true }).click();
  await expect(editor.getByRole('button', { name: 'Save theme', exact: true })).toBeDisabled({ timeout: 30_000 });
  await editor.getByRole('button', { name: 'Close', exact: true }).first().click();

  const themeId = name.toLowerCase().replace(/[^a-z0-9]+/g, '-');
  const row = page.getByTestId(`theme-row-${themeId}`);
  await expect(row).toBeVisible();
  await expect(row.getByText('Admin only')).toBeVisible();
  expect(await publicThemeIds(request)).not.toContain(themeId);

  // Publish -> customers see it; unpublish -> they don't
  await page.getByTestId(`publish-${themeId}`).click();
  await expect(row.getByText('All customers')).toBeVisible();
  await expect.poll(() => publicThemeIds(request)).toContain(themeId);
  await page.getByTestId(`publish-${themeId}`).click();
  await expect(row.getByText('Admin only')).toBeVisible();
  await expect.poll(() => publicThemeIds(request)).not.toContain(themeId);

  // Apply the (unpublished) theme to a job waiting for review
  const user = await scenario(request, 'job_awaiting_review');
  await page.goto(`/admin/jobs?id=${user.job_id}`);
  const control = page.getByTestId('job-theme-control');
  const select = control.getByLabel('Theme');
  await expect(select).toBeEnabled({ timeout: 30_000 });
  await select.selectOption(themeId);
  await control.getByTestId('apply-theme').click();
  await expect(page.getByText('Title and end screens are being regenerated.', { exact: true }).first())
    .toBeVisible({ timeout: 30_000 });
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/job-theme-applied.png` });

  const job = await (await request.get(`${API_URL}/api/jobs/${user.job_id}`, {
    headers: { Authorization: `Bearer ${ADMIN_TOKEN}` },
  })).json();
  expect(job.theme_id).toBe(themeId);
  expect(job.style_params_gcs_path).toContain(`jobs/${user.job_id}/style/`);
});
