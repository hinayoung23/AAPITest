"""Public import examples, independent of project assets and credentials."""
from __future__ import annotations

import csv
from importlib.resources import files
import io
import json

from iatest.evaluation.contracts import GROUPS, loads, validate_asset

SEED_TEMPLATES = {
    'dataset': 'orders-v1.json', 'oracle': 'ORDER-001.json',
    'suite': 'order-compare.json', 'profile': 'workflow-tool-v1.json',
    'fixture': 'order-shop-v1.json', 'user_driver': 'order-confirm-v1.json',
    'tool_catalog': 'order-tools-v1.json', 'metric_template': 'agent-core-v1.json',
    'source_registry': 'agent-sources-v1.json', 'source_family': 'agent-families-v1.json',
    'generation_recipe': 'order-generation-v1.json', 'refresh_policy': 'agent-refresh-v1.json',
    'workload': 'order-soak-v1.json',
}
TARGET_TEMPLATES = {
    'http_standard': 'order-A.json', 'http_mapping': 'existing-http.json',
    'stdio': 'python-stdio.json',
}


def template_download(kind, variant=''):
    """Return bytes, MIME type and a fixed filename; never accept a file path."""
    if kind == 'table':
        if variant not in {'', 'single_turn', 'multi_turn'}:
            raise ValueError('未知评测表格模板')
        multi = variant == 'multi_turn'
        columns = ['case_id', 'title', 'input_text', 'expected_text']
        rows = [
            ['QA-001', '简单计算', '请只输出1加1的结果。', '2'],
            ['QA-002', '事实问答', '中国的首都是哪里？请只输出城市名称。', '北京'],
        ]
        if multi:
            columns += ['session_id', 'turn_id']
            rows = [
                ['CHAT-001', '跨轮记忆', '请记住代号“青竹”，并只回复“已记住”。', '已记住', 'session-001', 1],
                ['CHAT-001', '跨轮记忆', '刚才的代号是什么？请只输出代号。', '青竹', 'session-001', 2],
            ]
        output = io.StringIO(newline='')
        writer = csv.writer(output)
        writer.writerow(columns)
        writer.writerows(rows)
        name = 'multi-turn' if multi else 'single-turn'
        return output.getvalue().encode('utf-8-sig'), 'text/csv; charset=utf-8', 'agent-evaluation-' + name + '.csv'
    if kind not in GROUPS or (kind != 'target' and variant):
        raise ValueError('未知评测资产模板')
    if kind == 'target':
        filename = TARGET_TEMPLATES.get(variant or 'http_standard')
        if filename is None:
            raise ValueError('未知目标接入模板')
    else:
        filename = SEED_TEMPLATES.get(kind)
    if filename:
        value = loads(files('iatest.evaluation').joinpath('seeds', GROUPS[kind], filename).read_bytes())
    elif kind == 'mapping':
        value = {'schema_version': 1, 'id': 'example-trace-mapping', 'version': '1',
                 'fields': {'messages': '/messages', 'final_output': '/output', 'events': '/events',
                            'usage': '/usage', 'timing': '/timing', 'session_id': '/session_id'}}
    elif kind == 'experiment':
        value = {'schema_version': 1, 'id': 'example-experiment', 'version': '1',
                 'objective': '比较两个 Agent 版本；请替换真实基线运行及其冻结摘要。',
                 'baseline_run_id': 'REPLACE_WITH_BASELINE_RUN_ID', 'baseline_manifest_sha256': '0' * 64,
                 'baseline_grade_revision': 1, 'suite_ref': 'assets/agent/suites/order-compare.json'}
    else:
        raise ValueError('该资产类型暂无模板')
    validate_asset(kind, value)
    content = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    suffix = '-' + (variant or 'http_standard') if kind == 'target' else ''
    return content, 'application/json; charset=utf-8', 'agent-' + kind.replace('_', '-') + suffix + '.json'
