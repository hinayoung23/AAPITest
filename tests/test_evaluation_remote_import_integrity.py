"""Transferred reports must account for each frozen slot before any import."""
import copy

import pytest

from examples.evaluation.reference_agent import ProtocolReferenceAgent
from iatest.application.engine_analysis import digest as transport_digest
from iatest.engines.contracts import EngineResult
from iatest.evaluation.remote import import_remote_report, project_budget
from iatest.evaluation.service import run_suite, runtime_metadata
from iatest.evaluation.storage import read_json
from test_agent_evaluation import assets


@pytest.fixture
def transferred(tmp_path):
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path,agent.url)
        result = run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
    assert result.verdict == 'passed'
    original = read_json(store.run_directory(result.run_id)/'report.json')
    manifest = store.freeze('assets/agent/suites/order-compare.json');manifest.update(runtime_metadata())
    body = {'schema_version':1,'manifest':manifest}; sha = transport_digest(body)
    bundle = {**body,'id':'eval-bundle-'+sha[:24],'sha256':sha}
    store.engine.save_artifact('agent_bundle',bundle,artifact_id=bundle['id'])
    job = {'node_id':'paired-node','plan':{'spec':{'bundle_id':bundle['id']},'budget':{}}}
    report = copy.deepcopy(original);report['run_id'] = 'remote-import'
    for index,row in enumerate(report['trials']):row.update(run_id='remote-import',trial_id='remote-trial-'+str(index))
    wrapped = EngineResult('remote','agent',run_id='remote-import',lifecycle='completed',verdict='passed',
                           outputs={'evaluation_report':{'manifest_sha256':project_budget(manifest,{})['sha256'],'report':report}})
    return store,job,wrapped,original


@pytest.mark.parametrize('fault',['duplicate_slot','duplicate_trial','repeat_out_of_range','profile','target_id','gate','existing_trial'])
def test_corrupt_remote_report_is_rejected_before_writing_any_rows(tmp_path,transferred,fault):
    store,job,result,original = transferred
    report = result.outputs['evaluation_report']['report'];rows = report['trials']
    if fault == 'duplicate_slot':
        identity = rows[1]['trial_id']; rows[1] = copy.deepcopy(rows[0]);rows[1]['trial_id'] = identity
    if fault == 'duplicate_trial':rows[1]['trial_id'] = rows[0]['trial_id']
    if fault == 'repeat_out_of_range':rows[0]['repeat_index'] = 2
    if fault == 'profile':rows[0]['profile_id'] = 'different-profile'
    if fault == 'target_id':rows[0]['target_id'] = 'different-target'
    if fault == 'gate':report['gate_verdict'] = 'failed'
    if fault == 'existing_trial':rows[0]['trial_id'] = original['trials'][0]['trial_id']
    before = store.ledger.list('slots')
    with pytest.raises(ValueError):import_remote_report(tmp_path,'demo',job,result)
    assert store.ledger.list('slots') == before
    assert not (store.base/'reports/agent/remote-import/manifest.json').exists()


def test_complete_remote_slots_can_be_imported_without_overwriting_originals(tmp_path,transferred):
    store,job,result,original = transferred
    import_remote_report(tmp_path,'demo',job,result)
    report = read_json(store.run_directory('remote-import')/'report.json')
    assert report['gate_verdict'] == 'passed' and len(report['trials']) == 2
    for row in original['trials']: assert store.ledger.get('slots',row['trial_id']) == row
    sealed = (store.run_directory('remote-import')/'manifest.json').read_bytes()
    import_remote_report(tmp_path,'demo',job,result)
    assert (store.run_directory('remote-import')/'manifest.json').read_bytes() == sealed


@pytest.fixture
def transferred_workload(tmp_path):
    from test_evaluation_gap_fixes import synthetic_load
    from iatest.evaluation.workload import workload_report
    from iatest.evaluation.remote import workload_plan_budget
    store,directory = synthetic_load(tmp_path,created=1,passed=1,planned=1)
    original = workload_report(store,'workload-test')
    manifest = store.freeze('assets/agent/workloads/order-arrival-v1.json');manifest.update(runtime_metadata())
    body = {'schema_version':1,'manifest':manifest};sha = transport_digest(body)
    bundle = {**body,'id':'eval-bundle-'+sha[:24],'sha256':sha}
    store.engine.save_artifact('agent_bundle',bundle,artifact_id=bundle['id'])
    job = {'node_id':'paired-node','plan':{'spec':{'bundle_id':bundle['id']},'budget':{}}}
    report = copy.deepcopy(original);report['id'] = 'remote-workload'
    samples = [read_json(p) for p in (directory/'samples').glob('*.json')]
    samples[0]['trial_id'] = 'remote-sample'
    result = EngineResult('remote-workload','agent',run_id=report['id'],lifecycle=report['lifecycle'],verdict=report['gate_verdict'],
        metrics={'workload':copy.deepcopy(report)},outputs={'workload_report':{
            'manifest_sha256':workload_plan_budget(manifest,{})['sha256'],'report':report,'samples':samples}})
    return store,job,result


@pytest.mark.parametrize('fault',['gate','lifecycle','duplicate','case','phase','measurement','quality','projection'])
def test_remote_workload_import_rejects_malformed_samples_before_writing(tmp_path,transferred_workload,fault):
    from iatest.evaluation.remote import import_remote_workload
    store,job,result = transferred_workload
    output = result.outputs['workload_report'];sample = output['samples'][0]
    if fault == 'gate': output['report']['gate_verdict'] = 'failed'
    if fault == 'lifecycle':output['report']['lifecycle'] = 'running'
    if fault == 'duplicate':output['samples'].append(copy.deepcopy(sample))
    if fault == 'case':sample['case_id'] = 'not-a-frozen-case'
    if fault == 'phase':sample['phase_id'] = 'not-a-frozen-phase'
    if fault == 'measurement':sample['measurement'] = False
    if fault == 'quality':sample['quality_verdict'] = 'untrusted-status'
    if fault == 'projection':result.metrics['workload']['pending_remote'] = 1
    with pytest.raises(ValueError):import_remote_workload(tmp_path,'demo',job,result)
    assert not (store.base/'reports/agent-operations/remote-workload/manifest.json').exists()
    assert store.ledger.get('workloads','remote-workload') is None


def test_remote_workload_is_idempotent_and_never_overwrites_an_original_report(tmp_path,transferred_workload):
    from iatest.evaluation.remote import import_remote_workload
    store,job,result = transferred_workload
    import_remote_workload(tmp_path,'demo',job,result)
    directory = store.run_directory(result.run_id,operation=True)
    before = {p.name:p.read_bytes() for p in directory.glob('*.json')}
    import_remote_workload(tmp_path,'demo',job,result)
    changed = copy.deepcopy(result)
    changed.verdict = type(changed.verdict)('inconclusive')
    changed.outputs['workload_report']['report'].update(pending_remote=1,gate_verdict='inconclusive')
    changed.metrics['workload'] = copy.deepcopy(changed.outputs['workload_report']['report'])
    with pytest.raises(ValueError):import_remote_workload(tmp_path,'demo',job,changed)
    assert {p.name:p.read_bytes() for p in directory.glob('*.json')} == before
