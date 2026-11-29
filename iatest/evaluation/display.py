"""Escaped, readable presentation of evaluation records without source dumps."""
from __future__ import annotations

from html import escape

LABELS = {
    'id': '标识', 'name': '名称', 'title': '名称', 'version': '版本', 'kind': '类型',
    'status': '状态', 'state': '状态', 'lifecycle': '执行状态', 'verdict': '判定',
    'gate_verdict': '门禁判定', 'quality_verdict': '质量判定', 'run_id': '运行编号',
    'trial_id': '任务编号', 'case_id': '案例', 'target_id': '目标', 'profile_id': '评价方案',
    'created_at': '创建时间', 'updated_at': '更新时间', 'completed_at': '完成时间',
    'started_at': '开始时间', 'observed_at': '记录时间', 'last_checked_at': '最近检查',
    'last_heartbeat_at': '最近心跳', 'error': '错误原因', 'reason': '原因', 'message': '说明',
    'health': '来源状态', 'check_overdue': '检查已逾期', 'monitoring_gap': '存在监测缺口',
    'url': '来源地址', 'source_id': '来源', 'resource_ref': '更新对象', 'operation_id': '操作编号',
    'planned': '计划任务', 'assessed': '已判定', 'unknown': '未知', 'trials_planned': '计划任务',
    'trials_completed': '已完成任务', 'trials_created': '已接纳任务', 'N_planned': '计划到达',
    'N_offered': '实际到达', 'N_completed': '完成任务', 'success_rate': '成功率下界',
    'success_rate_upper': '成功率上界', 'required_evidence_coverage': '必需证据覆盖率',
    'phase': '执行阶段', 'phase_id': '负载阶段', 'phase_history': '阶段记录',
    'timeout_seconds': '时限（秒）', 'timeout_ms': '时限（毫秒）', 'duration_seconds': '持续时间（秒）',
    'max_requests': '请求上限', 'max_tokens': 'Token 上限', 'max_model_calls': '模型调用上限',
    'max_evidence_bytes': '证据字节上限', 'trial_budget': '单任务预算', 'run_budget': '整体预算',
    'session_budget': '会话预算', 'budget': '预算', 'model_snapshot': '模型信息',
    'target_refs': '待评测目标', 'dataset_ref': '数据集', 'profile_ref': '评价方案',
    'fixture_ref': '可信环境', 'suite_ref': '评测套件', 'metric_template_ref': '指标模板',
    'input': '任务输入', 'messages': '对话', 'content': '内容', 'role': '角色', 'context': '上下文',
    'cases': '评测案例', 'family_id': '案例组', 'partition': '数据分区', 'weight': '权重',
    'tags': '标签', 'requires': '能力要求', 'dimensions': '评价维度', 'graders': '判定规则',
    'dimension': '评价维度', 'required': '必需项', 'hard': '硬约束', 'description': '说明',
    'endpoint': '连接信息', 'base_url': '服务地址', 'adapter': '接入方式', 'transport': '传输方式',
    'agent_id': 'Agent 身份', 'agent_version': 'Agent 版本', 'remote_identity': '目标身份',
    'connection_ref': '已登记连接', 'runner_ref': '已登记运行器', 'capabilities': '声明能力',
    'metrics': '评价指标', 'selected_metrics': '选用指标', 'metric_id': '指标', 'unit': '单位',
    'direction': '优化方向', 'method': '计算方法', 'source_claim': '依据说明', 'basis': '依据',
    'provenance': '来源依据', 'missing': '缺测原因', 'source_refs': '来源引用',
    'thresholds': '判定门槛', 'gates': '质量门槛', 'threshold_results': '门槛判定',
    'trigger': '更新周期', 'type': '类型', 'seconds': '间隔（秒）', 'timezone': '时区',
    'cron': '日程表达式', 'run_at': '执行时间', 'enabled': '启用', 'jobs': '更新任务',
    'activation_policy': '采用策略', 'fallback_trigger': '兜底检查', 'topics': '变更主题',
    'mode': '运行方式', 'concurrency': '完整任务并发', 'trials': '每案例重复数',
    'users': '并发用户', 'tasks_per_second': '每秒任务数', 'measurement': '计入正式测量',
    'phases': '负载阶段', 'judging': '辅助评分', 'judge': '模型评分', 'sample_rate': '评分采样率',
    'plan_id': '执行计划', 'spec': '计划配置', 'comparison_key': '环境比较标识',
    'source': '来源', 'sources': '来源', 'backend': '评分方式', 'model_role': '模型角色',
    'tokens': 'Token 用量', 'model_calls': '模型调用', 'http_requests': 'HTTP 请求',
    'agreement': '评分一致率', 'eligible_for_gate': '可用于门禁', 'severe_misses': '严重漏判数',
    'coverage_policy': '覆盖政策', 'unmeasured_severe_dimensions': '未覆盖的严重负例维度',
    'scores': '各维度得分', 'uncertainty': '不确定程度', 'review_required': '需要复核',
    'output': '最终输出', 'text': '文本', 'tool_calls': '工具调用', 'arguments': '工具参数',
    'payload': '事件内容', 'authority': '证据来源', 'elapsed_ms': '经过时间（毫秒）',
    'completed': '完成数', 'dropped_local': '本地丢弃', 'cancelled': '取消数',
}
STATES = {
    'passed': '通过', 'failed': '未通过', 'inconclusive': '不可判定', 'not_evaluated': '未评估',
    'running': '运行中', 'queued': '排队中', 'completed': '已完成', 'cancelled': '已取消',
    'paused': '已暂停', 'pending': '待处理', 'error': '错误', 'environment_error': '环境异常',
    'validated': '已验证，待采用', 'activated': '已采用', 'rejected': '已拒绝',
    'healthy': '正常', 'degraded': '异常', 'unavailable': '不可用', 'unknown': '未知',
    'stopped': '已停止', 'succeeded': '成功', 'graded': '已评分', 'not_observed': '未观测',
    'manual_select': '人工采用', 'validated_auto': '验证通过后采用', 'diagnostic_auto': '仅诊断版本自动采用',
    'closed_loop': '并发用户', 'open_loop': '独立任务到达', 'advisory': '辅助评分', 'off': '关闭',
    'diagnostic': '诊断评测', 'release_gate': '发布门禁', 'original': '执行时评分', 'latest': '最新修订',
    'low': '低', 'medium': '中', 'high': '高', 'higher_is_better': '越高越好',
    'lower_is_better': '越低越好', 'interval': '固定间隔', 'date': '指定日期', 'event': '变更事件',
}


