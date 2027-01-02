// Run with Node Playwright and Chromium. No live agents or desktop required.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../../cointos/transcript.html'), 'utf8');

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport:{width:980,height:650}});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    const output = 'one\ntwo\nthree\nfour\nfive\nsix\nseven';
    const tool = {type:'tool', name:'shell', status:'running', input:{command:'echo\nhello'}};
    const thought = {type:'reasoning', text:'Check `input`'};
    const parts = [thought, tool,
      {type:'tool', name:'grep', status:'error', input:{pattern:'needle', path:'./src'}, error:output},
      {type:'text', text:'# Result\n- **See `this`** in /src/app.py\n```html\n<img onerror=bad>\n```'}];
    const messages = [
      {index:1,role:'user',parts:[{type:'text',text:'*literal* <img src=x>'}]},
      {index:2,role:'assistant',created:'noon',parts}
    ];
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/dashboard/transcript') return route.fulfill({contentType:'text/html',body:html});
      if (url.pathname !== '/dashboard/transcript/data') return route.abort();
      const history = url.searchParams.get('before') === '1';
      return route.fulfill({json:{execution:'a',name:'Agent',total:3,before:history ? 0 : 1,
        messages:history ? [{index:0,role:'user',parts:[{type:'text',text:'earlier\n'.repeat(40)}]}] : messages}});
    });
    await page.goto('http://localhost/dashboard/transcript?to=job%2B1');
    const el = selector => page.locator(selector);
    await el('.shell .running').waitFor();
    assert.equal(await el('#chat').getAttribute('href'), '/dashboard/chat?to=job%2B1');
    assert.equal(await el('.user>b').innerText(),'you');
    assert.equal(await el('.user pre').innerText(),'*literal* <img src=x>');
    assert.equal(await el('img').count(),0);
    assert.equal(await el('.source code').innerText(),'<img onerror=bad>');
    assert.equal(await el('.bullet b code').innerText(),'this');
    assert.equal(await el('.bullet .path').innerText(),'/src/app.py');
    assert.equal(await el('.command').innerText(),'$ echo hello');
    assert.equal(await el('.line .error').innerText(),'✗');
    assert(await el('.thought code').isVisible());
    await el('.thought summary').focus();
    await page.keyboard.press('Enter');
    assert(!await el('.thought code').isVisible());
    await page.keyboard.press('Tab');
    assert(await el('.shell summary').evaluate(n => n === document.activeElement && getComputedStyle(n).outlineStyle === 'solid'));
    await page.keyboard.press('Enter');
    thought.text += ' again';
    Object.assign(tool,{status:'completed',output});
    await el('.shell .ok').waitFor();
    assert.equal(await el('.shell .output').innerText(),output);
    assert(!await el('.thought code').isVisible());
    await page.keyboard.press('Enter');
    assert.deepEqual(await el('.preview').evaluateAll(nodes => nodes.map(n =>
      Math.round(n.clientHeight / parseFloat(getComputedStyle(n).lineHeight)))),[6,4]);
    await page.setViewportSize({width:375,height:600});
    assert(await page.evaluate(() => document.documentElement.scrollWidth === innerWidth));
    await el('#older').click();
    await el('[data-index="0"]').waitFor();
    assert.deepEqual(await el('article').evaluateAll(rows => rows.map(r => r.index)),[0,1,2]);
    await page.waitForSelector('#live[aria-pressed=false]');
    await el('#live').click();
    await page.waitForFunction(() => innerHeight + scrollY >= document.documentElement.scrollHeight - 1);
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
})();
