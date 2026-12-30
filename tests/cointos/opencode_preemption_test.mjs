import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { setTimeout as sleep } from 'node:timers/promises';
import plugin from '../../cointos/opencode_inbox_plugin.mjs';
import { startInbox } from './opencode_preemption_fixture.mjs';

const calls = [];
let active = false, pending = false, last;
const server = createServer((req, res) => {
  calls.push(req.method + ' ' + req.url);
  if (req.url === '/api/session/active') res.end(JSON.stringify({data: active ? {ses_test: {type:'running'}} : {}}));
  else if (req.url.endsWith('/background')) res.writeHead(204).end();
  else if (req.url.endsWith('/inbox')) res.end(JSON.stringify({data: pending ? [last] : []}));
  else res.writeHead(404).end();
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const inbox = await startInbox(plugin, {
  prompt: async p => { last = p; calls.push('prompt'); },
  interrupt: async p => { calls.push('interrupt ' + p.resume); },
});
async function check(events, expected) {
  inbox.send(events);
  for (let i = 0; i < 100 && calls.length < expected.length; i++) await sleep(10);
  await sleep(20);
  assert.deepEqual(calls.splice(0), expected);
}
const voice = seq => ({id:'speech_' + seq, seq, type:'words', stream:'voice.0123456789abcdef', brief:'speech ' + seq});
const activeCheck = 'GET /api/session/active';
const blocked = [activeCheck, 'prompt', 'POST /api/session/ses_test/background', 'GET /api/session/ses_test/inbox'];
try {
  await check([voice(1)], [activeCheck, 'prompt']);
  assert.equal(last.resume, true);
  active = true;
  await check([voice(1), voice(2), voice(3)], blocked);
  assert.equal(last.text, 'speech 2\n\n---\n\nspeech 3');
  pending = true;
  await check([voice(4)], [...blocked, 'interrupt true']);
  const event = seq => ({id:'evt_' + seq, seq, type:'message.sent', stream:'agent.messages', brief:'event ' + seq});
  await check([event(5)], [...blocked, 'interrupt true']);
  await check([event(5), {...voice(6), preempt:false}, {...event(7), preempt:false}], ['prompt']);
  assert.equal(last.delivery, 'steer');
  assert.equal(last.text, 'speech 6\n\n---\n\nevent 7');
  await check([{...event(8), preempt:true}, {...voice(9), preempt:false}], [...blocked, 'interrupt true']);
  assert.equal(last.text, 'event 8\n\n---\n\nspeech 9');
  server.close();
  await check([event(10)], ['interrupt false', 'prompt']);
} finally {
  await inbox.close();
  server.close();
}
