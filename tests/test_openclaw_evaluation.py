import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from iatest.evaluation.openclaw_bridge import Bridge, KEY_ENV, isolated_config, provider_config, resolve_credential, usage_projection
from iatest.evaluation.soak_guard import Guard


def source():
    return {'channels': {'qqbot': {'enabled': True}}, 'plugins': {'entries': {'memory-private': {'enabled': True}}}, 'agents': {'defaults': {'workspace': '/private/workspace'}}, 'models': {'providers': {'test': {'api': 'openai-completions', 'baseUrl': 'https://model.invalid/v1', 'apiKey': {'source': 'env', 'provider': 'default', 'id': 'TEST_MODEL_KEY'}, 'models': [{'id': 'model', 'maxTokens': 9000}]}}}}


def test_provider_and_config_cannot_inherit_operator_integrations(tmp_path):
    original = source(); before = copy.deepcopy(original)
    provider, metadata, ref = provider_config(original, 'test/model')
    config = isolated_config(provider, metadata, 'test/model', tmp_path, {'gateway_url': 'http://localhost/trial','access_token':'trial-only'})
    assert original == before and ref['id'] == 'TEST_MODEL_KEY'
    assert config['channels'] == {} and config['plugins']['allow'] == ['bundle-mcp']
    assert config['plugins']['slots']['memory'] == 'none'
    assert config['agents']['defaults']['skills'] == []
    assert config['agents']['defaults']['contextInjection'] == 'never'
    assert config['tools']['allow'] == ['iatest__*']
    assert config['tools']['profile'] == 'coding'  # minimal filters MCP before the explicit allowlist
    assert config['tools']['exec']['mode'] == 'deny'
    assert {'group:runtime','group:fs','group:sessions','message'} <= set(config['tools']['deny'])
    assert config['mcp']['servers']['iatest']['env'][KEY_ENV] == ''
    assert '/private/workspace' not in json.dumps(config)
    assert metadata['models'][0]['maxTokens'] == 4096


@pytest.mark.parametrize('key', ['literal-secret', {'source': 'exec','id':'dangerous'}, None])
def test_unenrolled_credential_modes_fail_closed(key):
    value = source(); value['models']['providers']['test']['apiKey'] = key
    with pytest.raises(ValueError, match='credential reference'):
        provider_config(value, 'test/model')


def test_secret_resolution_requests_only_selected_path(tmp_path):
    def run(command, **kwargs):
        params = json.loads(command[-1])
        assert params['allowedPaths'] == params['forcedActivePaths'] == ['models.providers.test.apiKey']
        assert 'agent' not in command and 'secrets.reload' not in command
        return subprocess.CompletedProcess(command, 0, json.dumps({'ok':True,'assignments':[{'path':'models.providers.other.apiKey','value':'not-for-this-agent'},{'path':'models.providers.test.apiKey','value':'test-secret'}]}).encode(), b'')
    assert resolve_credential('/trusted/openclaw', tmp_path/'config', 'test', {'source':'store'},run=run) == 'test-secret'


def test_missing_or_ambiguous_secret_never_falls_back(tmp_path):
    for assignments in ([], [{'path':'models.providers.other.apiKey','value':'wrong'}], [{'path':'models.providers.test.apiKey','value':'one'}]*2):
        def run(command, **kwargs):
            return subprocess.CompletedProcess(command,0,json.dumps({'ok':True,'assignments':assignments}).encode(),b'')
        with pytest.raises(ValueError,match='credential is unavailable'):
            resolve_credential('/trusted/openclaw',tmp_path/'config','test',{'source':'store'},run=run)


def bridge(tmp_path):
    p=tmp_path/'source.json';p.write_text(json.dumps(source()))
    args=argparse.Namespace(executable=sys.executable,source_config=p,source_sha256=hashlib.sha256(p.read_bytes()).hexdigest(),model='test/model')
    obj=Bridge(args)
    obj.request={'trial_id':'trial-1','session_id':'session-1','request_id':'request-1','input':{'messages':[{'role':'user','content':'quote first'}]}}
    return obj


def test_public_continuation_and_cumulative_usage(tmp_path):
    obj=bridge(tmp_path);obj.config_path=tmp_path/'pinned.json';frames=[];obj.emit=frames.append
    answers=iter([({'status':'awaiting_input','kind':'approval','quote_id':'q-actual','text':'confirm?'},{'total_tokens':10}),({'status':'completed','text':'done','data':{'order_id':'o-actual'}},{'total_tokens':20})])
    prompts=[]
    def invoke(prompt):prompts.append(prompt);return next(answers)
    obj.invoke=invoke
    obj.turn();obj.turn({'request_id':'request-2','message':{'role':'user','content':'approved q-actual'}})
    assert frames[0]['snapshot']['input_request']['data']['quote_id']=='q-actual'
    assert frames[1]['snapshot']['request_id']=='request-2'
    assert frames[1]['snapshot']['usage']['total_tokens']==30
    assert 'confirm?' in prompts[1] and 'approved q-actual' in prompts[1]
    assert '/private/workspace' not in prompts[1]


