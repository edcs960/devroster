// The control of tests/test_capture_connections.py (T-194 7.5): the same browser and context
// settings as the capture worker, without its relay and launch arguments, so an observation page
// shows what it reaches when nothing stops it.
// node capture_control_browser.cjs <playwright module> <browser executable> <url>
// Prints "opened" once the page is asked for, closes on the line "close" (or the end of stdin).
'use strict';
const readline = require('node:readline');

const [modulePath, executable, url] = process.argv.slice(2);
const {chromium} = require(modulePath);

(async () => {
  const browser = await chromium.launch({executablePath: executable, headless: true, chromiumSandbox: true});
  const context = await browser.newContext({serviceWorkers: 'block', acceptDownloads: false});
  const page = await context.newPage();
  page.goto(url).catch(() => {});
  console.log('opened');
  const lines = readline.createInterface({input: process.stdin});
  const end = async () => {
    lines.close();
    await browser.close().catch(() => {});
    process.exit(0);
  };
  lines.on('line', line => { if (line === 'close') end(); });
  lines.on('close', end);
})().catch(error => {
  console.log('failed ' + String(error && error.message || error).split('\n')[0]);
  process.exit(1);
});
