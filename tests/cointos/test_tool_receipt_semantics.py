from cointos import storage,tool_results


def test_mutation_receipts_never_echo_result_or_instruction(tmp_path):
 service={'root':storage.initialize(tmp_path)};actor={'execution':'child'}
 for name in ('complete_job','finish_obligation','configure_source','send_message'):
  value=tool_results.present(service,actor,name,{'id':'op','state':'complete','result':'SECRET'*10000,'text':'PRIVATE','instructions':'PRIVATE'})
  assert value=={'id':'op','state':'complete'}


def test_mutations_report_effects_and_identifiers_without_repeating_payloads(tmp_path):
 service={'root':storage.initialize(tmp_path)};actor={'execution':'child'}
 result=tool_results.present(service,actor,'report_result',{'duplicate':True,'record':{'summary':'DO NOT ECHO','location':'report','milestone':'ready','recorded_at':1}})
 assert result=={'duplicate':True,'location':'report','milestone':'ready','recorded_at':1}
 result=tool_results.present(service,actor,'telegram_sendMessage',{'ok':True,'result':{'message_id':7,'chat':{'id':8},'text':'DO NOT ECHO'}})
 assert result=={'ok':True,'method':'sendMessage','message_id':7,'chat_id':8}
