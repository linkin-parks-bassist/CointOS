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
