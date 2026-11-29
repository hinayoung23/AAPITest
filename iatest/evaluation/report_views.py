"""Human-readable reports and an explicit public projection of private grades."""
from collections import Counter
from html import escape
from iatest.evaluation.display import percent, render_table, render_value, stat_cards, state_label


def public_report(value):
    private = {'expected', 'actual', 'reference', 'gold_scores', 'calibration_output', 'private_oracle', 'oracle', 'oracle_ref', 'judge_view', 'candidate_response', 'documents', 'quote', 'view'}
    if isinstance(value, dict):
        return {key: public_report(child) for key, child in value.items() if key not in private}
    if isinstance(value, list): return [public_report(child) for child in value]
    return value


def table(headers, rows):
    return render_table(headers, rows)


def report_sections(report, *, evidence_url=None, trial_page=1, page_url=None):
    trials = report.get('trials', [])
    counts = Counter(row.get('quality_verdict', 'inconclusive') for row in trials)
    progress = report.get('progress', {})
    planned = progress.get('trials_planned') or sum(target.get('planned', 0) for target in report.get('targets', [])) or len(trials)
    completed = progress.get('trials_completed', len(trials))
    body = '<section class="eval-panel eval-report"><header class="eval-panel-head"><h2>评测总览</h2><p>先看最终质量与任务覆盖，再展开目标指标、案例和证据。</p></header>'
    body += stat_cards([
        ('门禁判定',state_label(report.get('gate_verdict','inconclusive')),'评分版本：'+state_label(report.get('revision_selector','original'))),
        ('已完成 / 计划',str(completed)+' / '+str(planned),'执行状态：'+state_label(report.get('lifecycle','completed'))),
        ('质量通过',counts['passed'],'通过按任务独立判定，不由完成状态推断。'),
        ('需要关注',counts['failed']+counts['inconclusive'],'未通过 '+str(counts['failed'])+' · 不可判定 '+str(counts['inconclusive'])),
    ])
    if progress:
        body += '<p class="eval-muted">运行仍在更新；已出结果与最终判定可能继续变化。</p><progress class="eval-progress" max="'+str(max(1,planned))+'" value="'+str(completed)+'" aria-label="任务完成进度"></progress>'
    targets = report.get('targets', [])
    if targets:
        body += '<div class="eval-report-targets">'
    for target in targets:
        body += '<article class="eval-target-summary"><h3>'+escape(str(target.get('target_id','目标')))+'</h3>'
        body += render_value({'计划任务':target.get('planned'),'成功率下界':percent(target.get('success_rate')),'成功率上界':percent(target.get('success_rate_upper')),'必需证据覆盖':percent(target.get('required_evidence_coverage')),'完成样本 P95（毫秒）':target.get('p95_completed_ms'),'门禁':state_label(target.get('gate_verdict','inconclusive'))})
        body += '<details class="eval-advanced"><summary>指标、门槛与覆盖详情</summary>'
        body += render_value({key:target.get(key) for key in ('profile_id','verdict_coverage','quality_pass_rate','all_repeats_pass_rate','completed_samples','p50_completed_ms')})
        body += metric_table(target.get('metric_results', []))+threshold_table(target.get('threshold_results', []))
        if target.get('gate_blockers'):
            body += '<h4>评测完整性阻断</h4>'+table(['原因','任务数'],sorted(target['gate_blockers'].items()))
        body += '</details></article>'
    if targets:
        body += '</div>'
    groups = Counter()
    for row in trials:
        reason = row.get('execution', {}).get('reason_code')
        if reason: groups['执行 / '+reason] += 1
        for check in row.get('checks', []):
            if check['status'] in {'failed','error','not_observed'}:
                groups[check.get('type','规则')+' / '+check['id']+' / '+state_label(check['status'])] += 1
    body += '<details class="eval-advanced"><summary>失败与缺测分组 · '+str(sum(groups.values()))+' 项</summary>'
    body += (table(['原因','数量'],sorted(groups.items())) if groups else '<p class="eval-muted">未记录失败或缺测。</p>')+'</details>'
    body += '<h3>案例与证据</h3><p class="eval-muted">展开单个任务查看检查结果、阶段耗时与证据。证据缺失仍保留缺测状态。</p>'
    if page_url:
        trial_page = max(1,min(max(1,(len(trials)+19)//20),trial_page))
        shown = trials[(trial_page-1)*20:trial_page*20]
    else:
        shown = trials
    for row in shown:
        body += '<details class="eval-report-trial"><summary>'+escape(row['trial_id']+' · '+state_label(row.get('quality_verdict','inconclusive')))+'</summary>'
        body += render_value({'case_id':row.get('case_id'),'target_id':row.get('target_id'),'quality_verdict':row.get('quality_verdict'),'gate_verdict':row.get('gate_verdict'),'required_evidence_coverage':percent(row.get('required_evidence_coverage')),'资源状态':row.get('resource_status')})
        execution = row.get('execution', {})
        if execution.get('phase_history'):
            body += table(['执行阶段','记录时间'],[[p['phase'],p['observed_at']] for p in execution['phase_history']])
        for name in ('error','cleanup_error','finalization_error'):
            if execution.get(name):
                body += '<h4>'+{'error':'执行错误','cleanup_error':'清理错误','finalization_error':'结果保存错误'}[name]+'</h4>'+render_value(execution[name])
        body += table(['检查','维度','状态','必需','硬约束'],[[c['id'],c.get('dimension'),c['status'],c['required'],c['hard']] for c in row.get('checks',[])])
        metrics = row.get('metrics', {})
        timings = {**metrics.get('phase_timings',{}),'agent_e2e_ms':metrics.get('agent_e2e_ms'),'ttft_ms':metrics.get('ttft_ms'),'queued_ms':metrics.get('queued_ms'),'judge_ms':metrics.get('judge_ms')}
        body += '<h4>阶段耗时（毫秒）</h4>'+table(['阶段','耗时'],timings.items())
        body += metric_table(row.get('metric_results',[]))+threshold_table(row.get('threshold_results',[]))
        body += table(['目标 Token','目标费用','裁判 Token'],[[metrics.get(k) for k in ('target_tokens','target_cost','judge_tokens')]])
        if evidence_url:
            labels={'trajectory.jsonl':'工具与会话事件','trace.json':'对话与工具轨迹','snapshot.json':'公开快照','business-state.json':'受限业务状态'}
            body += '<div class="eval-toolbar"><span class="eval-muted">证据</span><div>'
            for name in row.get('evidence_refs',[]):
                if name not in labels: continue
                restricted=name=='business-state.json'
                body += '<a href="'+escape(evidence_url(row['trial_id'],name,restricted,False))+'">'+labels[name]+'</a> · <a href="'+escape(evidence_url(row['trial_id'],name,restricted,True))+'">下载</a> '
            body += '</div></div>'
        body += '</details>'
    if not trials:
        body += '<p class="eval-muted">任务级结果生成后会显示在这里。</p>'
    if page_url and len(trials)>20:
        body += '<nav class="eval-pagination" aria-label="案例分页">'+''.join('<a href="'+escape(page_url(p))+'">'+str(p)+'</a>' for p in range(1,(len(trials)+19)//20+1))+'</nav>'
    body += '<details class="eval-advanced"><summary>运行与版本信息</summary>'+render_value({key:public_report(report[key]) for key in ('run_id','lifecycle','revision_selector','framework_version','created_at','limitations') if key in report})+'</details>'
    return body+'</section>'


def comparison_sections(report):
    body='<section><h3>逐案例版本比较</h3>'+table(['案例','成功率差（百分点）','耗时差（毫秒）','成本差','成本可比性'],[
        [row['case_id'],row.get('success_delta_percentage_points'),row.get('latency_delta_ms'),(row.get('cost_delta') or {}).get('delta'),(row.get('cost_delta') or {}).get('status')]
        for row in report.get('paired_cases',[])])
    for row in report.get('paired_cases',[]):
        body+='<details><summary>'+escape(row['case_id'])+' · 完整指标差异</summary>'+table(
            ['指标','基线值','候选值','差值','可比性','未知配对','原因'],[[m['metric_id'],m['baseline_mean'],m['candidate_mean'],m['delta'],m['status'],m['unknown_pairs'],','.join(m['reasons'])] for m in row.get('metric_deltas',[])])+'</details>'
    return body+'</section>'


def calibration_sections(report):
    body='<section><h3>裁判校准覆盖</h3>'+table(['校准','一致率','严重负例数','漏判数','漏判率','测量状态','可用于门禁'],[[report.get('id'),report.get('agreement'),report.get('severe_negative_cases'),report.get('severe_misses'),report.get('severe_miss_rate'),report.get('severe_miss_status','legacy_unknown'),report.get('eligible_for_gate')]])
    body+=table(['覆盖政策','未覆盖严重负例的维度'],[[report.get('coverage_policy'),report.get('unmeasured_severe_dimensions')]])
    for dimension,matrix in report.get('confusion',{}).items():
        body+='<h4>'+escape(dimension)+' · 真值行 / 预测列</h4>'+table(['真值 / 预测',*matrix['labels']],[[label,*counts] for label,counts in zip(matrix['labels'],matrix['counts'])])
    return body+'</section>'


def metric_table(metrics):
    return table(['指标/版本', '原始值', '单位/方向', '方法', '状态', '计划/已判定/未知', '依据与缺测原因'], [[m['metric_id']+'/'+m.get('version', ''), m['raw_value'], m['unit']+'/'+m.get('direction', ''), m.get('method'), m['status'], str(m['planned'])+'/'+str(m['assessed'])+'/'+str(m['unknown']), {'provenance': m.get('provenance', []), 'missing': m.get('details', {}).get('missing', m.get('details', {}).get('reason')), 'error': m.get('error')}] for m in metrics])


def threshold_table(results):
    if not results: return ''
    return '<h4>实际采用的模板门槛与来源</h4>'+table(['指标/版本','方向','门槛','状态','观察下界','观察上界','依据','模板摘要'], [[r['metric_id']+'/'+r['version'],r['direction'],r['value'],r['status'],r.get('lower'),r.get('upper'),r['basis']+' · '+r['source_claim'],r['template_sha256']] for r in results])


def evidence_sections(name, data):
    """Render only the already authorized evidence, escaping all remote text."""
    from iatest.evaluation.contracts import loads
    if name == 'trajectory.jsonl':
        events = [loads(line) for line in data.splitlines() if line.strip()]
        return '<h1>工具与会话事件</h1>' + table(['序号', '毫秒', '类型', '证据来源', '内容'], [[e.get('observed_seq'), e.get('elapsed_ms'), e.get('type'), e.get('authority'), e.get('payload')] for e in events])
    value = loads(data)
    if name == 'trace.json':
        body = '<h1>单任务对话与因果轨迹</h1>'
        body += table(['角色', '消息', '内容', '来源'], [[m.get('role'), m.get('id', m.get('request_id')), m.get('content'), m.get('authority')] for m in value['messages']])
        body += '<h2>工具因果事件</h2>' + table(['序号', '毫秒', '类型', '来源', '内容'], [[e['observed_seq'], e['elapsed_ms'], e['type'], e['authority'], e['payload']] for e in value['tool_events']])
        body += '<h2>采集完整性</h2>' + table(['维度', '状态'], value['completeness'].items())
        body += '<h2>最终输出</h2>' + render_value(value['final_output'])
        return body
    return '<h1>' + escape(name) + '</h1>' + render_value(value)


def workload_sections(report):
    cohort = report.get('cohort', {})
    body = '<section class="eval-panel"><header class="eval-panel-head"><h2>完整队列与负载</h2><p>先检查任务覆盖与资源状态，再展开统计窗口和门槛。</p></header>'
    body += stat_cards([('门禁判定',state_label(report.get('gate_verdict','inconclusive')),'质量门槛保持独立'),('计划 / 已判定',str(cohort.get('planned','—'))+' / '+str(cohort.get('assessed','—')),'按到达任务统计'),('未知任务',cohort.get('unknown','—'),'未知不会算作通过'),('待核对资源',report.get('pending_remote','—'),'核对后再追加报告修订')])
    body += render_value({'成功率下界':percent(report.get('cohort_success_rate')),'成功率上界':percent(report.get('cohort_success_rate_upper')),'本地丢弃':report.get('dropped_local')})
    body += '<details class="eval-advanced"><summary>会话指标</summary>'+table(['会话指标', '原始值', '状态', '计划', '未知'], [[m['metric_id'], m['raw_value'], m['status'], m['planned'], m['unknown']] for m in report.get('metric_results', [])])+'</details>'
    body += '<details class="eval-advanced"><summary>阶段与统计窗口 · '+str(len(report.get('windows',[])))+' 个</summary>'+table(['阶段', '窗口', '秒', '完成', '通过完成', '队列计划', '队列未知', '窗口吞吐', '证据覆盖', 'P95毫秒'], [[w['phase_id'], w['window'], w['duration_seconds'], w['completed'], w['passed_completed'], w.get('cohort', {}).get('planned'), w.get('cohort', {}).get('unknown'), w['successful_tasks_per_second'], w['required_evidence_coverage'], w['p95_completed_ms']] for w in report.get('windows', [])])+'</details>'
    body += threshold_table(report.get('threshold_results', []))
    policy = report.get('window_gate_results', {})
    if policy:
        labels = {'quality_below_threshold':'质量低于门槛','p95_above_threshold':'P95超过门槛','latency_not_observed':'时延证据不足','insufficient_samples':'样本量不足','required_evidence_missing':'必需证据不足'}
        body += '<details class="eval-advanced"><summary>逐窗口门禁（按到达任务，在收敛后判定）</summary>'
        body += table(['阶段','窗口','计划','已判定','未知','成功率下界','成功率上界','门禁','原因'], [[w['phase_id'],w['window'],w['cohort']['planned'],w['cohort']['assessed'],w['cohort']['unknown'],w['cohort']['lower'],w['cohort']['upper'],w['verdict'],'、'.join(labels.get(r,r) for r in w['reasons'])] for w in policy.get('windows', [])])+'</details>'
    return body + '</section>'
