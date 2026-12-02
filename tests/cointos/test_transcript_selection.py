import pytest
from cointos import transcript_cli

MESSAGES=[{'role':'user','content':'FIRST-SECRET'}, {'role':'assistant','content':'middle'}, {'role':'user','content':'last'}]

@pytest.mark.parametrize('fmt',['log','text','markdown','json','raw'])
def test_no_format_bypasses_deliberate_selection(fmt):
 with pytest.raises(ValueError):transcript_cli.agent_selection(MESSAGES,{'format':fmt})
 value=transcript_cli.agent_selection(MESSAGES,{'format':fmt,'index':-1})
 assert 'FIRST-SECRET' not in str(value)
 assert value['span']=={'start':2,'end':3}
 with pytest.raises(ValueError):transcript_cli.agent_selection(MESSAGES,{'format':fmt,'span':{'start':0,'end':3}})


def test_span_is_deliberate_and_exclusive():
 value=transcript_cli.agent_selection(MESSAGES,{'span':{'start':1,'end':3},'format':'raw'})
 assert value['transcript']==MESSAGES[1:3]
 for body in ({'index':0,'span':{'start':0,'end':1}},{'index':True},{'span':{'start':0}},{'span':{'start':0,'end':0}}):
  with pytest.raises(ValueError):transcript_cli.agent_selection(MESSAGES,body)
