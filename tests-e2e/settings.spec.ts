import { expect, test } from '@playwright/test';
import { openApp } from './fixtures';

test('settings are saved and survive a reload', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Transcription', exact: true }).click();
  const glossary = page.locator('textarea[placeholder*="->"]');
  await glossary.fill('Waku\nwalk you -> Waku');
  await page.getByRole('button', { name: 'Save settings' }).click();
  await expect(page.getByText('Settings saved')).toBeVisible();

  await page.reload();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Transcription', exact: true }).click();
  await expect(page.locator('textarea[placeholder*="->"]')).toHaveValue('Waku\nwalk you -> Waku');
});

test('spoken language can replace a saved locale and survive a reload', async ({ page }) => {
  const url = 'http://127.0.0.1:8018/api/settings';
  const { values } = await (await page.request.get(url)).json();
  try {
    await page.request.put(url, { data: { language: 'en_GB' } });
    const transcription = async () => {
      await page.getByRole('button', { name: 'Settings', exact: true }).click();
      await page.getByRole('button', { name: 'Transcription', exact: true }).click();
    };
    await openApp(page);
    await transcription();
    const language = page.getByRole('combobox', { name: 'Spoken language' });
    await expect(page.getByLabel('Language code')).toHaveValue('en_GB');
    await language.selectOption({ label: 'Russian (Русский)' });
    await expect(page.getByLabel('Language code')).toBeHidden();
    await page.getByRole('button', { name: 'Save settings' }).click();
    await expect(page.getByText('Settings saved')).toBeVisible();
    await page.reload();
    await transcription();
    await expect(language).toHaveValue('ru');
    await page.getByRole('combobox', { name: 'Transcriber', exact: true }).selectOption('whisperx');
    const model = page.getByLabel('Whisper model');
    await model.selectOption('medium.en');
    await expect(page.getByText(/medium\.en is English-only/)).toBeVisible();
    await model.selectOption('large-v3');
    await expect(page.getByText(/medium\.en is English-only/)).toBeHidden();
    await language.selectOption({ label: 'Detect automatically' });
    await expect(language).toHaveValue('');
  } finally {
    await page.request.put(url, { data: { language: values.language } });
  }
});

test('spoken language previews Automatic before saving and flags English-only engines', async ({ page }) => {
  const api = 'http://127.0.0.1:8018/api';
  const settings = await (await page.request.get(`${api}/settings`)).json();
  const system = await (await page.request.get(`${api}/system`)).json();
  Object.assign(settings.values, {
    language: 'en', transcriber: 'auto', live_transcriber: 'auto', live_transcription: true,
    whisper_model_size: 'medium.en'
  });
  await page.route('**/api/settings', (route) => route.fulfill({ json: settings }));
  await page.route(/\/api\/system(\?.*)?$/, (route) => {
    const language = new URL(route.request().url()).searchParams.get('auto_language') ?? 'en';
    return route.fulfill({ json: {
      ...system, phonon: true,
      transcriber_in_use: language === 'en' ? 'phonon' : 'whisperx',
      live_transcriber_in_use: language === 'en' ? 'phonon' : 'parakeet'
    } });
  });
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const transcription = page.getByRole('button', { name: 'Transcription', exact: true });
  await transcription.click();
  const language = page.getByLabel('Spoken language');
  const transcriber = page.getByRole('combobox', { name: /^Transcriber/ });
  const model = page.getByLabel('Whisper model');
  const whisperWarning = page.getByText(/medium\.en is English-only/);
  const phononWarning = page.getByText(/Phonon-2 is English-only/);
  await expect(page.getByText('Uses phonon here.')).toBeVisible();
  await language.selectOption('ru');
  await expect(page.getByText('Uses whisperx here.')).toBeVisible();
  await expect(whisperWarning).toBeVisible();
  await expect(model).toHaveValue('medium.en');
  await model.selectOption('large-v3');
  await expect(whisperWarning).toBeHidden();
  await expect(transcriber).toHaveValue('auto');
  await model.selectOption('medium.en');
  await transcriber.selectOption('phonon');
  await expect(phononWarning).toBeVisible();
  await expect(whisperWarning).toBeHidden();
  await transcriber.selectOption('parakeet');
  await expect(phononWarning).toBeHidden();
  await expect(model).toBeHidden();

  await page.getByRole('button', { name: 'Recording', exact: true }).click();
  const live = page.getByRole('combobox', { name: /^Live transcriber/ });
  await expect(page.getByText('Uses parakeet here.')).toBeVisible();
  await live.selectOption('phonon');
  await expect(phononWarning).toBeVisible();
  await page.getByLabel('Show live transcript while recording').uncheck();
  await expect(phononWarning).toBeHidden();
  await page.getByLabel('Show live transcript while recording').check();
  await transcription.click();
  await transcriber.selectOption('phonon');
  await expect(phononWarning).toContainText('final and live transcripts');
  await transcriber.selectOption('parakeet');
  await page.getByRole('button', { name: 'Recording', exact: true }).click();
  await live.selectOption('whisperx');
  await expect(whisperWarning).toBeVisible();
  await transcription.click();
  await expect(whisperWarning).toBeVisible();
  await expect(model).toHaveValue('medium.en');
  await language.selectOption('en');
  await expect(whisperWarning).toBeHidden();
});

