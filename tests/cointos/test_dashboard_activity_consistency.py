"""Exercise the actual page's status resolver, header and Working now rows."""
import json
import subprocess

from cointos import dashboard
from cointos_scheduler import activity


def test_dashboard_activity_consistency():
    page = dashboard.page()
    tracker = activity.Tracker(None)
    samples = []
    for kind in ('execution.started', 'step.started', 'reasoning.started', 'reasoning.ended',
                 'text.started', 'text.ended', 'tool.input.started', 'tool.called',
                 'tool.success', 'retry.scheduled'):
        tracker.apply('a', 'ses', {'type': 'session.' + kind, 'data': {
            'sessionID': 'ses', 'id': 'call', 'name': 'execute'}})
        samples.append(dashboard._activity_view(tracker.get('a', 'ses')))

    def section(start, end):
        return page[page.index(start):page.index(end, page.index(start))]

    script = '\n'.join([
        "const assert = require('node:assert/strict'), result = {}, $ = () => result;",
        "const samples = " + json.dumps(samples) + ";",
        section('function isNum(', '\n'),
        section('function plural(', '\n'),
        section('function liveOf(', 'function stateEl('),
        section('function isSession(', 'function nameIndex('),
        section('const TOOL_WORDS', 'function triggerText('),
        section('function renderSummary(', '/* ---------- local inference'),
        """
const agent = {id:'coin', instance:'a', actual_phase:'running'};
const data = {identities:[agent], children:{items:[]}, telemetry:{instances:{}}};
function check(label, phase, activity, live, visible=true) {
  Object.assign(agent, {actual_phase:phase, activity});
  data.telemetry.instances.a = live && {active:true, ...live};
  assert.equal(stateOf(data, agent, 'a').label, label);
  renderSummary(data);
  const work = workingNow(data);
  assert.equal(work.length, visible ? 1 : 0);
  if (visible) {
    assert.equal(work[0].state.label, label);
    assert.equal(result.textContent, 'Coin ' + label.toLowerCase());
  }
}
['Working','Waiting for the model','Thinking','Working','Writing','Working',
 'Preparing tool call','Running tool code','Working','Retry scheduled']
 .forEach((label,i) => check(label,'running',samples[i]));
const tool = samples[7];
check('Running tool code','idle',tool,{executing:0});
check('Running a command','running',{...tool,tool:'bash'},{decoding:1});
check('Waiting for events','waiting',tool);
check('Waiting for events','running',{...tool,tool:'cointos_wait_for_events'});
check('Input queued','queued');
check('Inference queued','running',samples[1],{executing:0, generated_tokens:20});
check('Inference in progress','running',null,{running:1,queued:1});
check('Inference in progress','running',null,{executing:1,decoding:0,generated_tokens:10});
check('Prefilling','running',samples[1],{reading:1});
check('Decoding','running',samples[1],{decoding:1});
for (const phase of ['paused','stopped','deleted','complete','failed','cancelled','exhausted','interrupted'])
  check(phase[0].toUpperCase()+phase.slice(1),phase,tool,{decoding:1},false);
check('Idle','idle',null,null,false);
check('Unknown','unknown',null,null,false);
data.children.items = [{id:'one',actual_phase:'running'}, {id:'two',actual_phase:'idle',activity:tool},
 {id:'three',actual_phase:'queued'}, {id:'four',actual_phase:'waiting'},
 {id:'five',actual_phase:'active',activity:tool}, {id:'six',actual_phase:'unknown'}];
renderSummary(data);
assert.equal(result.textContent, '1 agent state unknown · 2 temporary agents running · 1 temporary agent queued · 1 temporary agent waiting · 1 session running · 1 temporary agent state unknown');
assert.equal(workingNow(data).length,5);
"""])
    subprocess.run(['node', '-e', script], check=True)


def test_working_now_chat_links():
    page = dashboard.page()
    script = page[page.index('function chatLink('):page.index('/* ---------- lower row')]
    subprocess.run(['node', '-e', script + """
const assert = require('node:assert/strict');
const setInterval = () => 1;
let canControl = true, table;
const el = (tag, cls) => ({tag, cls, children:[], append(n){this.children.push(n)},
  setAttribute(k,v){this[k]=v}});
const t = el, $ = x => x, cell = (...args) => args, row = (_,cells) => cells;
const grid = (cols,rows) => ({cols,rows}), swap = (_,nodes) => table = nodes[0];
const stateEl = () => '', modelCell = () => '', btn = label => label;
const nameIndex = () => ({id:'Coin'}), parentLabel = () => 'Coin';
const triggerText = () => 'message from Coin', jobTitle = () => 'Task';
const workingNow = () => ['agent','job','session'].map((kind,i) => ({
  kind, ref:[{id:'id'}, {id:'replacement',origin:'first+job'}, {id:'a&b'}][i],
  state:{}, a:i ? {turn_since:1,since:2} : null
}));
renderNow({});
assert.equal(table.cols.at(-1).w,'136px');
for (const [i,cells] of table.rows.entries()) {
  const actions = cells.at(-1).children, link = actions.at(-1);
  if (i < 2) assert.equal(actions.splice(1,1)[0].href, '/dashboard/transcript?to=' + ['id','first%2Bjob'][i]);
  assert.deepEqual(actions.slice(0,-1), [['Console'],['View'],[]][i]);
  assert.equal(link.tag,'a');
  assert.equal(link.href, '/dashboard/chat?to=' + ['id','first%2Bjob','a%26b'][i]);
  assert.match(link['aria-label'], /^Message /);
  assert.equal(cells[1][1], i ? 'message from Coin' : '');
  assert.equal(cells[2][1], '');
}
canControl = false;
renderNow({});
assert.ok(table.rows.every(cells => cells.length === 4));
"""], check=True)
