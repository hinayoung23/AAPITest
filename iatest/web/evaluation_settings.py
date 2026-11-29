"""Versioned evaluation settings edited through bounded console forms."""
from __future__ import annotations

import csv
from html import escape
import io
import uuid

from iatest.evaluation.contracts import validate_asset


def input_field(name, label, value='', *, kind='number', minimum=None, maximum=None):
    bounds = (f' min="{minimum}"' if minimum is not None else '') + (f' max="{maximum}"' if maximum is not None else '')
    return '<label>'+escape(label)+'<input name="'+escape(name)+'" type="'+kind+'" value="'+escape(str(value))+'"'+bounds+' step="any"></label>'


def choice(name, label, values, selected):
    return '<label>'+escape(label)+'<select name="'+name+'">'+''.join('<option value="'+escape(value)+'"'+(' selected' if value==selected else '')+'>'+escape(title)+'</option>' for value, title in values)+'</select></label>'


def suite_budget_fields():
    body = '<details class="eval-advanced eval-wide"><summary>高级预算与辅助评分（可选）</summary><p>留空沿用基础套件。累计预算限制整套评测，每任务预算限制单次执行。</p><div class="eval-fields">'
    for name,label in [('run_timeout_seconds','套件总时限（秒）'),('run_max_requests','套件 HTTP 请求上限'),('run_max_evidence_bytes','套件证据字节上限'),('max_tool_calls','每任务工具调用上限'),('requested_max_tokens','每任务请求 Token 上限'),('judge_sample_rate','评分采样率'),('judge_concurrency','评分并发上限'),('judge_timeout_seconds','评分时限（秒）'),('judge_max_model_calls','评分模型调用上限'),('judge_max_tokens','评分 Token 上限')]:
        body += input_field(name,label)
    body += choice('judge_mode','模型评分',[('','沿用基础套件'),('off','关闭'),('advisory','辅助评分'),('calibrated_gate','沿用套件的校准门禁')],'')
    return body+'</div></details>'


def refresh_form(policy, reference, form):
    body = ''
    for job in policy['jobs']:
        trigger, budget = job['trigger'], job['budget']
        fallback = job.get('fallback_trigger', {})
        fields = '<input type="hidden" name="reference" value="'+escape(reference)+'"><input type="hidden" name="job_id" value="'+escape(job['id'])+'">'
        fields += input_field('resource_ref', '更新对象', job['resource_ref'], kind='text')
        fields += input_field('version', '新版本（留空自动生成）', kind='text')
        fields += choice('enabled', '任务状态', [('true','启用'),('false','停用')], str(job['enabled']).lower())
        fields += choice('trigger_type', '更新方式', [('interval','固定间隔'),('cron','日程表达式'),('date','指定日期'),('event','变更事件')], trigger['type'])
        fields += '<div data-eval-when="trigger_type:interval">'+input_field('interval_seconds', '检查间隔（秒）', trigger.get('seconds',3600), minimum=1, maximum=31536000)+'</div>'
        fields += '<div data-eval-when="trigger_type:cron">'+input_field('cron', '日程表达式', trigger.get('cron','0 * * * *'), kind='text')+'</div>'
        fields += '<div data-eval-when="trigger_type:date">'+input_field('run_at', '执行日期（含时区）', trigger.get('run_at',''), kind='text')+'</div>'
        fields += '<div data-eval-when="trigger_type:event">'+input_field('event_topics', '变更主题（逗号分隔）', ','.join(trigger.get('topics',['source_changed'])), kind='text')+'</div>'
        fields += input_field('timezone', '时区', trigger.get('timezone','Asia/Shanghai'), kind='text')
        fields += choice('activation_policy','候选采用方式',[('manual_select','人工审阅后采用'),('validated_auto','验证通过后采用'),('diagnostic_auto','仅诊断版本自动采用')],job.get('activation_policy','manual_select'))
        fields += '<details class="eval-advanced eval-wide"><summary>兜底检查、发布保护与预算</summary><div class="eval-fields">'
        fields += input_field('start_at','开始时间（可选，含时区）',trigger.get('start_at',''),kind='text')
        fields += '<div data-eval-when="trigger_type:event">'+choice('fallback_type','事件兜底检查',[('','关闭'),('interval','固定间隔'),('cron','日程表达式')],fallback.get('type',''))
        fields += '<div data-eval-when="fallback_type:interval">'+input_field('fallback_seconds','兜底间隔（秒）',fallback.get('seconds',86400),minimum=1,maximum=31536000)+'</div>'
        fields += '<div data-eval-when="fallback_type:cron">'+input_field('fallback_cron','兜底日程',fallback.get('cron','0 0 * * *'),kind='text')+'</div></div>'
        fields += choice('breaking_change_policy','破坏性变化处理',[('preserve_current_release','保留当前发布版本'),('validated_auto','固定回归通过后采用')],job.get('breaking_change_policy','preserve_current_release'))
        fields += input_field('regression_suite_ref','固定回归套件（可选）',job.get('regression_suite_ref',''),kind='text')
        for key,label,default in [('timeout_seconds','本次更新时限（秒）',300),('max_model_calls','模型调用上限',0),('max_tokens','模型 Token 上限',40000),('max_fetch_requests','抓取请求上限',20),('max_fetched_pages','抓取页面上限',20),('max_search_requests','搜索请求上限',10)]:
            fields += input_field(key,label,budget.get(key,default))
        fields += '</div></details>'
        body += form('configure-refresh',fields,'保存更新策略新版本')
    return body


