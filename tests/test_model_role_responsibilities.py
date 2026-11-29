"""Model role copy, credential compatibility and shared quality review."""
import json
from urllib.parse import urlparse

import pytest

from iatest.ai.connections import enroll_connection
from iatest.ai.llm_config import MODEL_ROLES, resolve_llm_role
from iatest.application.quality_audit import QualityAuditService
from iatest.core.config import init_project, load_config, save_config
from iatest.core.env import read_dotenv
from iatest.web.i18n import set_current_locale
from iatest.web.server import route_get
from iatest.web.settings import llm_role_from_form, managed_key_name


@pytest.mark.parametrize('role', MODEL_ROLES)
def test_new_credentials_use_the_role_name_after_trust_validation(tmp_path, role):
    reference = MODEL_ROLES[role]['credential_env']
    data = {'base_url':['https://model.example/v1'], 'model':['fixture-model'],
            'credential_mode':['secret'], 'api_key_env':['fixture-secret']}
    with pytest.raises(PermissionError):
        llm_role_from_form(tmp_path, role, data, enforce_trust=True)
    assert not (tmp_path / '.env').exists()
    enroll_connection(tmp_path, 'https://model.example/v1', reference)
    result = llm_role_from_form(tmp_path, role, data, enforce_trust=True)
    assert result['api_key_env'] == reference == managed_key_name(role)
    assert read_dotenv(tmp_path) == {reference:'fixture-secret'}


@pytest.mark.parametrize('role', ['case_generator','analyzer'])
def test_updating_legacy_credentials_keeps_the_existing_enrollment(tmp_path, role):
    reference = MODEL_ROLES[role]['legacy_credential_env']
    (tmp_path / '.env').write_text(reference + '=old-fixture\n')
    enroll_connection(tmp_path, 'https://model.example/v1', reference)
    existing = {'base_url':'https://model.example/v1', 'model':'fixture-model', 'api_key_env':reference}
    data = {'base_url':[existing['base_url']], 'model':['fixture-model'],
            'credential_mode':['secret'], 'api_key_env':['new-fixture']}
    result = llm_role_from_form(tmp_path, role, data, existing, enforce_trust=True)
    assert result['api_key_env'] == reference
    assert read_dotenv(tmp_path) == {reference:'new-fixture'}
    assert MODEL_ROLES[role]['credential_env'] not in read_dotenv(tmp_path)


@pytest.mark.parametrize('role', ['case_generator','analyzer'])
def test_existing_custom_reference_is_kept_without_secret_writes(tmp_path, role):
    existing = {'base_url':'https://model.example/v1', 'model':'fixture-model', 'api_key_env':'CUSTOM_MODEL_KEY'}
    enroll_connection(tmp_path, existing['base_url'], existing['api_key_env'])
    result = llm_role_from_form(tmp_path, role, {
        'base_url':[existing['base_url']], 'model':[existing['model']],
        'credential_mode':['reference'], 'api_key_env':[''],
    }, existing, enforce_trust=True)
    assert result['api_key_env'] == 'CUSTOM_MODEL_KEY'
    assert not (tmp_path / '.env').exists()
    config = {'master':{**existing,'model':'primary'}, role:result}
    assert resolve_llm_role(config,role)['model'] == 'fixture-model'


def test_empty_new_credential_does_not_overwrite_the_existing_reference(tmp_path):
    reference='IATEST_CASE_GENERATOR_KEY'
    (tmp_path / '.env').write_text(reference+'=existing-fixture\n')
    with pytest.raises(ValueError,match='不能为空'):
        llm_role_from_form(tmp_path,'case_generator',{'credential_mode':['secret'],'api_key_env':['']},
                           {'api_key_env':reference})
    assert read_dotenv(tmp_path)=={reference:'existing-fixture'}


def test_role_names_and_hints_do_not_change_the_compatibility_keys(tmp_path):
    init_project(tmp_path,'demo')
    set_current_locale('zh')
    try:
        content = route_get(tmp_path,'demo',urlparse('/config'))
        assert '用例生成模型' not in content and '结果分析模型' not in content
        for role, spec in MODEL_ROLES.items():
            assert spec['label'] in content and spec['description'] in content
            assert spec['credential_env'] in content
            assert 'value="' + role + '"' in content
        assert '三个模型共同参与用例质量和经验候选评审' in content
    finally:
        set_current_locale('zh')


@pytest.mark.parametrize('artifact_type', ['test_cases','experiences'])
def test_three_models_each_review_cases_and_experience_candidates(tmp_path, monkeypatch, artifact_type):
    config = load_config(tmp_path)
    for role,spec in MODEL_ROLES.items():
        config['llm'][role].update(enabled=True,base_url='https://model.example/v1',model=role,api_key_env=spec['credential_env'])
    save_config(tmp_path,config)
    called=[]
    def review(*args, **kwargs):
        called.append(kwargs['llm']['model'])
        return {'verdict':'approved','confidence':'high','summary':'Evidence supports the candidate',
                'dimension_scores':dict.fromkeys(('reliability','completeness','reasonableness','non_redundancy'),95),
                'issues':[],'suggestions':[],'coverage_gaps':[]}
    monkeypatch.setattr('iatest.application.quality_audit.review_quality_with_agent_runtime',review)
    service=QualityAuditService(tmp_path,'demo',artifact_type)
    artifact=[] if artifact_type=='test_cases' else {'lessons':[],'known_issue_updates':[]}
    result=service.evaluate(artifact,evidence={'source':'fixture'},round_index=1)
    assert result.passed, result.scores
    assert sorted(called)==sorted(MODEL_ROLES)
    assert {score.model for score in result.scores}==set(MODEL_ROLES)
    detail=service.repository.session_detail(service.session_id)
    assert detail['unique_model_count']==3 and len(detail['scores'])==3
    assert 'fixture-secret' not in json.dumps(detail)
