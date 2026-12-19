'use strict';
// Explicit host-supplied, already trusted localhost fixture. No TLS bypass flags.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.ARCADE_PLAYWRIGHT || 'playwright');
let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', data => input += data);
process.stdin.on('end', async () => {
  const config = JSON.parse(input), errors = [];
  let browser;
  try {
    browser = await chromium.launch({executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless: true});
    const context = await browser.newContext();
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(config.url);
    await page.locator('#workspace-title').getByText(config.role, {exact: false}).waitFor();
    assert(!page.url().includes('/join'));
    await page.reload();
    await page.locator('#workspace-title').getByText(config.role, {exact: false}).waitFor();
    await page.screenshot({path: config.screenshot, fullPage: true});
    assert.deepEqual(errors, []);
    process.stdout.write(JSON.stringify({outcome: 'pass', role: config.role, browser: browser.version(), errors,
      bootstrap: 'internal one-use handoff; role workspace and reload observed', tls: 'default Edge validation; no bypass',
      screenshot: config.screenshot}));
  } finally {
    if (browser) await browser.close();
  }
});
