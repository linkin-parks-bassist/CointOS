const {chromium}=require('playwright');
(async()=>{
const b=await chromium.launch({executablePath:process.env.CHROME,args:['--no-sandbox']});
try {
const p=await b.newPage({viewport:{width:390,height:844}});p.on('pageerror',e=>console.error(e));
const url='http://127.0.0.1:4222/dashboard/transcript?to=' + encodeURIComponent(process.env.HUB_LIVE_JOB) + '';
let last, samples=[];
p.on('response',async r=>{if(!r.url().includes('/data?'))return;let x=await r.json(),m=x.messages.at(-1),text=m.parts.find(a=>a.type==='text')?.text;
if(!text)return;
await p.waitForTimeout(70);const display=await p.locator('article:last-child > pre').allTextContents();
if(!display.includes(text))return;
if(last?.id===m.id && text.startsWith(last.text) && text.length>last.text.length)samples.push([m.index,last.text.length,text.length]);
if(last?.text!==text) console.log(new Date().toISOString(),m.index,text.length,'DOM=HTTP',JSON.stringify(samples));last={id:m.id,text};});
await p.goto(url);await p.waitForSelector('article');console.log('loaded');
for(let i=0;i<240 && samples.length<3;i++)await p.waitForTimeout(500);
if(!samples.length)throw Error('No incremental text');
}finally{await b.close()}
})();