test('a failed spoken language preview clears stale hints but keeps platform settings', async ({ page }) => {
  const system = await (await page.request.get('http://127.0.0.1:8018/api/system')).json();
  await page.route(/\/api\/system\?auto_language=/, route => {
    if (new URL(route.request().url()).searchParams.get('auto_language') === 'ru') {
      return route.fulfill({ status: 503, json: { detail: 'Unavailable' } });
    }
    return route.fulfill({ json: { ...system, platform: 'Darwin 24', transcriber_in_use: 'parakeet' } });
  });
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Transcription', exact: true }).click();
  await page.getByLabel('Spoken language').selectOption('en');
  await page.getByRole('combobox', { name: /^Transcriber/ }).selectOption('auto');
  const hint = page.getByText('Uses parakeet here.');
  await expect(hint).toBeVisible();
  const failed = page.waitForResponse('**/api/system?auto_language=ru');
  await page.getByLabel('Spoken language').selectOption('ru');
  await failed;
  await expect(hint).toBeHidden();
  await page.getByRole('button', { name: 'Recording', exact: true }).click();
  const source = page.getByRole('radiogroup', { name: 'Calendar source' });
  await expect(source.getByText('No calendar')).toBeVisible();
  await expect(source.getByText("This computer's calendars")).toBeHidden();
});

test('the demo provider is the only one listed', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'AI', exact: true }).click();
  await expect(page.getByText('Provider status')).toBeVisible();
  const status = page.locator('section', { has: page.getByText('Provider status') });
  await expect(status.getByText('demo', { exact: true })).toBeVisible();
  await expect(status.getByText('1 model', { exact: true })).toBeVisible();
  await expect(status.getByText('ollama', { exact: true })).toHaveCount(0);
});

test('settings are grouped in tabs', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const tabs = page.getByRole('navigation', { name: 'Settings sections' });
  for (const [tab, heading] of [
    ['General', 'Troubleshooting'],
    ['Recording', 'Auto-record'],
    ['Transcription', 'Names and terms'],
    ['AI', 'Search and Ask'],
    ['Notes', 'GitHub issues'],
    ['Devices and people', 'This computer']
  ]) {
    await tabs.getByRole('button', { name: tab, exact: true }).click();
    await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
  }
});

test('Devices and people: this computer, my devices, people and links, with the rest under Advanced', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('navigation', { name: 'Settings sections' }).getByRole('button', { name: 'Devices and people', exact: true }).click();

  // This computer: three cards, the current role selected (a main computer here).
  const roles = page.getByRole('radiogroup', { name: 'What this computer is' });
  await expect(roles.getByRole('radio', { name: /^Main computer/ })).toBeChecked();
  await expect(page.getByText('Your devices reach this computer while Mnemosyne runs.')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Host a team on this computer' })).toBeVisible();
  await roles.getByText('Team server', { exact: true }).click();
  await expect(
    page.getByText('On a team server, library sync, laptops and sharing with people are off.')
  ).toBeVisible();
  await expect(page.getByRole('link', { name: 'team server guide' })).toBeVisible();
  await roles.getByText('Main computer', { exact: true }).click();

  // My devices: Add a device offers a computer or a phone.
  await expect(page.getByRole('heading', { name: 'My devices' })).toBeVisible();
  await page.getByRole('button', { name: 'Add a device' }).click();
  await expect(page.getByRole('button', { name: 'A laptop or another computer' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'A phone', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'A phone', exact: true }).click();
  await expect(page.getByLabel('Phone address')).toBeVisible();

  await expect(page.getByRole('heading', { name: 'People', exact: true })).toBeVisible();
  await expect(page.getByLabel('Meetings people share with you appear in Ask')).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Links for people without Mnemosyne' })).toBeVisible();
  await expect(page.getByText('New pages expire after')).toBeVisible();

  // Advanced is collapsed until opened.
  const advanced = page.locator('details', { has: page.getByText('Advanced', { exact: true }) });
  await expect(advanced.getByText('Use Mnemosyne\'s relay and notes server')).toBeHidden();
  await advanced.getByText('Advanced', { exact: true }).click();
  await expect(advanced.getByText('Use Mnemosyne\'s relay and notes server')).toBeVisible();
  await expect(advanced.getByText('Relays (comma-separated)')).toBeVisible();
  await expect(advanced.getByText('Connect to a backend by address')).toBeVisible();
  await expect(advanced.getByText('Let paired computers reach this computer from anywhere')).toBeVisible();
});

test('a setting moved to Devices and people is saved with its Save button', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('navigation', { name: 'Settings sections' }).getByRole('button', { name: 'Devices and people', exact: true }).click();
  const ask = page.getByLabel('Meetings people share with you appear in Ask');
  await ask.check();
  await page.getByRole('button', { name: 'Save settings' }).click();
  await expect(page.getByText('Settings saved')).toBeVisible();
  const { values } = await (await page.request.get('http://127.0.0.1:8018/api/settings')).json();
  expect(values.shared_in_ask).toBe(true);
  await ask.uncheck();
  await page.getByRole('button', { name: 'Save settings' }).click();
  await expect(page.getByText('Settings saved')).toBeVisible();
});

