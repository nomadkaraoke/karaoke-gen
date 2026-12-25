/**
 * Backing vocals level (docs/BACKING-VOCALS-LEVEL.md) in the production E2E: set the level
 * in the review UI, check the live preview plays it, and check the finished job's mixed
 * instrumental really has the backing vocals at that level.
 */
import { expect, type Locator, type Page, type APIRequestContext } from '@playwright/test';

/** The level the daily sets: far enough from the 70% default that a no-op can't pass. */
export const E2E_BACKING_LEVEL = 0.5;

const STEP = 0.05; // the slider's step

/** Move a level slider to `level` with the keyboard (Home = 0%, then up in 5% steps). */
async function setSlider(page: Page, control: Locator, level: number): Promise<void> {
  await control.getByRole('slider').focus();
  await page.keyboard.press('Home');
  for (let i = 0; i < Math.round(level / STEP); i++) await page.keyboard.press('ArrowRight');
  await expect(control.getByTestId('backing-level-value')).toHaveText(`${Math.round(level * 100)}%`);
}

async function naturalRatio(
  request: APIRequestContext, apiUrl: string, jobId: string, adminToken: string, source: string,
): Promise<number> {
  const resp = await request.get(`${apiUrl}/api/review/${jobId}/backing-mix`, {
    headers: { Authorization: `Bearer ${adminToken}` },
  });
  expect(resp.ok(), `backing-mix ${resp.status()}`).toBe(true);
  const ratio = (await resp.json()).sources?.[source]?.ratio;
  expect(ratio, `no natural backing level for ${source}`).toBeGreaterThan(0);
  return ratio;
}

/**
 * Finish modal ("Complete Track" path): choose "Instrumental + backing vocals", set the level,
 * and check the preview plays the clean stem + backing-only stem at level × natural ratio.
 * Returns false (and changes nothing) when the job has no backing-vocals option.
 */
export async function setBackingLevelInFinishModal(
  page: Page, request: APIRequestContext, apiUrl: string, jobId: string, adminToken: string,
  level = E2E_BACKING_LEVEL,
): Promise<boolean> {
  const modal = page.getByRole('dialog');
  // Starts-with: the label can carry a "✓ recommended" badge.
  const backing = modal.getByLabel(/^Instrumental \+ backing vocals/);
  if (!(await backing.isVisible().catch(() => false))) {
    console.log('  Backing level: this job offers no backing-vocals instrumental — not exercised');
    return false;
  }
  await backing.check();
  // The control appears once the natural level has loaded (fitted server-side on first use).
  const control = modal.getByTestId('backing-level-control');
  await expect(control, 'backing level control never appeared for a backing selection').toBeVisible({ timeout: 90_000 });
  await expect(control.getByTestId('backing-level-value')).toHaveText('70%');
  await setSlider(page, control, level);

  const ratio = await naturalRatio(request, apiUrl, jobId, adminToken, 'with_backing');
  const preview = await page.evaluate(() => {
    const el = document.querySelector('[data-testid="backing-level-audio"]') as HTMLAudioElement | null;
    const main = el?.previousElementSibling as HTMLAudioElement | null;
    return el && main ? { main: main.src, backing: el.src, gain: el.volume / main.volume } : null;
  });
  expect(preview, 'live preview: no backing-only player').not.toBeNull();
  expect(preview!.main).toContain('/clean');
  expect(preview!.backing).toContain('/backing_vocals');
  expect(preview!.gain).toBeCloseTo(level * ratio, 3);
  console.log(`  Backing level set to ${level * 100}% in the finish modal; preview gain ${preview!.gain.toFixed(3)} (natural ratio ${ratio})`);
  return true;
}

/**
 * Instrumental screen: choose "With Backing Vocals" and set the level. Returns false when
 * there is no backing option or no level control (then the caller keeps its old choice).
 */
export async function setBackingLevelOnInstrumentalScreen(page: Page, level = E2E_BACKING_LEVEL): Promise<boolean> {
  const option = page.locator('.selection-option:has-text("With Backing Vocals")').first();
  // Wait for it to render (isVisible() doesn't wait): only a job without backing lacks it.
  if (!(await option.waitFor({ state: 'visible', timeout: 30_000 }).then(() => true, () => false))) {
    console.log('  Backing level: no "With Backing Vocals" option — not exercised');
    return false;
  }
  await option.click();
  const control = page.getByTestId('backing-level-control');
  await expect(control, 'backing level control never appeared for a backing selection').toBeVisible({ timeout: 90_000 });
  await setSlider(page, control, level);
  console.log(`  Backing level set to ${level * 100}% on the instrumental screen`);
  return true;
}

/** After completion: the job saved the level, the video worker mixed it, and the audio has it. */
export async function verifyBackingLevelApplied(
  request: APIRequestContext, apiUrl: string, jobId: string, adminToken: string, level = E2E_BACKING_LEVEL,
): Promise<void> {
  const resp = await request.get(`${apiUrl}/api/admin/jobs/${jobId}/backing-mix-check`, {
    headers: { Authorization: `Bearer ${adminToken}` },
    timeout: 120_000,
  });
  expect(resp.ok(), `backing-mix-check ${resp.status()}`).toBe(true);
  const check = await resp.json();
  console.log(`  backing-mix-check: ${JSON.stringify(check)}`);
  expect(check.saved_level).toBe(level);
  expect(check.instrumental_selection).toBe('custom');
  expect(check.mix).toMatchObject({ source: 'with_backing', level, generated: true });
  // Measured from the mixed file against the clean and backing stems (Opus transcodes: ±5%).
  expect(check.measured_level).toBeGreaterThan(level - 0.05);
  expect(check.measured_level).toBeLessThan(level + 0.05);
}
