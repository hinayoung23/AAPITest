"""Locally enrolled JSONL process adapters with bounded framing and process cleanup."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from iatest.core.env import environment_values
from iatest.core.locking import workspace_config_lock
from iatest.evaluation.adapters import AgentHTTP, TERMINAL
from iatest.evaluation.contracts import canonical, loads, digest
from iatest.evaluation.control import EvaluationError
from iatest.evaluation.storage import EvaluationStore, inside, read_json, write_json, now
from iatest.engines.store import identifier
from iatest.execution.control import RunCancelled, RunControl


DOCKER_CONTROL_ENV = {'DOCKER_CONTEXT', 'DOCKER_HOST', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'}
LAUNCH_GRACE_SECONDS = 10


def docker_command(host):
    if not isinstance(host, str) or not host.startswith(('unix:///', 'npipe:////')) or any(c in host for c in ('\x00', '\r', '\n')):
        raise ValueError('Container runner requires a pinned local Docker endpoint')
    executable = shutil.which('docker')
    if not executable: raise ValueError('Container runtime is unavailable')
    return [executable, '--host', host]


def docker_environment():
    return {key: value for key, value in os.environ.items() if key.upper() not in DOCKER_CONTROL_ENV}


def docker_missing(result):
    error = result.stderr.lower()
    return result.returncode != 0 and (b'no such container' in error or b'no such object' in error)


def container_object(host, name, *, launch_id, daemon_id):
    """Resolve the recorded identity to an immutable container ID before removal."""
    command = docker_command(host)
    server = subprocess.run([*command, 'info', '--format', '{{json .ID}}'], env=docker_environment(), capture_output=True, timeout=5, check=False)
    if server.returncode != 0 or loads(server.stdout) != daemon_id:
        raise ValueError('Pinned Docker daemon identity is unavailable or has changed')
    result = subprocess.run([*command, 'inspect', '--format', '{"id":{{json .Id}},"labels":{{json .Config.Labels}}}', name], env=docker_environment(), capture_output=True, timeout=5, check=False)
    if docker_missing(result): return None
    if result.returncode != 0 or len(result.stdout) > 65536:
        raise ValueError('Cannot authenticate the recorded container')
    row = loads(result.stdout)
    if not isinstance(row, dict) or not re.fullmatch(r'[a-f0-9]{64}', str(row.get('id', ''))) or not isinstance(row.get('labels'), dict) or row['labels'].get('io.iatest.launch_id') != launch_id:
        raise ValueError('Container ownership label differs from the recorded launch')
    return row['id']


def remove_container(host, name, *, launch_id=None, daemon_id=None):
    if launch_id:
        name = container_object(host, name, launch_id=launch_id, daemon_id=daemon_id)
        if name is None: return True
    command, deadline = docker_command(host), time.monotonic()+5
    for attempt in range(3):
        remaining = deadline-time.monotonic()
        if remaining <= 0: return False
        removed = subprocess.run([*command, 'rm', '-f', name], env=docker_environment(), capture_output=True, timeout=remaining, check=False)
        if removed.returncode == 0 or docker_missing(removed): return True
        remaining = deadline-time.monotonic()
        if remaining <= 0: return False
        inspected = subprocess.run([*command, 'inspect', '--format', '{{.State.Running}}', name], env=docker_environment(), capture_output=True, timeout=remaining, check=False)
        if docker_missing(inspected): return True
        if inspected.returncode != 0: return False
        if attempt < 2: time.sleep(min(.05, max(0, deadline-time.monotonic())))
    return False


def enroll_runner(root, name, argv, *, environment_refs=(), isolation='process', image='', network='none', docker_host=''):
    identifier(name)
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or '\x00' in a for a in argv):
        raise ValueError('Runner argv must be an explicit list of strings')
    if isolation not in {'process', 'container'}: raise ValueError('Unknown runner isolation')
    if isolation == 'container' and (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[a-f0-9]{64}', image) or network not in {'none', 'bridge'}):
        raise ValueError('Container runner needs a pinned image and explicit network policy')
    # Preserve venv interpreter symlinks: resolving them discards site-packages.
    if isolation == 'process':
        executable = shutil.which(argv[0])
        if not executable: raise ValueError('Runner executable is not installed')
        argv = [str(Path(executable).absolute()), *argv[1:]]
    if any(not isinstance(n, str) or not n.isidentifier() for n in environment_refs):
        raise ValueError('Runner environment references must be variable names')
    row = {'id': name, 'argv': argv, 'environment_refs': list(environment_refs), 'isolation': isolation, 'image': image, 'network': network}
    if isolation == 'container':
        if any(n.upper() in DOCKER_CONTROL_ENV for n in environment_refs): raise ValueError('Docker control variables cannot be exported as target environment references')
        if not docker_host:
            docker = shutil.which('docker')
            if not docker: raise ValueError('Docker must be installed before enrolling a container runner')
            context = subprocess.check_output([docker, 'context', 'show'], text=True, timeout=5).strip()
            docker_host = subprocess.check_output([docker, 'context', 'inspect', context, '--format', '{{.Endpoints.docker.Host}}'], text=True, timeout=5).strip()
        docker_command(docker_host)
        row['docker_host'] = docker_host
    with workspace_config_lock(root):
        path = inside(Path(root) / '.iatest/eval-runners.json', Path(root))
        value = read_json(path) if path.exists() else {'schema_version': 1, 'runners': {}}
        if name in value['runners'] and value['runners'][name] != row:
            raise ValueError('Runner binding differs; register a new ID')
        value['runners'][name] = row
        write_json(path, value)
    return row


def runner_config(root, name):
    identifier(name)
    path = inside(Path(root) / '.iatest/eval-runners.json', Path(root))
    value = read_json(path) if path.exists() else {'runners': {}}
    if name not in value['runners']: raise ValueError('Runner is not enrolled on this control host')
    row = value['runners'][name]
    if row.get('isolation') == 'container':
        docker_command(row.get('docker_host'))
    return row


def process_stamp(pid):
    if os.name == 'nt':
        from iatest.evaluation.windows_job import process_stamp as windows_process_stamp
        return windows_process_stamp(pid)
    else:
        result = subprocess.run(['ps', '-p', str(int(pid)), '-o', 'lstart='], capture_output=True, text=True, timeout=5, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def reconcile_process(store, trial_id, *, cancel=False):
    """Authenticate the original process before signalling; never replay its input."""
    with store.ledger.lease('launch:' + trial_id):
        return _reconcile_process(store, trial_id, cancel=cancel)


def _reconcile_process(store, trial_id, *, cancel=False):
    row = store.ledger.fact('process_handles', trial_id) or store.ledger.get('process_handles', trial_id)
    intent = store.ledger.fact('launch_intents', trial_id) or store.ledger.get('launch_intents', trial_id)
    confirmation = store.ledger.fact('cleanup_confirmations', trial_id)
    if confirmation and row and confirmation.get('handle_sha256') == digest(row) and confirmation.get('host') == socket.gethostname():
        return _resource_reconciled(store, trial_id, False, reason='durable_cleanup_confirmation')
    if intent and intent.get('host') == socket.gethostname() and intent.get('phase') == 'prepared':
        # The guard cannot exec a target before a durable handle + commitment.
        # After its fixed deadline, even a delayed old parent cannot activate it.
        if time.time() <= intent['activation_deadline']:
            return {'trial_id': trial_id, 'resource_status': 'pending_reconciliation', 'remote_status': 'unknown', 'reason_code': 'launch_guard_deadline_pending', 'input_replayed': False}
        return _resource_reconciled(store, trial_id, False, reason='launch_never_committed')
    if not row or row.get('host') != socket.gethostname():
        raise ValueError('Local process handle is missing or belongs to another host')
    if os.name == 'nt' and row['isolation'] == 'process':
        if not row.get('windows_job_name'):
            result = {'trial_id':trial_id,'resource_status':'pending_reconciliation','remote_status':'unknown',
                      'reason_code':'windows_job_identity_missing','input_replayed':False}
            store.ledger.put('reconciliations',trial_id,result)
            return result
        from iatest.evaluation.windows_job import WindowsJob
        job = WindowsJob.open(row['windows_job_name'],row.get('launch_id'),cancel=cancel)
        if job is None:
            return _resource_reconciled(store,trial_id,False,reason='authenticated_windows_job_absent')
        try:
            active = bool(job.active())
            if active and cancel: active = not job.terminate()
            return _resource_reconciled(store,trial_id,active,reason='windows_job_accounted')
        finally:
            job.close()
    stamp = process_stamp(row['pid'])
    reused = bool(stamp and stamp != row['start_stamp'])
    if reused and row['isolation'] != 'container':
        raise ValueError('Process ID has been reused; refusing to signal an unrelated process')
    probe_denied = False
    def alive():
        nonlocal probe_denied
        if reused: return False
        if os.name == 'nt': return process_stamp(row['pid']) is not None
        try:
            os.killpg(row['pid'], 0)
            probe_denied = False
            return True
        except ProcessLookupError:
            probe_denied = False
            return False
        except PermissionError:
            # EPERM is not evidence that the group disappeared. In particular,
            # wait through permission changes during an orphan's termination.
            probe_denied = True
            return True
    active = alive()
    if row['isolation'] == 'container':
        command = docker_command(row.get('docker_host'))
        name = row['container_name']
        if row.get('launch_id'):
            name = container_object(row.get('docker_host'), name, launch_id=row['launch_id'], daemon_id=row.get('daemon_id'))
            if name is None:
                return _resource_reconciled(store, trial_id, active, reason='container_absent_on_authenticated_daemon')
        if cancel:
            if not remove_container(row.get('docker_host'), name):
                return {'trial_id': trial_id, 'resource_status': 'pending_reconciliation', 'remote_status': 'unknown', 'input_replayed': False}
        inspected = subprocess.run([*command, 'inspect', '--format', '{{.State.Running}}', name], env=docker_environment(), capture_output=True, timeout=5, check=False)
        if inspected.returncode == 0 and inspected.stdout.strip() == b'true': active = True
        elif inspected.returncode != 0 and not docker_missing(inspected):
            return {'trial_id': trial_id, 'resource_status': 'pending_reconciliation', 'remote_status': 'unknown', 'input_replayed': False}
    if active and cancel:
        if not stamp: raise ValueError('Orphan process group cannot be authenticated; operator reconciliation required')
        if row['isolation'] == 'container':
            if not remove_container(row.get('docker_host'), name):
                return {'trial_id': trial_id, 'resource_status': 'pending_reconciliation', 'remote_status': 'unknown', 'input_replayed': False}
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(row['pid']), '/T', '/F'], capture_output=True, timeout=5, check=False)
        else:
            try: os.killpg(row['pid'], signal.SIGTERM)
            except ProcessLookupError: pass
            except PermissionError:
                return _resource_reconciled(store, trial_id, True, reason='process_signal_permission_denied', remote_status='unknown')
            deadline = time.monotonic() + 2
            while alive() and time.monotonic() < deadline: time.sleep(.05)
            if alive():
                try: os.killpg(row['pid'], signal.SIGKILL)
                except ProcessLookupError: pass
                except PermissionError:
                    return _resource_reconciled(store, trial_id, True, reason='process_signal_permission_denied', remote_status='unknown')
        deadline = time.monotonic() + 2
        while alive() and time.monotonic() < deadline: time.sleep(.05)
        active = alive()
    return _resource_reconciled(store, trial_id, active,
        reason='process_probe_permission_denied' if probe_denied else None,
        remote_status='unknown' if probe_denied else None)


def _resource_reconciled(store, trial_id, active, *, reason=None, remote_status=None):
    children = sum(p['body'].get('parent_trial_id') == trial_id for p in store.ledger.permits())
    handle = store.ledger.fact('process_handles', trial_id)
    if not active and not children and handle:
        store.ledger.put('cleanup_confirmations', trial_id, {'trial_id': trial_id, 'host': socket.gethostname(), 'handle_sha256': digest(handle), 'confirmed_at': now(), 'resource_status': 'released'})
    if not active and not children: store.ledger.release_permit(trial_id, confirmed=True)
    result = {'trial_id': trial_id, 'resource_status': 'pending_reconciliation' if active or children else 'released', 'pending_child_resources': children, 'remote_status': remote_status or ('running' if active else 'stopped'), 'reconciled_at': now(), 'original_grade_unchanged': True, 'input_replayed': False}
    if reason:
        result['reason_code'] = reason
    store.ledger.put('reconciliations', trial_id, result)
    return result


class StdioAgent(AgentHTTP):
    def __init__(self, root, project, target, control, *, recorder=None):
        self.root, self.project, self.target, self.control, self.recorder = root, project, target, control, recorder
        self.runner = runner_config(root, target['launch']['runner_ref'])
        self.snapshot, self.request, self.remote_session = None, None, None
        self.caps = dict(target['capabilities'])
        self.dispatched, self.current_request_id, self.last_dispatched_request_id = False, None, None
        self.frames, self.bytes, self.stderr_bytes = queue.Queue(maxsize=100), 0, 0
        self.process, self.workspace = None, None
        self.windows_job = None
        self.windows_tree_confirmed = None
        self.reader_error = None
        self.cleanup_diagnostics = None
        self.stop = threading.Event()
        self.stdin_thread = None
        self.stdin_done = threading.Event()
        self.stdin_done.set()
        self._seq = 0
        self.accepted_request_ids = set()

    def capabilities(self):
        if self.runner['isolation'] == 'container':
            self.control.check()
            remaining = self.control.remaining()
            timeout = min(5, remaining) if remaining is not None else 5
            try:
                ready = subprocess.run([*docker_command(self.runner.get('docker_host')), 'info', '--format', '{"daemon_id":{{json .ID}},"version":{{json .ServerVersion}}}'], env=docker_environment(), capture_output=True, timeout=max(.001, timeout), check=False)
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                raise EvaluationError('runner_unavailable', 'Pinned container runtime is unavailable', 'environment') from exc
            self.control.check()
            if ready.returncode != 0:
                raise EvaluationError('runner_unavailable', 'Pinned container runtime is unavailable', 'environment')
            try:
                identity = loads(ready.stdout)
            except ValueError as exc:
                raise EvaluationError('runner_identity_unavailable', 'Cannot record Docker daemon identity', 'environment') from exc
            if not isinstance(identity, dict) or not isinstance(identity.get('daemon_id'), str) or not identity['daemon_id'] or not identity.get('version'):
                raise EvaluationError('runner_identity_unavailable', 'Cannot record Docker daemon identity', 'environment')
            self.daemon_id = identity['daemon_id']
        return self.caps

    def _launch(self):
        ledger = EvaluationStore(self.root, self.project).ledger
        with ledger.lease('launch:' + self.request['trial_id']) as lost:
            return self._launch_registered(ledger, lost)

    def _launch_registered(self, ledger, lost):
        if self.runner['isolation'] == 'container' and not getattr(self, 'daemon_id', None):
            self.capabilities()
        self.workspace = tempfile.TemporaryDirectory(prefix='iatest-agent-public-')
        directory = Path(self.workspace.name)
        os.chmod(directory, 0o700)
        allowed = {name: value for name, value in os.environ.items() if name in {'PATH', 'LANG', 'LC_ALL', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'TMPDIR'}}
        source = environment_values(self.root)
        for name in self.runner['environment_refs']:
            if name not in source: raise ValueError('Runner environment reference is unavailable')
            allowed[name] = source[name]
            if self.recorder: self.recorder.hidden.append(source[name])
        # JSONL is UTF-8 on every host. Python defaults to the Windows ANSI code
        # page for redirected streams unless explicitly configured per child.
        allowed.update(PYTHONUTF8='1',PYTHONIOENCODING='utf-8')
        # The public working directory never contains oracle, evidence or judge credentials.
        argv = list(self.runner['argv'])
        if self.runner['isolation'] == 'container':
            command = docker_command(self.runner.get('docker_host'))
            self.container_name = 'iatest-eval-' + uuid.uuid4().hex[:20]
            env_args = [part for name in sorted(set(self.runner['environment_refs']) | {'PYTHONUTF8','PYTHONIOENCODING'}) for part in ('-e', name)]
            argv = [*command, 'run', '--rm', '--name', self.container_name, '-i', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--pids-limit=64', '--memory=512m', '--cpus=1', '--network=' + self.runner['network'], '--tmpfs=/tmp:rw,noexec,nosuid,size=64m', '-v', str(directory) + ':/workspace:rw', '-w', '/workspace', *env_args, self.runner['image'], *argv]
        trial_id = self.request['trial_id']
        if ledger.fact('launch_intents', trial_id) or ledger.get('launch_intents', trial_id):
            raise ValueError('Runner launch already recorded; reconcile it instead of replaying input')
        launch_id = uuid.uuid4().hex
        self.launch_id = launch_id
        intent = {'schema_version': 1, 'trial_id': trial_id, 'launch_id': launch_id, 'phase': 'prepared', 'host': socket.gethostname(), 'runner_sha256': digest(self.runner), 'isolation': self.runner['isolation'], 'container_name': getattr(self, 'container_name', None), 'docker_host': self.runner.get('docker_host'), 'daemon_id': getattr(self, 'daemon_id', None), 'prepared_at': now(), 'activation_deadline': time.time() + LAUNCH_GRACE_SECONDS}
        ledger.put('launch_intents', trial_id, intent)
        if self.runner['isolation'] == 'container':
            position = argv.index('--name')
            argv[position:position] = ['--label', 'io.iatest.trial_id=' + trial_id, '--label', 'io.iatest.launch_id=' + launch_id, '--label', 'io.iatest.runner_sha256=' + digest(self.runner)]
        guarded = [sys.executable, '-S', str(Path(__file__).with_name('launch_guard.py')), str(intent['activation_deadline']), launch_id, *argv]
        try:
            self.control.check()
            if lost.is_set(): raise EvaluationError('runner_lease_lost', 'Runner launch ownership lost', 'harness')
            if os.name == 'nt':
                from iatest.evaluation.windows_job import WindowsJob
                self.windows_job = WindowsJob.create(launch_id)
                self.windows_tree_confirmed = False
            self.process = subprocess.Popen(guarded, cwd=directory, env=allowed, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, start_new_session=os.name != 'nt', creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
            if self.windows_job: self.windows_job.assign(self.process)
            stamp = process_stamp(self.process.pid)
            if not stamp:
                raise EvaluationError('runner_identity_unavailable', 'Cannot record process start identity', 'environment')
            handle = {**{key: intent[key] for key in ('schema_version', 'trial_id', 'launch_id', 'host', 'runner_sha256', 'isolation', 'container_name', 'docker_host', 'daemon_id')}, 'pid': self.process.pid, 'start_stamp': stamp, 'started_at': now()}
            if self.windows_job: handle.update(platform='win32',windows_job_name=self.windows_job.name)
            ledger.put('process_handles', trial_id, handle)
            ledger.put('launch_intents', trial_id, {**intent, 'phase': 'committed', 'handle_sha256': digest(handle)})
            self.control.check()
            if lost.is_set(): raise EvaluationError('runner_lease_lost', 'Runner launch ownership lost', 'harness')
            self.process.stdin.write((launch_id + '\n').encode('ascii')); self.process.stdin.flush()
        except BaseException:
            self._terminate()
            raise
        self.stdout_thread = threading.Thread(target=self._read, daemon=True)
        self.stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self.stdout_thread.start(); self.stderr_thread.start()

    def _read(self):
        try:
            while not self.stop.is_set():
                line = self.process.stdout.readline(262145)
                if not line: break
                self.bytes += len(line)
                if len(line) > 262144 or not line.endswith(b'\n') or self.bytes > 2097152:
                    raise ValueError('Runner stdout framing/output budget exceeded')
                frame = loads(line)
                if not isinstance(frame, dict) or frame.get('type') not in {'result', 'event', 'tool.request'}:
                    raise ValueError('Runner stdout contains non-protocol content')
                while not self.stop.is_set():
                    try: self.frames.put(frame, timeout=.1); break
                    except queue.Full: continue
        except Exception as exc:
            self.reader_error = str(exc)
        finally:
            self.stop.set()

    def _read_stderr(self):
        # Count and discard target diagnostics; reasoning and credentials are not persisted.
        while not self.stop.is_set():
            raw = self.process.stderr.read(4096)
            if not raw: break
            self.stderr_bytes += len(raw)
            if self.stderr_bytes > 65536:
                self.reader_error = 'Runner stderr budget exceeded'; self.stop.set(); break

    def _write(self, raw, control):
        if not self.stdin_done.is_set():
            raise EvaluationError('dispatch_unknown', 'Previous runner input is still pending', 'harness')
        control.check()
        finished, errors = threading.Event(), []
        self.stdin_done = finished

        def write():
            try:
                pending = memoryview(raw)
                while pending:
                    control.check()
                    count = self.process.stdin.write(pending)
                    if not count:
                        raise BrokenPipeError('Runner input pipe accepted no bytes')
                    pending = pending[count:]
                self.process.stdin.flush()
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()

        self.stdin_thread = threading.Thread(target=write, daemon=True)
        self.stdin_thread.start()
        while not finished.wait(.05):
            control.check()
            if self.reader_error:
                raise EvaluationError('protocol_error', self.reader_error)
        control.check()
        if errors:
            raise errors[0]

    def _send(self, frame):
        raw = canonical(frame) + b'\n'
        if len(raw) > 1048576: raise ValueError('Runner request budget exceeded')
        self.control.request()
        if frame['type'] in {'run', 'message'}:
            self.submission_state = 'dispatching'
            if callback := getattr(self, 'on_submission', None): callback()
        try:
            self._write(raw, self.control)
        except OSError as exc:
            # A target can emit malformed output and exit before stdin is
            # written. Windows can report EINVAL instead of BrokenPipeError.
            # Preserve the observed protocol failure across either result.
            if self.stdout_thread:
                self.stdout_thread.join(timeout=.1)
            if self.reader_error:
                raise EvaluationError('protocol_error', self.reader_error) from exc
            raise EvaluationError('dispatch_unknown', f'Runner input delivery could not be confirmed (errno={exc.errno})', 'harness') from exc

    def start(self, request):
        self.request = request
        self.current_request_id = request['request_id']
        self.accepted_request_ids.add(self.current_request_id)
        self._launch()
        self._send({'type': 'run', 'request': request})
        self.dispatched = True
        return self.observe()

    def _tool(self, frame):
        if set(frame) != {'type', 'call_id', 'tool', 'arguments'}:
            raise ValueError('Invalid bridged tool request')
        # A JSONL target receives only public Gateway capability credentials.
        import httpx
        tools = self.request.get('tools')
        if not tools: raise ValueError('No controlled tools granted')
        from iatest.evaluation.adapters import path_segment
        url = tools['gateway_url'] + '/' + path_segment(frame['tool'])
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            response = client.post(url, headers={'Authorization': 'Bearer ' + tools['access_token']}, json={'call_id': frame['call_id'], 'arguments': frame['arguments']})
            if len(response.content) > 1048576: raise ValueError('Gateway result quota exceeded')
            body = loads(response.content)
        self._send({'type': 'tool.result', 'call_id': frame['call_id'], 'result': body})

    def observe(self):
        while True:
            self.control.check()
            try: frame = self.frames.get(timeout=.05)
            except queue.Empty:
                if self.reader_error: raise EvaluationError('protocol_error', self.reader_error)
                if self.stop.is_set(): raise EvaluationError('target_process_exited', 'Runner exited without a terminal frame')
                continue
            if frame['type'] == 'result':
                if set(frame) != {'type', 'snapshot'}: raise ValueError('Invalid result frame')
                return self.accept(frame['snapshot'])
            if frame['type'] == 'tool.request': self._tool(frame)
            elif frame['type'] == 'event' and self.recorder:
                event = frame.get('event', {})
                self._seq += 1
                self.record_remote_event({'seq': self._seq, 'type': event.get('type', event.get('kind', 'unknown')), 'payload': event.get('payload', event)})

    def send_message(self, message):
        from iatest.evaluation.runtime_contracts import validate_runtime
        validate_runtime('message_request',message)
        if not self.snapshot or message['input_request_id'] != self.snapshot['input_request']['id']:
            raise ValueError('Runner message correlation differs')
        self.current_request_id = message['request_id']; self.accepted_request_ids.add(self.current_request_id)
        self._send({'type': 'message', 'message': message})
        return self.observe()

    def cancel(self):
        if self.has_stopped(): return True
        if self.process is None: return True
        if not self.stdin_done.is_set(): return self._terminate()
        try:
            self._write(canonical({'type': 'cancel'}) + b'\n', RunControl(timeout_seconds=1))
        except (OSError, ValueError, RunCancelled, EvaluationError): pass
        if not self.stdin_done.is_set(): return self._terminate()
        deadline = time.monotonic() + 2
        while self.process.poll() is None and time.monotonic() < deadline: time.sleep(.02)
        return self._terminate()

    def _terminate(self):
        self.cleanup_diagnostics = None
        if self.process is None:
            if self.windows_job:
                self.windows_job.close(); self.windows_job = None
                self.windows_tree_confirmed = True
            return True
        container_stopped = True
        if self.runner['isolation'] == 'container' and getattr(self, 'container_name', None):
            try:
                # A stopped Docker client does not establish that the container stopped.
                container_stopped = remove_container(self.runner.get('docker_host'), self.container_name, launch_id=getattr(self, 'launch_id', None), daemon_id=getattr(self, 'daemon_id', None))
            except (OSError, ValueError, subprocess.TimeoutExpired, TypeError): container_stopped = False
        phase = 'terminate'
        try:
            if self.runner['isolation'] == 'container' and container_stopped:
                # The daemon has stopped the workload. Let its attach client
                # observe that terminal state and reap it before signalling;
                # macOS can reject signals during the client's exit handoff.
                try: self.process.wait(timeout=1)
                except subprocess.TimeoutExpired: pass
            if os.name == 'nt':
                if self.windows_job is None and self.windows_tree_confirmed is False:
                    from iatest.evaluation.windows_job import WindowsJob, job_name
                    self.windows_job = WindowsJob.open(job_name(self.launch_id),self.launch_id,cancel=True)
                    if self.windows_job is None: self.windows_tree_confirmed = True
                if self.windows_job:
                    try:
                        if not self.windows_job.terminate(): return False
                        self.windows_tree_confirmed = True
                    finally:
                        self.windows_job.close(); self.windows_job = None
                if self.process.poll() is None:
                    subprocess.run(['taskkill', '/PID', str(self.process.pid), '/T', '/F'], capture_output=True, timeout=5, check=False)
            else:
                def signal_group(number):
                    deadline = time.monotonic()+.5
                    while True:
                        try: os.killpg(self.process.pid, number); return
                        except ProcessLookupError: return
                        except PermissionError:
                            self.process.poll()
                            if time.monotonic() >= deadline: raise
                            time.sleep(.01)
                self.process.poll()
                signal_group(signal.SIGTERM)
                phase = 'term_group_probe'
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    self.process.poll()
                    try: os.killpg(self.process.pid, 0)
                    except ProcessLookupError: break
                    except PermissionError as exc:
                        # Darwin can reject even a zero-signal probe briefly
                        # during exit handoff. This remains unknown until the
                        # same bounded deadline observes the group retiring.
                        self.cleanup_diagnostics = {'phase':phase,'error_type':type(exc).__name__,'errno':exc.errno}
                    time.sleep(.02)
                # The leader can exit before a descendant ignoring SIGTERM.
                phase = 'kill_group'
                signal_group(signal.SIGKILL)
            phase = 'reap_process'
            self.process.wait(timeout=3)
            if os.name != 'nt':
                # Darwin may briefly retain the reaped client's process-group
                # entry. Wait for the kernel to retire it; a surviving child
                # still keeps this bounded check false.
                phase = 'retirement_group_probe'
                deadline = time.monotonic() + .5
                while True:
                    try: os.killpg(self.process.pid, 0)
                    except ProcessLookupError: break
                    except PermissionError as exc:
                        self.cleanup_diagnostics = {'phase':phase,'error_type':type(exc).__name__,'errno':exc.errno}
                    if time.monotonic() >= deadline:
                        self.cleanup_diagnostics = self.cleanup_diagnostics or {'phase':phase,'error_type':'group_still_observed'}
                        return False
                    time.sleep(.01)
            if container_stopped: self.cleanup_diagnostics = None
            return container_stopped
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.cleanup_diagnostics = {'phase':phase,'error_type':type(exc).__name__,'errno':getattr(exc,'errno',None)}
            return False

    def cleanup_session(self):
        if not self._terminate(): raise EvaluationError('cleanup_failed', 'Runner process tree remains active', 'harness')

    def close(self):
        stopped = self._terminate(); self.stop.set()
        if self.process:
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                if stream: stream.close()
        for worker in (self.stdin_thread, getattr(self, 'stdout_thread', None), getattr(self, 'stderr_thread', None)):
            if worker: worker.join(timeout=1)
        if self.workspace and (self.process is None or self.process.poll() is not None):
            deadline = time.monotonic()+2
            while True:
                try:
                    self.workspace.cleanup()
                    break
                except OSError as exc:
                    # Windows can briefly retain an exited guard's empty cwd.
                    # Retry sharing violations only, after process-tree cleanup.
                    if not (stopped and os.name == 'nt' and getattr(exc,'winerror',None) == 32 and time.monotonic() < deadline):
                        self.cleanup_diagnostics = {'phase':'workspace_retirement','error_type':type(exc).__name__,'errno':exc.errno}
                        stopped = False
                        break
                    time.sleep(.05)
        if stopped and self.process is not None and self.request:
            try:
                ledger = EvaluationStore(self.root, self.project).ledger
                handle = ledger.fact('process_handles', self.request['trial_id'])
                if handle and handle.get('launch_id') == getattr(self, 'launch_id', None) and handle.get('pid') == self.process.pid:
                    ledger.put('cleanup_confirmations', self.request['trial_id'], {'trial_id': self.request['trial_id'], 'host': socket.gethostname(), 'handle_sha256': digest(handle), 'confirmed_at': now(), 'resource_status': 'released'})
            except Exception as exc:
                self.cleanup_diagnostics = {'phase':'cleanup_confirmation','error_type':type(exc).__name__}
                stopped = False
        if not stopped and self.recorder:
            self.recorder.emit('process.cleanup_unconfirmed','framework_observed',
                               self.cleanup_diagnostics or {'phase':'close','error_type':'unconfirmed'})
        return stopped
