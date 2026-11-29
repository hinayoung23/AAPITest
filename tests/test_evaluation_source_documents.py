"""Publisher JSON text fields retain exact quote provenance, including escapes."""
import copy
import json

import pytest

from iatest.evaluation.contracts import digest
from iatest.evaluation.sources import ResearchClient
from iatest.evaluation.storage import EvaluationStore

URL='https://api.github.com/repos/example/benchmark/releases'
BODY='# Official release\n\nScores are not comparable with 1.x.\nRe-run the fixed tasks with the new version.\n'


class Releases(ResearchClient):
    def request(self,url,headers=None):
        return {'status_code':200,'ok':True,'truncated':False,'headers':{'content-type':'application/json'},
                'text':json.dumps([{'tag_name':'v2','body':BODY,'draft':False}])}


def test_json_release_text_is_exact_and_bound_to_original_capture(tmp_path):
    capture=Releases(EvaluationStore(tmp_path,'demo')).fetch(URL)
    # Keep canonical JSON for version tracking; quote its actual string value.
    assert BODY not in capture['text']
    document=capture['quotation_documents'][0]
    assert document['locator']=='/0/body' and document['text']==BODY
    assert document['capture_sha256']==capture['text_sha256']


@pytest.mark.parametrize('mutation',['body','capture','whitespace'])
def test_json_quotation_cannot_be_forged_or_fuzzily_matched(tmp_path,mutation):
    from iatest.evaluation.sources import excerpt_locator
    capture=Releases(EvaluationStore(tmp_path,'demo')).fetch(URL)
    evidence={'text':capture['text'],'sha256':capture['text_sha256'],'quotation_documents':copy.deepcopy(capture['quotation_documents'])}
    quote='Scores are not comparable with 1.x.\nRe-run the fixed tasks'
    assert excerpt_locator(evidence,quote)=='source_json:/0/body'
    if mutation=='body': evidence['quotation_documents'][0]['text']='forged '+quote
    elif mutation=='capture':evidence['quotation_documents'][0]['capture_sha256']='0'*64
    else:quote=quote.replace('\n',' ')
    assert excerpt_locator(evidence,quote) is None


def test_non_release_json_does_not_invent_document_fields(tmp_path):
    capture=Releases(EvaluationStore(tmp_path,'demo')).fetch('https://api.github.com/repos/example/benchmark/tags')
    assert not capture.get('quotation_documents')


def test_refresh_cites_publisher_json_body_without_changing_active_template(tmp_path):
    from iatest.ai.provider import ModelResponse, TokenUsage
    from iatest.evaluation.sources import refresh_template
    from iatest.evaluation.storage import read_json
    from test_agent_evaluation import assets

    store=assets(tmp_path,'http://127.0.0.1:9999')
    current=store.get('metric_template','agent-core-v1')
    active_digest=digest(current)
    url='https://api.github.com/repos/sierra-research/tau2-bench/releases'

    class Model:
        def __init__(self,config):pass

        def complete(self,**kwargs):
            context=json.loads(kwargs['messages'][-1]['content'])
            source=next(e for e in context['evidence'] if e.get('url')==url)
            assert source['text']==BODY and source['quotation_locator']=='source_json:/0/body'
            metrics=copy.deepcopy(current['metrics'])
            metrics[0]['source_claims'].append('tau-release/source-body')
            answer={'metrics':metrics,'summary':'Cite the exact publisher release body',
                    'source_additions':[{'id':'tau-release','url':url,'title':'Official release',
                        'excerpt':BODY,'claims':[{'id':'source-body','statement':'Scores are not comparable with 1.x.'}]}]}
            return ModelResponse(json.dumps(answer),usage=TokenUsage(total_tokens=100))

    result=refresh_template(tmp_path,'demo','assets/agent/metric-templates/agent-core-v1.json',
                            gateway_factory=Model,client_factory=Releases,activate=False)
    assert result['state']=='validated'
    candidate=read_json(store.run_directory(result['id'],operation=True)/'candidate.json')
    cited=next(s for s in candidate['source_registry']['sources'] if s['id']=='tau-release')
    assert cited['locator']=='source_json:/0/body' and cited['excerpt']==BODY
    capture=Releases(store).fetch(url)
    assert cited['version']=='capture-'+capture['text_sha256'][:16]
    assert digest(store.get('metric_template','agent-core-v1'))==active_digest
