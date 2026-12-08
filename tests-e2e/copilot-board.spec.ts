import { expect, test } from '@playwright/test';
import { openApp } from './fixtures';

// The live copilot's board of topics (backend services/copilot_board.py). The demo route
// `POST /api/demo/copilot/{id}?board=1` stands in for "the copilot ran" (routes/demo.py
// DEMO_BOARD_OPS): topics "Waku migration" and "Beta testers", an answered question, a parked subject.
const BACKEND = 'http://127.0.0.1:8018';
const NAMES = ['board-panel', 'board-notes', 'board-typed'];

test.afterEach(async ({ request }) => {
  await request.put(`${BACKEND}/api/settings`, { data: { copilot_to_notes: true, meeting_types: [] } });
  const sessions: { id: string; name: string }[] = await (await request.get(`${BACKEND}/api/sessions`)).json();
  for (const s of sessions.filter((x) => NAMES.includes(x.name))) await request.delete(`${BACKEND}/api/sessions/${s.id}`);
});

test('the copilot shows topics, what is discussed now, and what was decided', async ({ page, request }) => {
  // Not writing into the notes: the panel shows the whole board.
  await request.put(`${BACKEND}/api/settings`, { data: { copilot_to_notes: false } });
  const { id } = await (await request.post(`${BACKEND}/api/sessions`, { data: { name: 'board-panel' } })).json();
  expect((await request.post(`${BACKEND}/api/demo/copilot/${id}?board=1`)).ok()).toBeTruthy();
  await openApp(page);
  await page.getByText('board-panel').first().click();
  const board = page.getByLabel('Copilot board');
  await expect(board).toContainText('Beta testers');
  await expect(board).toContainText('since 2:00');
  const topics = board.getByRole('list', { name: 'Topics' });
  await expect(topics.getByRole('button', { name: /Beta testers/ })).toHaveAttribute('aria-expanded', 'true'); // the current topic
  await expect(topics.getByRole('button', { name: /Waku migration/ })).toHaveAttribute('aria-expanded', 'false');
  await topics.getByRole('button', { name: /Waku migration/ }).click();
  await expect(topics).toContainText('The migration is code complete');
  await expect(topics).toContainText('Yes, since Monday');
  await expect(board).toContainText('Hold the beta until the docs are ready');
  await expect(board).toContainText('Send the beta invites');
  await expect(board).toContainText('Who tests the Android build?');
  await expect(board).toContainText('Pricing for teams');
});

test('the board goes into the notes topic by topic', async ({ request }) => {
  const { id } = await (await request.post(`${BACKEND}/api/sessions`, { data: { name: 'board-notes' } })).json();
  const ran = await (await request.post(`${BACKEND}/api/demo/copilot/${id}?board=1`)).json();
  test.skip(ran.added === 0, 'no notes sidecar on this backend');
  await expect(async () => {
    const notes: string = (await (await request.get(`${BACKEND}/api/sessions/${id}`)).json()).notes;
    const headings = notes.split('\n').filter((l) => l.startsWith('#'));
    expect(headings).toEqual(['## Copilot', '### Waku migration', '### Beta testers', '### Parked']);
    expect(notes).toContain('Answered: Is the relay ready?: Yes, since Monday');
  }).toPass({ timeout: 10_000 });
});

test("the meeting type's board sections and watch-for show on the board", async ({ page, request }) => {
  await request.put(`${BACKEND}/api/settings`, {
    data: {
      copilot_to_notes: false,
      meeting_types: [{ name: 'Board standup', board_sections: ['Blockers'], watch_for: ['docs', 'release date'] }]
    }
  });
  const { id } = await (await request.post(`${BACKEND}/api/sessions`, { data: { name: 'board-typed' } })).json();
  expect((await request.put(`${BACKEND}/api/sessions/${id}/meeting-type`, { data: { name: 'Board standup' } })).ok()).toBeTruthy();
  expect((await request.post(`${BACKEND}/api/demo/copilot/${id}?board=1`)).ok()).toBeTruthy();
  await openApp(page);
  await page.getByText('board-typed').first().click();
  const board = page.getByLabel('Copilot board');
  const watch = board.getByLabel('Watch for');
  await expect(watch).toContainText('✓ docs');
  await expect(watch).toContainText('release date');
  const topics = board.getByRole('list', { name: 'Topics' });
  await topics.getByRole('button', { name: /Waku migration/ }).click();
  await expect(topics).toContainText('Blockers');
  await expect(topics).toContainText('Docs are not ready');
});
