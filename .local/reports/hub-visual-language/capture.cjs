// Run from the repository root with Node Playwright and CHROMIUM_PATH.
const {chromium} = require('playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const before = require('node:child_process').execFileSync('git', ['show','4cb8be23:cointos/chat.html']);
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
      await page.route('**/*',r=>new URL(r.request().url()).pathname === '/dashboard/chat'
        ? r.fulfill({body,contentType:'text/html'}) : r.fulfill({json:{}}));
      await page.addInitScript(({agents,messages})=>{
        window.EventSource = class {
          constructor(){queueMicrotask(()=>this.onmessage({data:JSON.stringify({agents,messages})}));}
          addEventListener(){}
          close(){}
        };
      },{agents,messages});
      for (const width of [1280,390]) {
        await page.setViewportSize({width,height:844});
        await page.goto('http://localhost/dashboard/chat?to=planner');
        await page.waitForSelector('article:last-child',{timeout:3000});
        await page.screenshot({path:`${__dirname}/${name}-${width}.png`});
        if(name==='after'){
          assert(await page.evaluate(()=>['body','main header','#feed','form'].every(s=>{
            const el=document.querySelector(s);return el.scrollWidth===el.clientWidth;
          })));
          const offsets=await page.locator('article').evaluateAll(nodes=>nodes.map(n=>{
            const lines=n.querySelector('div').getClientRects();
            return n.querySelector('small').getBoundingClientRect().y-lines[lines.length-1].y;
          }));
          console.log(width,offsets);
          assert(Math.abs(offsets.at(-1))<10);
          if(width===390) assert(offsets.some(d=>d>=20));
        }
      }
      await page.close();
    }
  } finally {await browser.close();}
})();