test('copy diagnostics puts a report without secrets on the clipboard', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'General', exact: true }).click();
  await page.getByRole('button', { name: 'Copy diagnostics' }).click();
  await expect(page.getByText('Diagnostics copied')).toBeVisible();
  await expect(page.getByText('Backend log:')).toBeVisible();
  const text = await page.evaluate(() => navigator.clipboard.readText());
  expect(text).toContain('## Mnemosyne diagnostics');
  expect(text).toContain("transcriber = 'demo'");
  expect(text).toMatch(/obsidian_vault_path = <set>/); // a path with the user's name in it
});

test('report a problem copies the report and opens a GitHub issue with only the title', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await context.route('https://github.com/**', (route) => route.fulfill({ body: 'stub' })); // never GitHub
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'General', exact: true }).click();
  await page.getByRole('button', { name: 'Report a problem…' }).click();
  const dialog = page.getByRole('dialog', { name: 'Report a problem' });
  await expect(dialog.getByLabel('Diagnostics (editable)')).toHaveValue(/## Mnemosyne diagnostics/);
  await dialog.getByLabel('Title').fill('Echo canceller picks the wrong mic');
  await dialog.getByLabel('What happened?').fill('It used the webcam mic.');

  const popup = context.waitForEvent('page');
  await dialog.getByRole('button', { name: 'Copy and open GitHub' }).click();
  const url = new URL((await popup).url());
  expect(url.origin + url.pathname).toBe('https://github.com/corpetty/mnemosyne/issues/new');
  expect(url.searchParams.get('title')).toBe('Echo canceller picks the wrong mic');
  expect(url.searchParams.get('body')).not.toContain('Mnemosyne diagnostics'); // not in the link
  const report = await page.evaluate(() => navigator.clipboard.readText());
  expect(report).toContain('It used the webcam mic.');
  expect(report).toContain('## Mnemosyne diagnostics');
  await expect(dialog).toBeHidden();
});

test('the calendar can be turned off, or read from the desktop', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Recording', exact: true }).click();
  const source = page.getByRole('radiogroup', { name: 'Calendar source' });
  await source.getByText("This computer's calendars").click();
  await expect(page.getByText('GNOME Settings → Online Accounts')).toBeVisible();
  await source.getByText('No calendar').click();
  await expect(page.getByRole('button', { name: 'Test', exact: true })).toBeHidden();
  await page.getByRole('button', { name: 'Save settings' }).click();
  await expect(page.getByText('Settings saved')).toBeVisible();
  await page.reload();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await page.getByRole('button', { name: 'Recording', exact: true }).click();
  await expect(page.getByRole('radio', { name: 'No calendar' })).toBeChecked();
  // Put it back for the specs that follow.
  await page.getByRole('radiogroup', { name: 'Calendar source' }).getByText('Private ICS address').click();
  await page.getByRole('button', { name: 'Save settings' }).click();
  await expect(page.getByText('Settings saved')).toBeVisible();
});

// The app scrolls inside its panes, never as a page: an element poking out below the window
// (the calendar radios once did, 400 px) let the wheel move the whole app up over the window.
test('settings never make the page taller than the window', async ({ page }) => {
  await openApp(page);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const tabs = page.getByRole('navigation', { name: 'Settings sections' });
  for (const tab of ['General', 'Recording', 'Transcription', 'AI', 'Notes', 'Devices and people']) {
    await tabs.getByRole('button', { name: tab, exact: true }).click();
    const [scrollHeight, height] = await page.evaluate(() => [
      document.documentElement.scrollHeight,
      window.innerHeight
    ]);
    expect(scrollHeight, tab).toBeLessThanOrEqual(height);
  }
  await page.mouse.move(600, 400);
  for (let i = 0; i < 10; i++) await page.mouse.wheel(0, 2000);
  expect(await page.evaluate(() => document.scrollingElement!.scrollTop)).toBe(0);
});
