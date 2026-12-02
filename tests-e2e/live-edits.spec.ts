import { expect, test } from '@playwright/test';

const BACKEND = 'http://127.0.0.1:8018';

// A live line heard wrong is corrected while recording: shown corrected and marked, kept by the
// backend for the final transcript, and set back by typing what was heard.
test('a live line can be corrected while recording', async ({ page, request }) => {
  const created = await request.post(`${BACKEND}/api/sessions`, { data: { name: 'live-edits' } });
  const { id } = await created.json();
  // Capturing for real needs PipeWire (and would record this machine): the recording in
  // progress is stood in for, the corrections go to the demo backend.
  await page.route(/\/api\/audio\/active$/, (route) =>
    route.fulfill({
      json: [
        {
          session_id: id,
          started_at: Date.now() / 1000 - 30,
          device_ids: [1],
          part: 0,
          live: true,
          live_segments: [
            { source: 'mic', segment: { text: 'We ship the nemo seen app', speaker: 'Me', start: 3, end: 5 } }
          ]
        }
      ]
    })
  );
  await page.goto('/');
  const line = page.getByText('We ship the nemo seen app');
  await expect(line).toBeVisible();

  // Escape leaves it as it was.
  await line.hover();
  await page.getByRole('button', { name: 'Correct the line' }).click();
  const input = page.getByRole('textbox', { name: 'Correct the line' });
  await input.fill('something else');
  await input.press('Escape');
  await expect(line).toBeVisible();

  // Enter keeps the correction.
  await line.dblclick();
  await input.fill('We ship the Mnemosyne app');
  await input.press('Enter');
  await expect(page.getByText('We ship the Mnemosyne app')).toBeVisible();
  await expect(page.getByText('edited', { exact: true })).toBeVisible();
  const edits = await (await request.get(`${BACKEND}/api/sessions/${id}/live-edits`)).json();
  expect(edits).toEqual([
    expect.objectContaining({
      source: 'mic',
      start: 3,
      end: 5,
      heard: 'We ship the nemo seen app',
      text: 'We ship the Mnemosyne app'
    })
  ]);

  // Typed back to what was heard, the correction goes.
  await page.getByText('We ship the Mnemosyne app').dblclick();
  await input.fill('We ship the nemo seen app');
  await input.press('Enter');
  await expect(page.getByText('edited', { exact: true })).toHaveCount(0);
  await expect.poll(async () => (await request.get(`${BACKEND}/api/sessions/${id}/live-edits`)).json()).toEqual([]);
});
