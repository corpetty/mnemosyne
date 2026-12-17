import { expect, test } from '@playwright/test';
import { createServer, type Server } from 'node:http';
import { readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { makeWav, openApp } from './fixtures';

const BACKEND = 'http://127.0.0.1:8018';
const FILES = 8048; // a direct audio link (a podcast's episode file) the demo backend downloads

let server: Server;

test.beforeAll(async () => {
  const wav = readFileSync(makeWav(join(tmpdir(), 'mnemosyne-links'), 'episode-12.wav', 10));
  server = createServer((req, res) => {
    if (req.url !== '/episode-12.wav') return void res.writeHead(404).end();
    res.writeHead(200, { 'content-type': 'audio/wav', 'content-length': wav.length }).end(wav);
  });
  await new Promise<void>((done) => server.listen(FILES, '127.0.0.1', done));
});

test.afterAll(async ({ request }) => {
  server.close();
  await request.put(`${BACKEND}/api/settings`, { data: { meeting_types: [] } });
  const sessions: { id: string; name: string }[] = await (await request.get(`${BACKEND}/api/sessions`)).json();
  for (const s of sessions.filter((x) => x.name === 'episode-12')) await request.delete(`${BACKEND}/api/sessions/${s.id}`);
});

// A link pasted in the sidebar becomes a meeting: downloaded, transcribed, typed (the demo model
// picks the first type) and its page details kept as the "Link" notes.
test('a link becomes a transcribed meeting with a type', async ({ page, request }) => {
  await request.put(`${BACKEND}/api/settings`, {
    data: { meeting_types: [{ name: 'Podcast episode', match: 'zzz-no-title-match' }] }
  });
  await openApp(page);
  await page.getByRole('button', { name: 'Import', exact: true }).click();
  await page.getByRole('menuitem', { name: /A link/ }).click();
  await page.getByLabel('Link to import').fill(`http://127.0.0.1:${FILES}/episode-12.wav`);
  await page.getByLabel('Link to import').press('Enter');
  await expect(page.getByRole('heading', { name: 'episode-12' })).toBeVisible();
  await expect
    .poll(async () => {
      const sessions: { id: string; name: string }[] = await (await request.get(`${BACKEND}/api/sessions`)).json();
      const s = sessions.find((x) => x.name === 'episode-12');
      return s ? (await (await request.get(`${BACKEND}/api/sessions/${s.id}`)).json()).meeting_type : null;
    }, { timeout: 20_000 })
    .toBe('Podcast episode');
  await page.getByRole('button', { name: /^Transcript/ }).click();
  await expect(page.getByText('release').first()).toBeVisible();
});