def workload_form(spec, reference, form):
    from iatest.web.evaluation_ui import field
    fields = '<input type="hidden" name="reference" value="'+escape(reference)+'">'
    fields += input_field('version','新版本（留空自动生成）',kind='text')
    fields += choice('mode','负载方式',[('closed_loop','并发用户'),('open_loop','独立任务到达')],spec['mode'])
    fields += input_field('target_ref','目标配置',spec['target_refs'][0],kind='text')
    fields += input_field('dataset_ref','数据集',spec['dataset_ref'],kind='text')
    fields += input_field('max_inflight_remote','完整远端任务并发上限',spec['max_inflight_remote'],minimum=1,maximum=32)
    fields += input_field('think_seconds','用户思考间隔（秒）',spec.get('think_seconds',0))
    fields += '<fieldset class="eval-fieldset eval-wide" data-eval-phases><legend>负载阶段</legend><p>分别设置预热与正式测量；负载数在并发模式下表示用户数，在到达模式下表示每秒任务数。</p><div data-eval-phase-rows>'
    for index,phase in enumerate(spec['phases']):
        fields += '<div class="eval-phase-row" data-eval-phase><input type="hidden" name="phase_index" value="'+str(index)+'">'
        fields += field('phase_'+str(index)+'_id','阶段名称',phase['id'],required=True)
        fields += field('phase_'+str(index)+'_seconds','时长（秒）',phase['duration_seconds'],kind='number',minimum=.001,required=True)
        fields += field('phase_'+str(index)+'_load','用户数 / 每秒任务数',phase.get('users',phase.get('tasks_per_second')),kind='number',minimum=.001,required=True)
        fields += field('phase_'+str(index)+'_measurement','正式测量',str(phase['measurement']).lower(),options=[('false','预热，不计入'),('true','计入正式测量')])
        fields += '<button type="button" class="eval-icon-button" data-eval-remove-phase aria-label="移除阶段">移除</button></div>'
    fields += '</div><button type="button" data-eval-add-phase>添加阶段</button></fieldset>'
    fields += '<details class="eval-advanced eval-wide"><summary>任务、会话与分块预算</summary><div class="eval-fields">'
    for prefix,budget,labels in [
        ('trial_',spec['trial_budget'],{'timeout_ms':'每任务时限（毫秒）','max_tool_calls':'每任务工具调用上限','requested_max_tokens':'每任务请求 Token 上限'}),
        ('session_',spec['session_budget'],{'timeout_seconds':'会话总时限（秒）','max_trials':'会话任务上限','max_tool_attempts':'会话工具尝试上限','max_http_requests':'会话 HTTP 请求上限','max_evidence_bytes':'会话证据字节上限'}),
        ('chunk_',spec['chunk']['plan_budget'],{'timeout_seconds':'分块时限（秒）','max_requests':'分块 HTTP 请求上限','max_evidence_bytes':'分块证据字节上限'}),
    ]:
        for key,label in labels.items(): fields += input_field(prefix+key,label,budget.get(key,''))
    fields += input_field('admission_seconds','分块接纳时长（秒）',spec['chunk']['admission_seconds'])
    fields += input_field('chunk_max_trials','每块任务上限',spec['chunk']['max_trials'])
    for key,label in [('window_seconds','统计窗口（秒）'),('max_trial_bytes','每任务证据字节上限'),('max_controller_gap_seconds','允许控制器采样间隔（秒）')]:
        fields += input_field(key,label,spec['capture'].get(key,2))
    fields += '</div></details>'
    judging=spec.get('judging',{'mode':'off','sample_rate':0})
    fields += '<details class="eval-advanced eval-wide"><summary>模型辅助评分</summary><div class="eval-fields">'
    fields += choice('judge_mode','评分方式',[('off','关闭'),('advisory','辅助评分')],judging['mode'])
    fields += input_field('judge_sample_rate','评分采样率',judging.get('sample_rate',0),minimum=0,maximum=1)
    fields += input_field('judge_concurrency','评分并发上限',judging.get('concurrency',2),minimum=1,maximum=8)
    for key,label,default in [('timeout_seconds','评分时限（秒）',300),('max_model_calls','评分调用总上限',8),('max_tokens','评分 Token 总上限',80000)]:
        fields += input_field('judge_'+key,label,judging.get('budget',{}).get(key,default))
    fields += input_field('judge_max_pending_trials','评分积压上限',judging.get('max_pending_trials',128),minimum=1,maximum=10000)
    return form('configure-workload',fields+'</div></details>','保存负载新版本')


