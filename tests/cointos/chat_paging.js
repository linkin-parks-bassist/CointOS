// Evaluate this function in a fresh, isolated copy of cointos/chat.html.
// Before loading the page, stub window.EventSource = class {close(){} addEventListener(){}}.
// For example: await page.evaluate(readFileSync('tests/cointos/chat_paging.js', 'utf8') + '()');
(async () => {
  const check = (condition, reason) => { if (!condition) throw Error(reason); };
  const range = (start, end) => Array.from({length:end-start+1}, (_, i) => ({
    seq:i+start, text:String(i+start), at:1700000000, publisher:'planner', recipient:'user', to_chat:true
  }));
  const emit = (start, end, reset=false) => stream.onmessage({data:JSON.stringify({messages:range(start,end), reset})});
  const verify = (start, end) => check([...feed.querySelectorAll('article div')].map(n => n.textContent).join() ===
    range(start,end).map(m => m.text).join(), `expected ordered rows ${start}–${end}`);
  const planner = {id:'planner'};
  select(planner);
  emit(10,15,true);
  emit(15,17);
  emit(14,18,true);
  verify(10,18);
  select(planner);
  emit(106,205,true);
  const older = () => feed.querySelector('button');
  check(older(), 'missing Load older');
  feed.scrollTop = 0;
  const anchor = feed.querySelector('article'), top = anchor.getBoundingClientRect().top;
  let resolve, url;
  window.fetch = path => new Promise(done => {url = new URL(path, location.href); resolve = done;});
  const page = older().onclick();
  check(url.searchParams.get('before') === '106' && url.searchParams.get('to') === 'planner', 'wrong cursor');
  emit(205,207);
  emit(109,208,true);
  resolve(Response.json(range(6,105)));
  await page;
  verify(6,208);
  check(Math.abs(anchor.getBoundingClientRect().top-top)<2, 'viewport moved');
  emit(111,210,true);
  verify(6,210);
  const last = older().onclick();
  resolve(Response.json(range(1,5)));
  await last;
  verify(1,210);
  check(!older(), 'unnecessary older control');
  emit(321,420,true);
  check(url.searchParams.get('before') === '321', 'missing reconnect gap fetch');
  resolve({ok:true, json:() => range(221,320)});
  await new Promise(done => setTimeout(done));
  resolve({ok:true, json:() => range(211,220)});
  await new Promise(done => setTimeout(done));
  verify(1,420);
  select(planner);
  emit(106,205,true);
  const stale = older().onclick();
  select({id:'other'});
  emit(500,500,true);
  resolve(Response.json(range(6,105)));
  await stale;
  verify(500,500);
})
