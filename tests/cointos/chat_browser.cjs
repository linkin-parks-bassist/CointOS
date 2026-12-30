// Two tabs share browser storage but keep their own SSE windows and drafts.
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const [, , url, job] = process.argv;
(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    const context = await browser.newContext({serviceWorkers:'block', hasTouch:job === 'media'});
    context.setDefaultTimeout(5000);
    const tabs = await Promise.all([context.newPage(), context.newPage()]);
    const [a, b] = tabs;
    const open = async (page, id, count) => {
      await page.goto(`${url}/dashboard/chat?to=${id}`);
      await page.waitForFunction(n => document.querySelectorAll('#feed article').length === n, count);
    };
    const rows = page => page.locator('#feed article div').allTextContents();
    const send = async (page, text) => {
      await page.fill('textarea', text);
      await page.click('form button');
    };
    if (job === 'header') {
      let phase = 'running';
      await a.route('**/dashboard/chat/phases', route => route.fulfill({json:{planner:phase}}));
      await a.goto(`${url}/dashboard/chat?to=planner`);
      const captures = [];
      for (phase of ['running', 'refreshing_context', 'idle']) {
        await a.waitForSelector(`#phase[data-state="${phase}"]`);
        assert.equal(await a.locator('#phase').innerText(), phase.replaceAll('_', ' '));
        assert(await a.locator(`.agent[aria-current=true] .state[data-state="${phase}"]`).count());
        captures.push(await a.locator('main header').evaluate(node => node.outerHTML));
      }
      if (process.env.CHAT_HEADER) {
        const style = await a.locator('style').first().textContent();
        require('node:fs').writeFileSync(process.env.CHAT_HEADER,
          `<!doctype html><meta charset="utf-8"><title>Fixture headers</title><style>${style}body{display:block}</style><main>${captures.join('\n')}</main>`);
      }
      return;
    }
    if (job === 'media') {
      const fs = require('node:fs');
      await open(a, 'planner', 1);
      const tiles = a.locator('article .media');
      await a.waitForSelector('article video');
      await a.waitForSelector('article img');
      await a.getByText('broken.jpg', {exact:true}).waitFor();
      assert.deepEqual(await a.locator('article a').allTextContents(), ['notes.pdf', 'broken.jpg']);
      assert.equal(await tiles.count(), 2);
      assert(await a.locator('article div').evaluate(el => el.childNodes[2].textContent === 'Photo and video'));
      for (const width of [1200, 375]) {
        await a.setViewportSize({width, height:850});
        const [photo, clip] = await Promise.all([a.locator('article img').boundingBox(), a.locator('article video').boundingBox()]);
        assert(photo.width > 200 && photo.width <= 420 && photo.width === clip.width);
        assert.equal(photo.height, photo.width);
        assert(Math.abs(clip.height - clip.width * 9/16) < 1);
        assert(await a.locator('#feed').evaluate(el => el.scrollWidth === el.clientWidth));
      }
      const cdp = await context.newCDPSession(a);
      for (const [i, name] of ['photo.png','clip.webm'].entries()) {
        const tile = tiles.nth(i), view = tile.locator('.view');
        await view.tap();
        await a.waitForSelector(i ? 'dialog video' : 'dialog img');
        await a.keyboard.press('Escape');
        await tile.locator('.options').click();
        const [download] = await Promise.all([a.waitForEvent('download'), a.locator('#save a').click()]);
        assert.equal(download.suggestedFilename(), name);
        assert.deepEqual(fs.readFileSync(await download.path()), fs.readFileSync(`${process.argv[4]}/${name}`));
        const {x, y} = await view.boundingBox();
        await cdp.send('Input.dispatchTouchEvent', {type:'touchStart',touchPoints:[{x:x+18,y:y+18}]});
        await a.waitForSelector('#save a');
        await cdp.send('Input.dispatchTouchEvent', {type:'touchEnd',touchPoints:[]});
        assert(await a.locator('#save a').isVisible());
        assert.equal(await a.locator('#save a').getAttribute('download'), name);
        assert.equal(await a.locator('dialog[open]').count(), 0);
        const [saved] = await Promise.all([a.waitForEvent('download'), a.locator('#save a').tap()]);
        assert.deepEqual(fs.readFileSync(await saved.path()), fs.readFileSync(`${process.argv[4]}/${name}`));
      }
      await a.locator('article video').evaluate(v => v.play());
      await a.waitForFunction(() => document.querySelector('article video').currentTime > 0.2);
      return;
    }
    if (job === 'images') {
      await open(a, 'planner', 2);
      await a.waitForFunction(() => document.querySelectorAll('#feed img').length === 2);
      const photo = a.locator('article div img'), thumbnail = a.locator('article.mine small img');
      assert.equal(await photo.getAttribute('src'), await thumbnail.getAttribute('src'));
      assert.equal(await photo.evaluate(img => img.naturalWidth), 512);
      assert.doesNotMatch(await a.locator('#feed').innerText(), /attachments\//);
      for (const width of [1200, 375]) {
        await a.setViewportSize({width, height:850});
        const full = await photo.boundingBox(), mini = await thumbnail.boundingBox();
        assert(full.width > 200 && full.width <= 420 && full.height <= 440);
        assert(mini.width > 32 && mini.width <= 104 && mini.height <= 76);
        assert(await a.locator('#feed').evaluate(el => el.scrollWidth === el.clientWidth));
        if (process.env.CHAT_SCREENSHOT) await a.screenshot({path:`${process.env.CHAT_SCREENSHOT}-${width}.png`});
      }
      return;
    }
    await Promise.all(tabs.map(page => open(page, 'planner', 100)));
    await a.click('#feed button');
    await a.waitForFunction(() => document.querySelectorAll('#feed article').length === 103);
    await a.fill('textarea', 'unsent draft');
    await send(b, 'first');
    await a.getByText('first', {exact:true}).waitFor();
    assert.equal(await a.inputValue('textarea'), 'unsent draft');
    await Promise.all([send(a, 'left'), send(b, 'right')]);
    await Promise.all(tabs.map(page => page.waitForFunction(() =>
      document.querySelectorAll('#feed article.mine').length === 3)));
    const left = await rows(a), right = await rows(b);
    assert.deepEqual(left.slice(0,103), Array.from({length:103}, (_, i) => String(i)));
    assert.deepEqual(left.slice(-3).sort(), ['first','left','right']);
    assert.deepEqual(right, left.slice(3));
    // Drop the receipt only after the real HTTP handler committed the message.
    const ids = [];
    await a.route('**/chat/messages', async route => {
      ids.push(route.request().postDataJSON().id);
      if (ids.length > 1) return route.continue();
      assert.equal((await route.fetch()).status(), 200);
      await route.abort();
    });
    await send(a, 'retry me');
    await a.getByText(/Try sending again/).waitFor();
    await send(b, 'meanwhile');
    await a.getByText('meanwhile', {exact:true}).waitFor();
    assert.equal(await a.inputValue('textarea'), 'retry me');
    await a.click('form button');
    await a.waitForFunction(() => document.querySelector('textarea').value === '');
    assert.equal(ids.length, 2);
    assert.equal(ids[0], ids[1]);
    for (const page of tabs) {
      await page.getByText('meanwhile', {exact:true}).waitFor();
      assert.deepEqual((await rows(page)).slice(-2), ['retry me', 'meanwhile']);
    }
    console.error('PASS interleaving, independent history and draft, lost acknowledgement');
    await Promise.all(tabs.map(page => open(page, job, 1)));
    for (const page of tabs) assert.deepEqual(await rows(page), ['Archived']);
    // Simulate the second page missing removal while in the back-forward cache.
    await b.evaluate(() => window.onpagehide());
    console.log('expire');
    await new Promise(resolve => process.stdin.once('data', resolve));
    await b.evaluate(() => window.onpageshow());
    const cleared = await Promise.allSettled(tabs.map(page => page.waitForFunction(() =>
      !location.search && !document.querySelector('#feed article') && document.querySelector('textarea').disabled)));
    assert.deepEqual(cleared.map(r => r.status), ['fulfilled','fulfilled'], 'live and reconnect removal');
    console.error('PASS archive, expiry in live and reconnecting tabs');
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exitCode = 1;});