def _update_numbers(read, target, fields, *, prefix=''):
    for key, convert in fields.items():
        value = read(prefix+key)
        if value != '': target[key] = convert(value)


def configure_refresh(store, read):
    reference = read('reference')
    kind, policy = store.resolve(reference)
    if kind != 'refresh_policy': raise ValueError('Select a refresh policy')
    job = next((job for job in policy['jobs'] if job['id']==read('job_id')), None)
    if job is None: raise ValueError('Unknown refresh job')
    trigger = {'type':read('trigger_type')}
    if trigger['type']=='interval': trigger.update(seconds=int(read('interval_seconds')),timezone=read('timezone'))
    elif trigger['type']=='cron': trigger.update(cron=read('cron'),timezone=read('timezone'))
    elif trigger['type']=='date': trigger.update(run_at=read('run_at'),timezone=read('timezone'))
    elif trigger['type']=='event': trigger['topics']=[v.strip() for v in read('event_topics').split(',') if v.strip()]
    else: raise ValueError('Unsupported trigger type')
    if read('start_at'): trigger['start_at']=read('start_at')
    job['trigger']=trigger
    if read('enabled') not in {'true','false'}: raise ValueError('Choose whether the job is enabled')
    job['enabled']=read('enabled')=='true'
    for key in ('resource_ref','activation_policy','breaking_change_policy'):
        if read(key): job[key]=read(key)
    if read('regression_suite_ref'): job['regression_suite_ref']=read('regression_suite_ref')
    else: job.pop('regression_suite_ref',None)
    fallback = read('fallback_type')
    job.pop('fallback_trigger',None)
    if fallback:
        if trigger['type']!='event': raise ValueError('Fallback applies only to event-triggered jobs')
        job['fallback_trigger']={'type':fallback,'timezone':read('timezone'),
            **({'seconds':int(read('fallback_seconds'))} if fallback=='interval' else {'cron':read('fallback_cron')})}
    _update_numbers(read,job['budget'],{k:int for k in ('max_model_calls','max_tokens','max_fetch_requests','max_fetched_pages','max_search_requests')})
    _update_numbers(read,job['budget'],{'timeout_seconds':float})
    policy['version']=read('version') or 'web-'+uuid.uuid4().hex[:20]
    validate_asset('refresh_policy',policy)
    store.freeze(reference,root_asset=('refresh_policy',policy))
    store.import_asset('refresh_policy',policy)
    return policy


