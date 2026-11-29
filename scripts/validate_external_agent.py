"""Explicit acceptance against configured external targets; never substitutes a mock."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
import time

from iatest.evaluation.service import run_suite
from iatest.evaluation.storage import EvaluationStore, now, write_json
from iatest.evaluation.workload import run_workload
from iatest.execution.control import RunControl, handle_interrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--project', required=True)
    parser.add_argument('--suite-ref', required=True)
    parser.add_argument('--workload-ref')
    parser.add_argument('--require-real-soak-seconds', type=float, default=0)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.require_real_soak_seconds < 0 or (args.require_real_soak_seconds and not args.workload_ref):
        parser.error('A real duration requirement needs --workload-ref and nonnegative seconds')
    store = EvaluationStore(args.root.resolve(), args.project)
    started = time.monotonic()
    control = RunControl()
    with handle_interrupt(control):
        suite = run_suite(store.root, store.project, args.suite_ref, control)
        store.engine.save_result(suite)
        workload_started = time.monotonic()
        workload = run_workload(store.root, store.project, args.workload_ref, control=control) if args.workload_ref else None
        actual = time.monotonic() - workload_started if workload else 0
    covered = workload.get("covered_seconds", 0) if workload else 0
    duration_met = actual >= args.require_real_soak_seconds and covered >= args.require_real_soak_seconds
    result = {'created_at': now(), 'target_kind': 'user_configured_external_target', 'suite': asdict(suite), 'workload': workload, 'actual_workload_wall_seconds': actual, 'required_real_soak_seconds': args.require_real_soak_seconds, 'real_duration_met': duration_met, 'total_wall_seconds': time.monotonic() - started, 'passed': suite.verdict == 'passed' and (workload is None or workload['gate_verdict'] == 'passed') and duration_met}
    write_json(args.output, result, immutable=True)
    print(str(args.output))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
