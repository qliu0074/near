// Run only against the isolated mock stack. No model calls or external services.
const assert = require('node:assert/strict');
const {chromium} = require('../web/node_modules/playwright');
const origin = 'http://localhost:3000';

async function prepare(page) {
  const response = await page.request.get(origin + '/v1/health', {maxRedirects: 0});
  assert.equal(response.status(), 200);
  const health = await response.json();
  assert(health.provider === 'mock' && health.development_only === true, 'Expected a development mock API');
  await page.goto(origin);
  await page.getByLabel('Email', {exact: true}).fill(`latency-${Date.now()}@example.com`);
  await page.getByRole('button', {name: 'Send code', exact: true}).click();
  const code = (await page.locator('.notice').innerText()).match(/\d{6}/)[0];
  await page.getByLabel('Verification code').fill(code);
  await page.getByRole('button', {name: 'Sign in / Sign up →'}).click();
  await page.getByLabel('Name', {exact: true}).fill('Sprout');
  await page.getByLabel('Background, personality, and appearance').fill('A fictional bookshop owner.');
  await page.getByRole('checkbox').check();
  await page.getByRole('button', {name: 'Let the story begin →'}).click();
  await page.locator('#message').waitFor();
  assert.equal(await page.locator('#chat-mode').inputValue(), 'normal');
  await page.getByText('Live sync connected', {exact: false}).waitFor();
}

async function timeTurn(page, number) {
  const text = `今天读了一本好书。第 ${number} 次测试。`;
  await page.locator('#message').fill(text);
  const send = page.getByRole('button', {name: 'Send ↑'});
  await send.evaluate((button, text) => {
    const history = document.querySelector('.messages');
    const before = history.querySelectorAll('.message.assistant').length;
    window.turnTiming = new Promise((resolve, reject) => {
      button.addEventListener('click', () => {
        const start = performance.now();
        const frames = new Map();
        function sample() {
          const elapsed = performance.now() - start;
          if (elapsed > 15000 || document.querySelector('[role=alert]')) {
            reject(new Error('No confirmed reply or page error'));
            return;
          }
          const reply = history.querySelectorAll('.message.assistant')[before];
          const paragraph = reply?.querySelector('p');
          if (paragraph?.textContent.trim()) {
            const rect = paragraph.getBoundingClientRect();
            const bounds = history.getBoundingClientRect();
            if (rect.height && rect.top < Math.min(bounds.bottom, innerHeight) && rect.bottom > Math.max(bounds.top, 0)) {
              const content = paragraph.textContent;
              if (!frames.has(content)) frames.set(content, elapsed);
              const user = reply.previousElementSibling;
              if (reply.querySelector('.message-actions') && user?.querySelector('p')?.textContent === text) {
                resolve({firstVisibleMs: frames.values().next().value, fullVisibleMs: frames.get(content), historyMs: elapsed});
                return;
              }
            }
          }
          requestAnimationFrame(sample);
        }
        requestAnimationFrame(sample);
      }, {capture: true, once: true});
    });
  }, text);
  let gets = 0;
  const count = request => {
    if (request.method() === 'GET' && request.url().startsWith(origin + '/v1/')) gets++;
  };
  page.on('request', count);
  try {
    await send.click();
    const result = await page.evaluate(() => window.turnTiming);
    // Include the next one-second sync poll when counting follow-up reads.
    await page.waitForTimeout(1100);
    return {...result, gets};
  } finally {
    page.off('request', count);
  }
}

(async () => {
  const browser = await chromium.launch({headless: true,
    ...(process.env.NEAR_BROWSER_CHANNEL ? {channel: process.env.NEAR_BROWSER_CHANNEL} : {})});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}, serviceWorkers: 'block'});
    await prepare(page);
    const warmup = await timeTurn(page, 0);
    const samples = [];
    for (let i = 1; i <= 8; i++) samples.push(await timeTurn(page, i));
    const summary = {};
    for (const field of Object.keys(warmup)) {
      const values = samples.map(row => row[field]).sort((a, b) => a - b);
      const half = values.length / 2;
      summary[field] = {median: (values[half-1] + values[half]) / 2, p95: values[Math.ceil(values.length * 0.95)-1]};
    }
    console.log(JSON.stringify({
      provider: 'mock', mode: 'normal', browser: browser.version(),
      timing: 'Click event to animation frame with visible first text, full text and confirmed history row',
      gets: 'Browser API GETs during click and reply, plus 1100 ms after history confirmation',
      summary, warmup, samples,
    }, (_, value) => typeof value === 'number' ? Math.round(value * 10) / 10 : value, 2));
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
