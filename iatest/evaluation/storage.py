"""Project file facts, content-addressed versions and a recoverable SQLite ledger."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
import os
from pathlib import Path
import sqlite3
import threading
import uuid

from iatest.core.files import atomic_write_text, private_permissions
from iatest.core.locking import project_operation_lock
from iatest.core.paths import project_dir, project_runtime_dir, project_reports_root
from iatest.engines.store import EngineStore, identifier
from iatest.evaluation.contracts import GROUPS, canonical, digest, loads, references, validate_asset


def now():
    return datetime.now(UTC).isoformat()


def inside(path: Path, base: Path):
    if not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("Evaluation path escaped project")
    return path


def read_json(path: Path, maximum=4 * 1024 * 1024):
    from iatest.core.sandbox import read_file
    return loads(read_file(path, maximum))


def write_json(path: Path, value, *, immutable=False):
    if immutable and path.exists():
        if digest(read_json(path, 64 * 1024 * 1024)) != digest(value):
            raise ValueError("Cannot overwrite immutable evaluation evidence")
        return
    atomic_write_text(path, canonical(value).decode() + "\n", private=True)


class Ledger:
    def __init__(self, root, project):
        self.directory = project_runtime_dir(root, project) / "state/evaluation"
        self.reports = project_reports_root(root,project)/'agent'
        inside(self.directory, project_dir(root, project))
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "ledger.sqlite"
        with self.connection() as db:
            db.executescript("""
                create table if not exists records(namespace text,key text,body text not null,updated text not null,primary key(namespace,key));
                create table if not exists leases(key text primary key,owner text not null,expires real not null);
                create table if not exists events(id text primary key,topic text not null,dedupe text unique not null,body text not null,status text not null,created text not null);
                create table if not exists permits(id text primary key,scope text not null,state text not null,body text not null);
                create table if not exists deleted_records(namespace text,key text,run_id text not null,primary key(namespace,key));
            """)
        private_permissions(self.path)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=20)
        try:
            db.row_factory = sqlite3.Row
            db.execute("pragma journal_mode=WAL")
            db.execute("pragma busy_timeout=20000")
            with db:
                yield db
        finally:
            db.close()

    def get(self, namespace, key, default=None):
        with self.connection() as db:
            row = db.execute("select body from records where namespace=? and key=?", (namespace, key)).fetchone()
        return loads(row[0]) if row else default

    def fact(self, namespace, key):
        """Read the durable mirror without mutating or rebuilding any indexes."""
        if self.retired(namespace, key): return None
        path = self.directory / 'facts' / digest(namespace)[:16] / (digest(key) + '.json')
        if not path.exists():
            return None
        fact = read_json(path, 67108864)
        if fact.get('namespace') != namespace or fact.get('key') != key:
            raise ValueError('Evaluation fact identity differs from its path')
        return fact['value']

    def put(self, namespace, key, value):
        with self.connection() as db:
            db.execute('begin immediate')
            payload = value.get('payload', {}) if isinstance(value, dict) else {}
            owner = (value.get('run_id') or (payload.get('run_id') if isinstance(payload, dict) else None)) if isinstance(value, dict) else None
            if namespace != 'retention_tombstones' and (db.execute('select 1 from deleted_records where namespace=? and key=?', (namespace, key)).fetchone() or (owner and db.execute("select 1 from deleted_records where namespace='runs' and key=?", (owner,)).fetchone())):
                raise ValueError('Evaluation record was deleted by retention')
            self.mirror(namespace, key, value)
            if namespace == 'retention_tombstones': self._retire(db, value)
            db.execute("insert or replace into records values(?,?,?,?)", (namespace, key, canonical(value).decode(), now()))

    def retired(self, namespace, key):
        with self.connection() as db:
            return db.execute('select 1 from deleted_records where namespace=? and key=?', (namespace, key)).fetchone() is not None

    @staticmethod
    def _retire(db, tombstone):
        groups = tombstone.get('record_groups', [tombstone.get('record_keys', [])])
        for namespace, key in (pair for group in groups for pair in group):
            db.execute('insert or ignore into deleted_records values(?,?,?)', (namespace, key, tombstone['run_id']))
            db.execute('delete from records where namespace=? and key=?', (namespace, key))
            if namespace == '_events': db.execute('delete from events where id=?', (key,))
            if namespace == '_permits': db.execute('delete from permits where id=?', (key,))

    def mirror(self, namespace, key, value):
        # Database indexes may be rebuilt; handles and accounting must survive that.
        path = self.directory / 'facts' / (digest(namespace)[:16]) / (digest(key) + '.json')
        write_json(path, {'namespace': namespace, 'key': key, 'value': value})

    def rebuild(self):
        """Restore missing indexes only. Never reset live ownership or replay inputs."""
        restored = 0
        with self.connection() as db:
            db.execute('begin immediate')
            # Retention intent wins even if the process died before old fact
            # files were removed, or the SQLite index itself was lost.
            for path in sorted((self.directory / 'facts' / digest('retention_tombstones')[:16]).glob('*.json')):
                fact = read_json(path, 67108864)
                self._retire(db, fact['value'])
            for path in sorted((self.directory / 'facts').glob('*/*.json')):
                fact = read_json(path, 67108864)
                namespace, key, value = fact['namespace'], fact['key'], fact['value']
                if db.execute('select 1 from deleted_records where namespace=? and key=?', (namespace, key)).fetchone():
                    continue
                if namespace == '_permits':
                    if value['state'] != 'released':
                        restored += db.execute('insert or ignore into permits values(?,?,?,?)', (key, value['scope'], 'pending_reconciliation', canonical(value['body']).decode())).rowcount
                elif namespace == '_events':
                    restored += db.execute('insert or ignore into events values(?,?,?,?,?,?)', (key, value['topic'], value['dedupe'], canonical(value['body']).decode(), value['status'], value['created'])).rowcount
                else:
                    if namespace == 'slots' and isinstance(value,dict) and value.get('run_id') and value.get('trial_id'):
                        from iatest.evaluation.trial_outcomes import sealed_trial_result
                        try:
                            trial = inside(self.reports/identifier(value['run_id'])/'trials'/identifier(value['trial_id']),self.reports)
                            value = sealed_trial_result(trial,value) or value
                        except (OSError,ValueError): pass
                    restored += db.execute('insert or ignore into records values(?,?,?,?)', (namespace, key, canonical(value).decode(), now())).rowcount
        return {'restored': restored, 'input_replayed': False, 'permits_require_reconciliation': len(self.permits())}

    def list(self, namespace, limit=1000):
        with self.connection() as db:
            return [loads(row[0]) for row in db.execute("select body from records where namespace=? order by updated desc limit ?", (namespace, min(10000, limit)))]

    @contextmanager
    def lease(self, key, seconds=30):
        import time
        owner = f"{os.getpid()}:{uuid.uuid4().hex}"
        with self.connection() as db:
            db.execute("begin immediate")
            row = db.execute("select * from leases where key=?", (key,)).fetchone()
            if row and row["expires"] > time.time():
                raise RuntimeError("Evaluation resource already has a live owner")
            db.execute("insert or replace into leases values(?,?,?)", (key, owner, time.time() + seconds))
        stop = threading.Event()
        lost = threading.Event()

        def heartbeat():
            while not stop.wait(max(0.1, seconds / 4)):
                try:
                    with self.connection() as db:
                        result = db.execute("update leases set expires=? where key=? and owner=?", (time.time() + seconds, key, owner))
                        if result.rowcount != 1:
                            lost.set()
                            return
                except sqlite3.Error:
                    lost.set()
                    return
        worker = threading.Thread(target=heartbeat, daemon=True)
        worker.start()
        try:
            yield lost
            if lost.is_set():
                raise RuntimeError("Evaluation owner lease was lost")
        finally:
            stop.set()
            worker.join(timeout=2)
            with self.connection() as db:
                db.execute("delete from leases where key=? and owner=?", (key, owner))

    def emit(self, topic, body, dedupe):
        if topic == 'source_change_verified':
            from iatest.evaluation.runtime_contracts import validate_runtime
            validate_runtime('source_change_event', body)
        event_id = "event-" + digest([topic, dedupe])[:24]
        with self.connection() as db:
            db.execute('begin immediate')
            stamp = now()
            if not db.execute('select 1 from events where id=?', (event_id,)).fetchone():
                self.mirror('_events', event_id, {'topic': topic, 'dedupe': dedupe, 'body': body, 'status': 'pending', 'created': stamp})
            db.execute("insert or ignore into events values(?,?,?,?,?,?)", (event_id, topic, dedupe, canonical(body).decode(), "pending", stamp))
        return event_id

    def events(self, status="pending"):
        with self.connection() as db:
            return [{**dict(row), "body": loads(row["body"])} for row in db.execute("select * from events where status=? order by created,id limit 1000", (status,))]

    def acknowledge(self, event_ids):
        with self.connection() as db:
            db.execute('begin immediate')
            for key in event_ids:
                row = db.execute('select * from events where id=?', (key,)).fetchone()
                if row: self.mirror('_events', key, {**dict(row), 'body': loads(row['body']), 'status': 'processed'})
            db.executemany("update events set status='processed' where id=?", [(key,) for key in event_ids])

    def reserve_permit(self, trial_id, scope, body, *, limit=32, scope_limit=32):
        with self.connection() as db:
            db.execute("begin immediate")
            if db.execute("select 1 from permits where id=?", (trial_id,)).fetchone():
                raise ValueError("Trial already has a reserved remote permit; reconcile before reuse")
            total = db.execute("select count(*) from permits").fetchone()[0]
            scoped = db.execute("select count(*) from permits where scope=?", (scope,)).fetchone()[0]
            if total >= limit or scoped >= scope_limit:
                return False
            self.mirror('_permits', trial_id, {'scope': scope, 'state': 'reserved', 'body': body})
            db.execute("insert into permits values(?,?,?,?)", (trial_id, scope, "reserved", canonical(body).decode()))
            return True

    def release_permit(self, trial_id, *, confirmed):
        with self.connection() as db:
            db.execute('begin immediate')
            row = db.execute('select * from permits where id=?', (trial_id,)).fetchone()
            if row: self.mirror('_permits', trial_id, {'scope': row['scope'], 'state': 'released' if confirmed else 'pending_reconciliation', 'body': loads(row['body'])})
            if confirmed:
                db.execute("delete from permits where id=?", (trial_id,))
            else:
                db.execute("update permits set state='pending_reconciliation' where id=?", (trial_id,))

    def permits(self):
        with self.connection() as db:
            return [{**dict(row), "body": __import__("json").loads(row["body"])} for row in db.execute("select * from permits")]

    def reserve_counter(self, key, count, maximum, *, initial=0):
        from iatest.evaluation.control import EvaluationError
        with self.connection() as db:
            db.execute("begin immediate")
            row = db.execute("select body from records where namespace='budget_counters' and key=?", (key,)).fetchone()
            used = loads(row[0])["used"] if row else initial
            if used + count > maximum:
                raise EvaluationError("parent_budget_exhausted", "Persistent workload budget exhausted", "harness")
            value = {"id": key, "used": used + count, "maximum": maximum}
            self.mirror('budget_counters', key, value)
            db.execute("insert or replace into records values('budget_counters',?,?,?)", (key, canonical(value).decode(), now()))
            return used + count

    def reserve_ai_budget(self, scope, tokens, *, max_calls, max_tokens):
        from iatest.evaluation.control import EvaluationError
        with self.connection() as db:
            db.execute('begin immediate')
            raw = db.execute("select body from records where namespace='ai_parent_budgets' and key=?", (scope,)).fetchone()
            row = loads(raw[0]) if raw else {'scope': scope, 'calls': 0, 'tokens': 0, 'max_calls': max_calls, 'max_tokens': max_tokens}
            row['max_calls'] = min(row['max_calls'], max_calls); row['max_tokens'] = min(row['max_tokens'], max_tokens)
            if row['calls'] + 1 > row['max_calls'] or row['tokens'] + tokens > row['max_tokens']:
                raise EvaluationError('judge_budget_exhausted', 'Parent workload judge budget is exhausted', 'harness')
            row.update(calls=row['calls'] + 1, tokens=row['tokens'] + tokens)
            self.mirror('ai_parent_budgets', scope, row)
            db.execute("insert or replace into records values('ai_parent_budgets',?,?,?)", (scope, canonical(row).decode(), now()))

    def settle_ai_budget(self, scope, reserved, actual):
        with self.connection() as db:
            db.execute('begin immediate')
            row = loads(db.execute("select body from records where namespace='ai_parent_budgets' and key=?", (scope,)).fetchone()[0])
            row['tokens'] = max(0, row['tokens'] - reserved + actual)
            self.mirror('ai_parent_budgets', scope, row)
            db.execute("update records set body=?,updated=? where namespace='ai_parent_budgets' and key=?", (canonical(row).decode(), now(), scope))


class EvaluationStore:
    def __init__(self, root, project):
        self.root, self.project = Path(root).resolve(), project
        self.base = project_dir(self.root, project)
        self.engine = EngineStore(self.root, project)
        self.ledger = Ledger(self.root, project)

    def asset_path(self, kind, name):
        if kind not in GROUPS:
            raise ValueError("Unknown evaluation asset type")
        return inside(self.base / "assets/agent" / GROUPS[kind] / (identifier(name) + ".json"), self.base)

    def import_asset(self, kind, value, *, filename=None, activate=True):
        validate_asset(kind, value)
        sha = digest(value)
        name = identifier(value["id"])
        path = self.asset_path(kind, name)
        with project_operation_lock(self.root, self.project, operation="evaluation-import", lock_file="storage.lock"):
            # Version immutability includes inactive history and survives ledger rebuild.
            history = self.base / "assets/agent/versions" / kind / name
            for previous_path in history.glob("*.json"):
                previous = read_json(previous_path)
                if previous["version"] == value["version"] and digest(previous) != sha:
                    raise ValueError("Same asset version has different content")
            if path.exists():
                previous = read_json(path)
                if previous.get("version") == value["version"] and digest(previous) != sha:
                    raise ValueError("Same asset version has different content")
            archive = inside(self.base / "assets/agent/versions" / kind / name / (sha + ".json"), self.base)
            write_json(archive, value, immutable=True)
            if activate:
                self.engine.save_artifact("agent_" + kind, value, artifact_id=name, replace=True)
            if filename:
                candidate = identifier(Path(filename).stem) + ".json"
                logical = "assets/agent/" + GROUPS[kind] + "/" + candidate
                self.ledger.put("aliases", logical, {"kind": kind, "id": name})
                aliases_path = inside(self.base / "assets/agent/aliases.json", self.base)
                aliases = read_json(aliases_path) if aliases_path.exists() else {}
                aliases[logical] = {"kind": kind, "id": name}
                write_json(aliases_path, aliases)
            self.ledger.put("versions", f"{kind}:{name}:{sha}", {"kind": kind, "id": name, "version": value["version"], "sha256": sha, "active": activate})
        return {"id": name, "version": value["version"], "sha256": sha, "path": str(path.relative_to(self.base)), "active": activate}

    def get(self, kind, name):
        return validate_asset(kind, read_json(self.asset_path(kind, name)))

    def activate_bundle(self, entries, *, basis=None, channel='release'):
        """Publish related pointers through the existing file transaction journal."""
        if channel not in {'release', 'diagnostic'}: raise ValueError('Unknown activation channel')
        with project_operation_lock(self.root, self.project, operation="evaluation-publish", lock_file="storage.lock"):
            if basis:
                for ref, sha in basis.get('active_dependencies', {ref: entry['sha256'] for ref, entry in basis['assets'].items()}).items():
                    kind, current = self.resolve(ref, channel=basis.get('dependency_channels', {}).get(ref, 'release'))
                    if digest(current) != sha:
                        raise ValueError("Candidate basis changed; regenerate or revalidate before activation")
            for kind, value in entries:
                self.import_asset(kind, value, activate=False)
            release_id = 'release-' + uuid.uuid4().hex[:24]
            previous = []
            for kind, value in entries:
                before = self.ledger.get('diagnostic_selections', 'active', {}).get(kind + ':' + value['id']) if channel == 'diagnostic' else self.get(kind, value['id']) if self.asset_path(kind, value['id']).exists() else None
                previous.append({'kind': kind, 'id': value['id'], 'before': before, 'after': value})
            release = {'schema_version': 1, 'id': release_id, 'created_at': now(), 'entries': previous, 'channel': channel, 'basis_sha256': digest(basis or {})}
            write_json(self.run_directory(release_id, operation=True) / 'release.json', release, immutable=True)
            if channel == 'diagnostic':
                # One durable bundle pointer makes related diagnostic versions visible together.
                selections = self.ledger.get('diagnostic_selections', 'active', {})
                selections.update({kind + ':' + value['id']: value for kind, value in entries})
                self.ledger.put('diagnostic_selections', 'active', selections)
            else:
                with self.engine.connection() as db:
                    for kind, value in entries:
                        db.execute("insert or replace into artifacts values(?,?,?,?)", ("agent_" + kind, value["id"], now(), canonical(value).decode()))
            for kind, value in entries:
                sha = digest(value)
                self.ledger.put("versions", f"{kind}:{value['id']}:{sha}", {"kind": kind, "id": value["id"], "version": value["version"], "sha256": sha, "active": True})

            self.ledger.put('releases', release_id, {**release, 'state': 'activated', 'activated_at': now()})
            from iatest.evaluation.dependencies import template_published
            for entry in previous:
                if channel == 'release' and entry['kind'] == 'metric_template': template_published(self, entry['before'], entry['after'])
            return {'release_id': release_id, 'state': 'activated', 'activation_channel': channel}

    def list(self, kind):
        return [validate_asset(kind, row) for row in self.engine.artifacts("agent_" + kind, limit=200)]

    def resolve(self, reference, *, channel='release'):
        if channel not in {'release', 'diagnostic'}: raise ValueError('Unknown asset channel')
        if not isinstance(reference, str) or ".." in Path(reference).parts or not reference.startswith("assets/agent/"):
            raise ValueError("Expected a project-relative Agent asset reference")
        path = inside(self.base / reference, self.base / "assets/agent")
        kind = next((key for key, group in GROUPS.items() if Path(reference).parent == Path("assets/agent") / group), None)
        if kind is None or path.suffix != ".json":
            raise ValueError("Unknown Agent asset path")
        if channel == 'diagnostic':
            alias = self.ledger.get('aliases', reference, {})
            name = alias.get('id', path.stem)
            selected = self.ledger.get('diagnostic_selections', 'active', {}).get(kind + ':' + name)
            if selected: return kind, validate_asset(kind, selected)
        if path.is_file():
            return kind, validate_asset(kind, read_json(path))
        alias = self.ledger.get("aliases", reference)
        if not alias:
            aliases_path = self.base / "assets/agent/aliases.json"
            if aliases_path.exists():
                alias = read_json(aliases_path).get(reference)
        if alias and alias["kind"] == kind:
            return kind, self.get(kind, alias["id"])
        return kind, self.get(kind, path.stem)

    def freeze(self, reference, *, root_asset=None, channel=None):
        with project_operation_lock(self.root, self.project, operation='evaluation-freeze', lock_file='storage.lock'):
            return self._freeze(reference, root_asset=root_asset, channel=channel)

    def _freeze(self, reference, *, root_asset=None, channel=None):
        if channel not in {None, 'release', 'diagnostic'}: raise ValueError('Unknown asset channel')
        assets, visiting, generation_manifests, pins, active_dependencies, dependency_channels = {}, set(), {}, {}, {}, {}
        selected_channel = channel
        diagnostic = self.ledger.get('diagnostic_selections', 'active', {})
        def visit(ref, expected=None):
            nonlocal selected_channel
            if ref in visiting:
                raise ValueError("Cyclic Agent asset dependency")
            if ref in assets:
                if expected and assets[ref]['sha256'] != expected:
                    raise ValueError('Conflicting dependency pins: ' + ref)
                return
            visiting.add(ref)
            if ref == reference and root_asset is not None:
                kind, value = root_asset
                value = validate_asset(kind, value)
                if selected_channel is None: selected_channel = 'diagnostic' if value.get('purpose') == 'diagnostic' else 'release'
            else:
                kind, value = self.resolve(ref, channel=selected_channel or 'release')
                if selected_channel is None:
                    selected_channel = 'diagnostic' if ref == reference and value.get('purpose') == 'diagnostic' else 'release'
                chosen = diagnostic.get(kind + ':' + value['id']) if selected_channel == 'diagnostic' else None
                if chosen:
                    value = validate_asset(kind, chosen)
                    dependency_channels[ref] = 'diagnostic'
                active_dependencies[ref] = digest(value)
            expected = expected or pins.get(ref)
            if expected and digest(value) != expected:
                path = inside(self.base / 'assets/agent/versions' / kind / value['id'] / (expected + '.json'), self.base)
                value = validate_asset(kind, read_json(path))
                if digest(value) != expected: raise ValueError('Archived dependency digest differs')
            for child, sha in value.get('dependency_pins', {}).items():
                if child in pins and pins[child] != sha: raise ValueError('Conflicting dependency pins: ' + child)
                pins[child] = sha
            for child, sha in value.get('dependency_pins', {}).items():
                visit(child, sha)
            if kind == "dataset" and value.get("provenance"):
                provenance = value["provenance"]
                key = provenance["generation_operation_id"]
                source_manifest = read_json(self.run_directory(key, operation=True) / "manifest.json", 67108864)
                if digest(source_manifest) != provenance["generation_manifest_sha256"]:
                    raise ValueError("Dataset generation provenance digest differs")
                generation_manifests[key] = {"sha256": digest(source_manifest), "manifest": source_manifest}
            for child in references(value):
                visit(child)
            assets[ref] = {"kind": kind, "sha256": digest(value), "version": value["version"], "value": value}
            visiting.remove(ref)
        visit(reference)
        families = {f['id'] for entry in assets.values() if entry['kind'] == 'source_family' for f in entry['value']['families']}
        health = [row for row in self.ledger.list('source_health', 10000) if row['family_id'] in families]
        manifest = {"schema_version": 1, "root_ref": reference, "assets": assets, "active_dependencies": active_dependencies, 'dependency_channels': dependency_channels, "generation_manifests": generation_manifests, "source_monitor_snapshot": health, "sha256": digest({key: row["sha256"] for key, row in assets.items()})}
        from iatest.evaluation.metrics import specification, dependency_order, REGISTRY
        selected = {m['id'] for row in assets.values() if row['kind'] == 'profile' for m in row['value'].get('selected_metrics', [])}
        if assets[reference]['kind'] == 'workload':
            selected.update(name for name in REGISTRY if specification(name)['scope'] in {'window', 'session'})
        manifest['metric_specs'] = [specification(name) for name in dependency_order(sorted(selected), scope='session')]
        manifest['metric_specs_sha256'] = digest(manifest['metric_specs'])
        options = assets[reference]['value'].get('judge', {})
        if options.get('mode') == 'calibrated_gate':
            from iatest.evaluation.semantic import judge_configuration
            report = self.ledger.get('calibrations', options.get('calibration_id', ''))
            if not report: raise ValueError('Unknown calibration report')
            saved = read_json(self.run_directory(report['id'], operation=True) / 'calibration.json', 16777216)
            if digest(saved) != digest(report): raise ValueError('Calibration evidence differs from its immutable record')
            manifest['calibration'] = {'report': report, 'judge_config': judge_configuration(self, options.get('rubric', {}), model_role=options.get('model_role'))}
        return manifest

    def run_directory(self, run_id, *, operation=False):
        if self.ledger.retired('operations' if operation else 'runs', run_id):
            raise ValueError('Run was deleted by retention')
        kind = "agent-operations" if operation else "agent"
        path = inside(self.base / "reports" / kind / identifier(run_id), self.base)
        path.mkdir(parents=True, exist_ok=True)
        private_permissions(path)
        return path

    def operation(self, kind, payload, *, operation_id=None):
        key = operation_id or "op-" + uuid.uuid4().hex[:24]
        directory = self.run_directory(key, operation=True)
        previous = read_json(directory / 'result.json', 67108864) if (directory / 'result.json').exists() else self.ledger.get('operations', key)
        if previous:
            if previous['operation_kind'] != kind or digest(previous.get('payload', {})) != digest(payload):
                raise ValueError('Operation identity is already bound to different inputs')
            self.ledger.put('operations', key, previous)
            return key
        from iatest.evaluation.runtime_contracts import validate_runtime
        stamp = now()
        value = {'schema_version': 1, 'id': key, 'operation_kind': kind, 'lifecycle': 'planned', 'created_at': stamp, 'updated_at': stamp, 'payload': payload, 'result': {}}
        validate_runtime('operation_result', value)
        self.ledger.put('operations', key, value)
        return key

    def candidate(self, key, value):
        previous = self.ledger.get("candidates", key, {})
        state = value["state"]
        stamp = now()
        history = previous.get("history", [])
        if not history or history[-1]["state"] != state:
            history = [*history, {"state": state, "at": stamp}][-1000:]
        result = {**previous, **value, "id": key, "history": history, state + "_at": stamp}
        if state != "validation_failed":
            result.pop("error", None)
        self.ledger.put("candidates", key, result)
        return result

    def save_operation(self, key, result):
        from iatest.core.locking import file_lock
        directory = self.run_directory(key, operation=True)
        with file_lock(directory / '.result.lock', operation='evaluation-result', timeout_seconds=30):
            return self._save_operation(key, result, directory)

    def _save_operation(self, key, result, directory):
        previous = self.ledger.get("operations", key, {})
        from iatest.evaluation.runtime_contracts import validate_runtime, OPERATION_PROJECTIONS
        body = {name: child for name, child in result.items() if name not in {'id', 'schema_version', 'operation_kind', 'created_at', 'updated_at', 'payload', 'lifecycle'}}
        unknown = set(body) - set(OPERATION_PROJECTIONS) - {'result'}
        if unknown: raise ValueError('Unknown operation result fields: ' + ', '.join(sorted(unknown)))
        value = {'schema_version': 1, 'id': key, 'operation_kind': previous['operation_kind'], 'created_at': previous['created_at'], 'updated_at': now(), 'payload': previous.get('payload', {}), 'lifecycle': result.get('lifecycle', 'completed'), 'result': body, **{name: child for name, child in body.items() if name in OPERATION_PROJECTIONS}}
        validate_runtime('operation_result', value)
        path = directory / 'result.json'
        if path.exists():
            sealed = read_json(path, 67108864)
            if any(digest(value[k]) != digest(sealed[k]) for k in ('operation_kind', 'payload', 'lifecycle', 'result')):
                raise ValueError('Cannot overwrite immutable evaluation operation')
            self.ledger.put('operations', key, sealed)
            return sealed
        if value.get("lifecycle") == "completed":
            write_json(path, value, immutable=True)
        elif value.get("lifecycle") in {"error", "cancelled", "timed_out"}:
            write_json(self.run_directory(key, operation=True) / ("failure-" + uuid.uuid4().hex[:16] + ".json"), value, immutable=True)
        self.ledger.put("operations", key, value)
        return value
