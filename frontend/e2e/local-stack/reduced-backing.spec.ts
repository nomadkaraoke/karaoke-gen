/**
 * A second separation pass changed the backing vocals: the reviewer is offered both
 * versions, can hear and see each, and the one they pick is the one that is used.
 */
import { test, expect } from '@playwright/test';
import { API_URL, scenario, setFakeConfig, signInAs, uniqueEmail, waitForJobStatus } from './stack';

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
  });

  await test.step('the finish modal: choose the reduced version and complete', async () => {
    await page.goto(`/en/app/jobs#/${jobId}/review`);
    await page.reload();
    await page.getByRole('button', { name: /preview video/i }).click();
    const modal = page.getByRole('dialog');
    await expect(modal.getByTestId('backing-waveform-with_backing').locator('canvas')).toBeVisible();
    await expect(modal.getByTestId('backing-waveform-reduced_backing').locator('canvas')).toBeVisible();
    await modal.getByLabel('Instrumental + reduced backing vocals').check();
    await modal.getByRole('button', { name: /complete track/i }).click();
  });

  await waitForJobStatus(request, seeded.session_token, jobId, 'complete');
  const result = await (await request.get(`${API_URL}/api/test/jobs/${jobId}/review-result`)).json();
  expect(result.instrumental_selection).toBe('reduced_backing');
});