def test_missing_usage_never_becomes_partial_total(tmp_path):
    obj=bridge(tmp_path);obj.config_path=tmp_path/'pinned.json';frames=[];obj.emit=frames.append
    obj.invoke=lambda prompt:({'status':'completed','text':'done'},None)
    obj.turn()
    obj.invoke=lambda prompt:({'status':'completed','text':'done'},{'total_tokens':20})
    obj.turn({'request_id':'request-2','message':{'role':'user','content':'next'}})
    assert all(f['snapshot']['usage'] is None for f in frames)
    assert usage_projection({}) is None and usage_projection({'total':True}) is None
    assert usage_projection({'total':0,'usageReport':{'state':'unavailable'}}) is None


def test_changed_source_config_rejected_before_credential_lookup(tmp_path):
    obj=bridge(tmp_path);obj.args.source_config.write_text('{}')
    with pytest.raises(ValueError,match='configuration changed'):
        obj.setup()


def test_cli_has_independent_state_and_forwards_only_public_final(tmp_path,monkeypatch):
    obj=bridge(tmp_path);obj.config_path=tmp_path/'pinned.json';obj.credential='in-memory-secret'
    executable=tmp_path/'cli.py'
    executable.write_text('''import os,json,sys
args=sys.argv[1:]
state=args[args.index('--state-dir')+1]
assert os.environ['OPENCLAW_STATE_DIR']==state
assert os.environ['OPENCLAW_CONFIG_PATH'].endswith('pinned.json')
assert 'OPENCLAW_CONTAINER' not in os.environ
print(json.dumps({'ok':True,'status':'ok','final':'{"status":"completed","text":"public"}','payloads':[{'isReasoning':True,'text':'DO_NOT_FORWARD'}],'usage':{'total':17}}))
''')
    # An interpreter wrapper avoids relying on executable script associations.
    original=subprocess.Popen
    def popen(command,**kwargs):return original([sys.executable,str(executable),*command[1:]],**kwargs)
    monkeypatch.setattr(subprocess,'Popen',popen)
    monkeypatch.chdir(tmp_path);monkeypatch.setenv('OPENCLAW_CONTAINER','daily-instance')
    answer,usage=obj.invoke('public prompt')
    assert answer=={'status':'completed','text':'public'} and usage['total_tokens']==17
    assert 'in-memory-secret' not in (tmp_path/'turn-1/prompt.txt').read_text()


def baseline():
    return {'health':{'ok':True,'wall_ms':1000,'channels':{'qqbot':{'connected':True}}},'resources':{'gateway_pid':123,'gateway_start_stamp':'original','gateway_rss_mib':300,'evaluation_rss_mib':40,'evaluation_cpu_percent':1,'host_load_1m':1,'logical_cpus':8,'host_memory':{'available':True,'pressure':'normal','free_percent':85,'swap_used_mib':0,'physical_memory_mib':24576}}}


@pytest.mark.parametrize('field,reason',[('configuration_changed','main_configuration_changed'),('implementation_changed','frozen_implementation_changed'),('target_failure','target_failure_or_rate_limit'),('usage_unknown','target_usage_unknown'),('token_budget_exhausted','target_token_budget_exhausted')])
def test_guard_immediate_stop_conditions(field,reason):
    value=baseline();value[field]=True
    assert Guard(baseline()).assess(value)==reason


def test_guard_rejects_restarted_daily_gateway():
    value=baseline();value['resources']['gateway_start_stamp']='another'
    assert Guard(baseline()).assess(value)=='main_gateway_identity_changed'


@pytest.mark.parametrize('field,value,reason',[('evaluation_rss_mib',2048,'evaluation_memory_limit'),('evaluation_cpu_percent',180,'evaluation_cpu_limit'),('host_load_1m',10,'host_load_limit')])
def test_guard_requires_sustained_pressure_and_resets_after_recovery(field,value,reason):
    guard=Guard(baseline());bad=baseline();bad['resources'][field]=value
    assert guard.assess(bad) is None and guard.assess(bad) is None
    assert guard.assess(baseline()) is None
    assert guard.assess(bad) is None and guard.assess(bad) is None
    assert guard.assess(bad)==reason


def test_guard_stops_on_daily_channel_failure_without_sending_messages():
    guard=Guard(baseline());bad=baseline();bad['health']['channels']['qqbot']['connected']=False
    for _ in range(2):assert guard.assess(bad) is None
    assert guard.assess(bad)=='main_channel_disconnected'