def configure_workload(store, read):
    from iatest.evaluation.workload import validate_workload, trial_manifest_for_workload
    from iatest.evaluation.service import preflight
    reference=read('reference');kind,spec=store.resolve(reference)
    if kind!='workload': raise ValueError('Select a workload')
    spec.update(id='web-load-'+uuid.uuid4().hex[:20],version=read('version') or '1')
    for key in ('mode','dataset_ref'):
        if read(key): spec[key]=read(key)
    if read('target_ref'): spec['target_refs']=[read('target_ref')]
    if read('phases'):
        spec['phases']=[]
        for row in csv.reader(io.StringIO(read('phases'))):
            if not row: continue
            if len(row)!=4 or row[3].strip() not in {'true','false'}: raise ValueError('Each phase needs name, seconds, users/rate, true/false')
            key='users' if spec['mode']=='closed_loop' else 'tasks_per_second'
            spec['phases'].append({'id':row[0].strip(),'duration_seconds':float(row[1]),key:(int(row[2]) if key=='users' else float(row[2])),'measurement':row[3].strip()=='true'})
    _update_numbers(read,spec,{'max_inflight_remote':int,'think_seconds':float})
    _update_numbers(read,spec['trial_budget'],{'timeout_ms':float,'max_tool_calls':int,'requested_max_tokens':int},prefix='trial_')
    _update_numbers(read,spec['session_budget'],{'timeout_seconds':float,'max_trials':int,'max_tool_attempts':int,'max_http_requests':int,'max_evidence_bytes':int},prefix='session_')
    _update_numbers(read,spec['chunk']['plan_budget'],{'timeout_seconds':float,'max_requests':int,'max_evidence_bytes':int},prefix='chunk_')
    if read('admission_seconds'): spec['chunk']['admission_seconds']=float(read('admission_seconds'))
    if read('chunk_max_trials'): spec['chunk']['max_trials']=int(read('chunk_max_trials'))
    _update_numbers(read,spec['capture'],{'max_trial_bytes':int,'window_seconds':float,'max_controller_gap_seconds':float})
    if read('judge_mode'): spec.setdefault('judging',{})['mode']=read('judge_mode')
    _update_numbers(read,spec.setdefault('judging',{}),{'sample_rate':float,'concurrency':int,'max_pending_trials':int},prefix='judge_')
    if any(read('judge_'+key) for key in ('timeout_seconds','max_model_calls','max_tokens')):
        _update_numbers(read,spec['judging'].setdefault('budget',{}),{'timeout_seconds':float,'max_model_calls':int,'max_tokens':int},prefix='judge_')
    spec['judging'].setdefault('sample_rate',0)
    validate_workload(spec)
    reference='assets/agent/workloads/'+spec['id']+'.json'
    manifest=store.freeze(reference,root_asset=('workload',spec))
    preflight(trial_manifest_for_workload(manifest))
    store.import_asset('workload',spec)
    return spec


def configure_suite_budget(suite, read):
    if any(read('run_'+key) for key in ('timeout_seconds','max_requests','max_evidence_bytes')):
        _update_numbers(read,suite.setdefault('run_budget',{}),{'timeout_seconds':float,'max_requests':int,'max_evidence_bytes':int},prefix='run_')
    _update_numbers(read,suite['trial_budget'],{'max_tool_calls':int,'requested_max_tokens':int})
    if read('judge_mode'): suite.setdefault('judge',{})['mode']=read('judge_mode')
    if any(read('judge_'+key) for key in ('sample_rate','concurrency','timeout_seconds','max_model_calls','max_tokens')):
        judge=suite.setdefault('judge',{'mode':'advisory'})
        _update_numbers(read,judge,{'sample_rate':float,'concurrency':int},prefix='judge_')
        budget=judge.setdefault('budget',{'timeout_seconds':300,'max_model_calls':8,'max_tokens':80000})
        _update_numbers(read,budget,{'timeout_seconds':float,'max_model_calls':int,'max_tokens':int},prefix='judge_')
    return suite
