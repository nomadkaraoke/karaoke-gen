/**
 * A second separation pass changed the backing vocals: the reviewer is offered both
 * versions, can hear and see each, and the one they pick is the one that is used. The
 * backing level they set is previewed live, submitted, and is the level in the final mix.
 */
import { test, expect } from '@playwright/test';
import { API_URL, scenario, setFakeConfig, signInAs, uniqueEmail, waitForJobStatus } from './stack';

const ADMIN_TOKEN = process.env.LOCAL_STACK_ADMIN_TOKEN || 'local-stack-admin';

test('both backing-vocals versions can be compared and the reduced one chosen', async ({ page, request }) => {
  const email = uniqueEmail('reduced-backing');
  await setFakeConfig(request, email, { backing_vocals: 'two_versions' });
  const seeded = await scenario(request, 'job_awaiting_review', { email });
  const jobId = seeded.job_id!;
  await signInAs(page, seeded);

  await test.step('the full screen: the waveform follows the version being played', async () => {
    await page.goto(`/en/app/jobs#/${jobId}/instrumental`);
    await expect(page.getByTestId('two-backing-versions')).toBeVisible();
    await expect(page.getByTestId('selection-option-reduced_backing')).toBeVisible();
    await expect(page.getByTestId('waveform-source')).toHaveText('Waveform: backing vocals');
    await page.getByRole('button', { name: 'Instrumental + Reduced Backing' }).click();
    await expect(page.getByTestId('waveform-source')).toHaveText('Waveform: reduced backing vocals');
    await expect
      .poll(() => page.locator('audio').first().evaluate((a: HTMLAudioElement) => a.src + a.readyState))
      .toMatch(/instrumental_reduced_backing.*[1-4]$/);

    // Mark the reduced version's section, compare with the other version, come back: the
    // region stays with the version it was marked on, and so does the custom mix.
    await page.getByRole('button', { name: '0:10 - 0:15' }).first().click();
    await expect(page.getByText('Custom Mix (1 muted)')).toBeVisible();
    await page.getByRole('button', { name: 'Instrumental + Backing', exact: true }).click();
    await expect(page.getByText('Custom Mix (1 muted)')).toBeHidden();
    await page.getByRole('button', { name: 'Instrumental + Reduced Backing' }).click();
    const sent = page.waitForRequest(/create-custom-instrumental/);
    await page.getByRole('button', { name: /create custom/i }).click();
    // The custom mix is built at the backing level shown on the screen (70% by default).
    await expect(page.getByTestId('backing-level-value')).toHaveText('70%');
    expect((await sent).postDataJSON()).toMatchObject({
      backing_source: 'reduced_backing', mute_regions: [{}], backing_vocals_level: 0.7,
    });
  });

  await test.step('the finish modal: choose the reduced version and complete', async () => {
    await page.goto(`/en/app/jobs#/${jobId}/review`);
    await page.reload();
    await page.getByRole('button', { name: /preview video/i }).click();
    const modal = page.getByRole('dialog');
    await expect(modal.getByTestId('backing-waveform-with_backing').locator('canvas')).toBeVisible();
    await expect(modal.getByTestId('backing-waveform-reduced_backing').locator('canvas')).toBeVisible();
    await modal.getByLabel('Instrumental + reduced backing vocals').check();

    // Backing vocals level: starts at the default, set it to 50%.
    const control = modal.getByTestId('backing-level-control');
    await expect(control).toBeVisible();
    await expect(control.getByTestId('backing-level-value')).toHaveText('70%');
    await control.getByRole('slider').focus();
    for (let i = 0; i < 4; i++) await page.keyboard.press('ArrowLeft');
    await expect(control.getByTestId('backing-level-value')).toHaveText('50%');

    // Live preview: the clean stem plus the reduced backing-only stem at 50% of its natural level.
    const mixInfo = await (await request.get(`${API_URL}/api/review/${jobId}/backing-mix`, {
      headers: { Authorization: `Bearer ${seeded.session_token}` },
    })).json();
    const natural = mixInfo.sources.reduced_backing.ratio;
    const preview = await page.evaluate(() => {
      const backing = document.querySelector('[data-testid="backing-level-audio"]') as HTMLAudioElement | null;
      const main = backing?.previousElementSibling as HTMLAudioElement | null;
      return backing && main ? { main: main.src, backing: backing.src, gain: backing.volume / main.volume } : null;
    });
    expect(preview).not.toBeNull();
    expect(decodeURIComponent(preview!.main)).toContain('instrumental_clean');
    expect(decodeURIComponent(preview!.backing)).toContain('backing_vocals_reduced');
    expect(preview!.gain).toBeCloseTo(0.5 * natural, 3);

    const completed = page.waitForRequest((r) => /\/api\/review\/[^/]+\/complete$/.test(r.url()) && r.method() === 'POST');
    await modal.getByRole('button', { name: /complete track/i }).click();
    expect((await completed).postDataJSON()).toMatchObject({
      instrumental_selection: 'reduced_backing', backing_vocals_level: 0.5,
    });
  });

  await waitForJobStatus(request, seeded.session_token, jobId, 'complete');
  const result = await (await request.get(`${API_URL}/api/test/jobs/${jobId}/review-result`)).json();
  // The video step mixed the reduced backing vocals in at 50% (the real mixer, as in production).
  expect(result.backing_vocals_level).toBe(0.5);
  expect(result.instrumental_selection).toBe('custom');
  expect(result.backing_vocals_mix).toMatchObject({ source: 'reduced_backing', level: 0.5, generated: true });

  // ...and the mixed audio really has the backing at 50%.
  const check = await (await request.get(`${API_URL}/api/admin/jobs/${jobId}/backing-mix-check`, {
    headers: { Authorization: `Bearer ${ADMIN_TOKEN}` },
  })).json();
  expect(check.source).toBe('reduced_backing');
  expect(check.measured_level).toBeGreaterThan(0.45);
  expect(check.measured_level).toBeLessThan(0.55);
});
