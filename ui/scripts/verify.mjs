import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdir, readFile, writeFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import assert from 'node:assert/strict';
import { setTimeout as pause } from 'node:timers/promises';

// Exercise the actual static bundle and read-only API, including a fresh environment.
const server = spawn('python3', ['../controller/ui_server.py', '--port', '18090'], { stdio: 'ignore' });
let browser;
let receiptServer;
let temporary;
try {
  for (let i = 0; i < 40; i++) {
    try { if ((await fetch('http://127.0.0.1:18090')).ok) break; } catch {}
    await pause(100);
  }
  assert.equal((await fetch('http://127.0.0.1:18090/api/snapshot')).status, 503);
  assert.equal((await fetch('http://127.0.0.1:18090/api/snapshot', { method: 'POST' })).status, 501);
  browser = await chromium.launch({ executablePath: process.env.HV2PVE_CHROMIUM, headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1120 }, deviceScaleFactor: 1 });
  page.setDefaultTimeout(8000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.goto('http://127.0.0.1:18090');
  await page.getByRole('heading', { name: 'Bring your own environment' }).waitFor();
  assert.equal(await page.getByRole('button', { name: 'Export receipt' }).isDisabled(), true);
  assert.equal(await page.getByText('HV2PVE-LAB01', { exact: true }).count(), 0);
  await page.getByRole('link', { name: 'Explore verified lab demo' }).click();
  await page.getByRole('heading', { name: 'HV2PVE-LAB01', exact: true }).waitFor();
  await mkdir('../artifacts/ui', { recursive: true });
  await page.screenshot({ path: '../artifacts/ui/desktop.png', fullPage: true });
  console.log('desktop snapshot captured');
  await page.getByRole('tab', { name: 'Captures' }).click();
  await page.getByRole('button', { name: /Capture 1/ }).click();
  assert.equal(await page.getByText('4248', { exact: true }).count(), 1);
  await page.getByRole('tab', { name: /Readiness/ }).click();
  assert.equal(await page.getByText('Application consistency', { exact: true }).count(), 1);
  await page.getByRole('tab', { name: 'Overview', exact: true }).click();
  await page.getByRole('button', { name: /HV2PVE-LAB01 Linux/ }).click();
  assert.equal(await page.getByRole('tab', { name: 'Overview', exact: true }).count(), 0);
  await page.getByRole('button', { name: /HV2PVE-LAB01 Linux/ }).click();
  await page.getByRole('textbox', { name: 'Search migrations' }).fill('does not exist');
  await page.getByText('No migrations match', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Clear filters' }).click();
  await page.getByRole('combobox', { name: 'Filter migrations' }).selectOption('Needs attention');
  await page.getByText('No migrations match', { exact: true }).waitFor();
  await page.getByRole('button', { name: 'Clear filters' }).click();
  console.log('interactions passed');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Export receipt' }).click();
  assert.equal((await download).suggestedFilename(), 'hv2pve-lab-receipt.json');
  await page.getByRole('button', { name: 'Infrastructure', exact: true }).click();
  await page.getByRole('heading', { name: 'hv2pve-hv01', exact: true }).waitFor();
  await page.getByRole('button', { name: 'Validation', exact: true }).click();
  await page.getByRole('heading', { name: 'Native RCT rehearsal passed' }).waitFor();
  await page.getByRole('button', { name: /Migrations/ }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: '../artifacts/ui/mobile.png', fullPage: true });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  assert.deepEqual(errors, []);
  await page.goto(new URL('../dist/index.html', import.meta.url).href);
  await page.getByRole('heading', { name: 'HV2PVE-LAB01', exact: true }).waitFor();
  temporary = await mkdtemp(join(tmpdir(), 'hv2pve-ui-'));
  const receiptPath = join(temporary, 'receipt.json');
  const receipt = JSON.parse(await readFile('src/demo.json', 'utf8'));
  receipt.environment.name = 'Portable test';
  receipt.validation.captures = receipt.validation.captures.slice(0, 1);
  receipt.migration.name = 'guest-alpha';
  receipt.migration.destination_node = 'target-node';
  receipt.migration.destination_network = 'isolated-test';
  await writeFile(receiptPath, JSON.stringify(receipt));
  receiptServer = spawn('python3', ['../controller/ui_server.py', '--port', '18091', '--receipt', receiptPath], { stdio: 'ignore' });
  for (let i = 0; i < 40; i++) { try { if ((await fetch('http://127.0.0.1:18091')).ok) break; } catch {} await pause(100); }
  await page.goto('http://127.0.0.1:18091');
  await page.getByRole('heading', { name: 'guest-alpha', exact: true }).waitFor();
  assert.equal(await page.getByText('target-node', { exact: true }).count(), 1);
  assert.equal(await page.getByText('Portable test', { exact: false }).count(), 1);
  await page.getByRole('tab', { name: 'Captures' }).click();
  assert.equal(await page.getByText('4248', { exact: true }).count(), 1);
  receipt.validation.all_full_digests_match = false;
  await writeFile(receiptPath, JSON.stringify(receipt));
  assert.equal((await fetch('http://127.0.0.1:18091/api/snapshot')).status, 503);
  assert.deepEqual(errors, []);
  console.log('PASS: fresh environment, read-only API, demo, search/filter, queue, tabs, capture receipts, export, navigation, mobile overflow, offline artifact; no browser errors.');
} finally { await browser?.close(); server.kill(); receiptServer?.kill(); if (temporary) await rm(temporary, { recursive: true, force: true }); }
