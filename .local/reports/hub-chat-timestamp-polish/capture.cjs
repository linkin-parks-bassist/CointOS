// Run from the repository root with Node Playwright and CHROMIUM_PATH.
const {chromium} = require('playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const before = require('node:child_process').execFileSync('git', ['show','6ba8f0de:cointos/chat.html']);
const agents = [
  {id:'planner',name:'Planner',state:'running'},
  {id:'maps',name:'Maps',parent:'planner',state:'idle'},
  {id:'studio',name:'Studio',state:'idle'},
  {id:'notes',name:'Field notes',state:'waiting'},
  {id:'archive',name:'Archive',archived:true,state:'finished'}
];
const messages = [
  {mine:true,text:'Which walk has the best view of the bay?'},
  {to_chat:true,text:'Take the ridge trail from the lighthouse. The first lookout faces east, so it’s a good place to catch the sunrise.'},
  {recipient:'maps',text:'Check the distance to the lookout.'},
  {to_chat:true,text:'The lookout is 1.8 km from the trailhead.'},
  {mine:true,text:'Is there a shorter route?'},
  {to_chat:true,text:'Yes. Start at the north gate and follow the blue markers for 600 metres.'},
  {mine:true,text:'Perfect.'}
].map((m,i)=>({seq:i+1,at:1798621200+i*60,publisher:'planner',...m}));
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    for (const [name,body] of Object.entries({before,after:fs.readFileSync('cointos/chat.html')})) {
      const page = await browser.newPage({timezoneId:'UTC',locale:'en-AU',serviceWorkers:'block'});
      const live=name==='after' && process.env.LIVE;
      const url=live ? 'https://halomit.tail4e6fb2.ts.net/dashboard/chat/' : 'http://localhost/dashboard/chat/';
      await page.route('**/*',r=>r.request().resourceType()==='document'
        ? live ? r.continue() : r.fulfill({body,contentType:'text/html'}) : r.fulfill({json:{}}));
      const client=await page.context().newCDPSession(page);
      await client.send('Network.setCacheDisabled',{cacheDisabled:true});
      await page.addInitScript(({agents,messages})=>{
        window.EventSource = class {
          constructor(){queueMicrotask(()=>this.onmessage({data:JSON.stringify({agents,messages})}));}
          addEventListener(){}
          close(){}
        };
      },{agents,messages});
      for (const width of [1280,390]) {
        await page.setViewportSize({width,height:844});
        await page.goto(url);
        if(live){
          const response=await page.reload();
          assert.equal(response.status(),200);
          assert.deepEqual(await response.body(),body);
          console.log('Hard reload',url,'200, byte-identical');
        }
        await page.goto(url+'?to=planner');
        await page.waitForSelector('article:last-child',{timeout:3000});
        for(const font of [13,16]) {
          await page.evaluate(z=>document.querySelectorAll('article>div+small').forEach(el=>el.style.fontSize=z===13?'':z+'px'), font);
          await page.screenshot({path:`${__dirname}/${name}-${width}-${font}.png`});
          assert(await page.evaluate(()=>['body','main header','#feed','form'].every(s=>{
            const el=document.querySelector(s);return el.scrollWidth===el.clientWidth;
          })));
          const gaps=await page.locator('article').evaluateAll(nodes=>nodes.map(n=>{
            const baseline=el=>{
              const probe=document.createElement('span');
              probe.style.display='inline-block';
              el.append(probe);
              const y=probe.getBoundingClientRect().y;
              probe.remove();
              return y;
            };
            return baseline(n.querySelector('div+small'))-baseline(n.querySelector('div'));
          }));
          console.log(name,width,font,gaps);
          if(name==='after'){
            assert(gaps.includes(0));
            assert(gaps.every(d=>d===0 || d===24));
            if(width===390) assert(gaps.includes(24));
          }
        }
      }
      await page.close();
    }
  } finally {await browser.close();}
})();