def key_label(key):
    return LABELS.get(str(key), str(key).replace('_', ' '))


def state_label(value):
    return STATES.get(str(value), str(value))


def badge(value):
    tone = 'good' if value in {'passed', 'healthy', 'activated', 'graded'} else 'muted'
    if value in {'failed', 'error', 'environment_error', 'rejected'}:
        tone = 'bad'
    return '<span class="eval-status eval-status-' + tone + '">' + escape(state_label(value or 'unknown')) + '</span>'


def render_value(value):
    """Values always remain data: recursively escape text and never stringify containers."""
    if value is None or value == '':
        return '<span class="eval-muted">—</span>'
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, dict):
        if not value:
            return '<span class="eval-muted">暂无</span>'
        return '<dl class="eval-key-values">' + ''.join(
            '<div><dt>' + escape(key_label(key)) + '</dt><dd>' + render_value(
                state_label(child) if isinstance(child, str) and key in {'status', 'state', 'lifecycle', 'verdict', 'gate_verdict', 'quality_verdict', 'health', 'mode', 'activation_policy', 'direction', 'uncertainty'} else child
            ) + '</dd></div>'
            for key, child in value.items()
        ) + '</dl>'
    if isinstance(value, (list, tuple)):
        if not value:
            return '<span class="eval-muted">暂无</span>'
        if all(not isinstance(child, (dict, list, tuple)) for child in value):
            return '、'.join(render_value(child) for child in value)
        return '<ul class="eval-value-list">' + ''.join('<li>' + render_value(child) + '</li>' for child in value) + '</ul>'
    return escape(str(value)).replace('\n', '<br>')


def render_table(headers, rows):
    status_headers = {'状态', '质量', '门禁', '门禁判定', '执行状态', '质量判定'}
    return '<div class="eval-table-wrap"><table><thead><tr>' + ''.join('<th>' + escape(str(h)) + '</th>' for h in headers) + '</tr></thead><tbody>' + ''.join('<tr>' + ''.join('<td>' + render_value(state_label(value) if isinstance(value, str) and index < len(headers) and headers[index] in status_headers else value) + '</td>' for index, value in enumerate(row)) + '</tr>' for row in rows) + '</tbody></table></div>'


def stat_cards(items):
    return '<dl class="eval-stats">' + ''.join(
        '<div><dt>' + escape(title) + '</dt><dd>' + escape(str(value) if value is not None else '未测') + '</dd>'
        + ('<small>' + escape(hint) + '</small>' if hint else '') + '</div>'
        for title, value, hint in items
    ) + '</dl>'


def percent(value):
    return '未测' if value is None else f'{float(value) * 100:.1f}%'
