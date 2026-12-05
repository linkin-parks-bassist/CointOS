"""Run the actual page's activity functions against one generated snapshot."""
import json
import re
import subprocess
from cointos import dashboard


def test_summary_and_working_table_agree_on_tool_activity_and_unknown_state():
    page=dashboard.page()
    functions=[]
    for name in ('isWorking','workingNow','renderSummary'):
        functions.append(re.search(r'  function '+name+r'\([^\n]+\n.*?^  }',page,re.M|re.S).group())
    script="""
const result={}; const $=()=>result;
const plural=(n,s)=>n+' '+s+(n===1?'':'s');
const liveOf=(d,id)=>d.telemetry?.instances?.[id]?.active || null;
const isSession=(c)=>c.actual_phase==='active';
const stateOf=()=>({label:'Running'});
"""+'\n'.join(functions)+"""
let d={identities:[{id:'coin',instance:'ci',actual_phase:'idle'}],children:{items:[
{id:'one',actual_phase:'running'},
{id:'two',actual_phase:'idle',activity:{busy:true,doing:'tool'}}]}};
renderSummary(d);
if(!result.textContent.includes('2 jobs running') || workingNow(d).length!==2) throw Error(result.textContent);
d.identities[0].actual_phase='unknown';renderSummary(d);
if(result.textContent.includes('idle') || !result.textContent.includes('state unknown')) throw Error(result.textContent);
d.identities[0].activity={busy:true};renderSummary(d);
if(!result.textContent.includes('coin running') || workingNow(d).length!==3) throw Error(result.textContent);
"""
    subprocess.run(['node','-e',script],check=True,capture_output=True,text=True)
