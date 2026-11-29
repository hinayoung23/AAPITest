"""Smoke-test an installed base wheel outside the source checkout (no extras)."""

from __future__ import annotations

import importlib.metadata
import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path


def run_cli(arguments, root):
    completed = subprocess.run(
        arguments, cwd=root, capture_output=True, timeout=30,
        encoding="utf-8", errors="replace",
    )
    if completed.returncode:
        raise RuntimeError(
            f"Installed CLI exited {completed.returncode}: "
            + (completed.stdout + completed.stderr)[-5000:]
        )
    return completed


def main():
    import iatest
    from iatest.application.testing_service import execute_test_plan
    from iatest.core.config import init_project, load_config, save_config

    package = Path(iatest.__file__).resolve()
    checkout = Path(__file__).resolve().parents[1]
    if package.is_relative_to(checkout / "iatest"):
        raise RuntimeError(
            "Use a clean environment with the built wheel, outside the checkout"
        )
    command = Path(sys.executable).parent / (
        "iatest.exe" if os.name == "nt" else "iatest"
    )
    checks = {}
    assert importlib.metadata.version("iatest-framework") == iatest.__version__
    checks["package_version_matches_metadata"] = True
    for source in package.parent.rglob("*"):
        if source.is_file() and source.suffix in {".py", ".md", ".yaml", ".json", ".html", ".js", ".css", ".java", ".swift", ".m", ".h", ".ps1", ".xml", ".pbxproj", ".xcscheme"}:
            if "tempbox" in source.name.lower() or "tempbox" in source.read_text(encoding="utf-8").lower():
                raise RuntimeError("Installed runtime contains a local debug-project binding: " + str(source))
    checks["no_debug_project_bindings"] = True
    with tempfile.TemporaryDirectory(prefix="iatest-installed-smoke-") as temporary:
        root = Path(temporary)
        run_cli([str(command), "--help"], root)
        run_cli(
            [str(command), "init", "--project", "installed"],
            root,
        )
        checks["installed_cli"] = True
        run_cli([str(command), "eval", "--help"], root)
        run_cli([str(command), "eval", "init", "--project", "installed", "--offline"], root)
        from iatest.evaluation.storage import EvaluationStore
        from iatest.evaluation.templates import template_download
        assert len(EvaluationStore(root, "installed").list("target")) >= 5
        assert template_download("table")[0].startswith(b"\xef\xbb\xbf")
        assert json.loads(template_download("target", "stdio")[0])["adapter"] == "stdio"
        checks["packaged_evaluation_cli_seeds_and_templates"] = True
        prepared = run_cli(
            [str(command), "test", "wayland-setup", "--output", str(root / "wayland")],
            root,
        )
        helper = json.loads(prepared.stdout)
        adapter = Path(helper["directory"])
        assert not helper["enabled"]
        assert (
            json.loads((adapter / "metadata.json").read_text())["uuid"]
            == helper["uuid"]
        )
        assert "dev.iatest.Wayland" in (adapter / "extension.js").read_text()
        checks["packaged_wayland_adapter_prepared_without_activation"] = True
        init_project(root, "installed")
        config = load_config(root)
        config["sandbox"]["mode"] = "process"
        save_config(root, config)
        result = execute_test_plan(
            root,
            "installed",
            {
                "id": "installed-data",
                "kind": "data",
                "spec": {
                    "records": [{"id": 1}, {"id": 2}],
                    "checks": [{"id": "unique", "rule": "unique", "path": "$.id"}],
                },
            },
        )
        assert result["verdict"] == "passed", result
        checks["installed_process_worker"] = True
        from iatest.engines.store import EngineStore
        from iatest.mobile.store import MobileStore

        store = EngineStore(root, "installed")
        saved_plan = {
            "id": "saved-data", "kind": "data",
            "spec": {"records": [{"id": 1}], "checks": [{"id": "unique", "rule": "unique", "path": "$.id"}]},
        }
        store.save_plan(saved_plan)
        store.save_artifact("security_library", {"rules": []}, artifact_id="rules")
        MobileStore(root, "installed").save_profile({
            "id": "phone", "platform": "android", "device_id": "test-device", "app_id": "com.example.app",
        })
        assets = root / "projects/installed/assets"
        assert json.loads((assets / "data/plans/saved-data.json").read_text())["spec"] == saved_plan["spec"]
        assert (assets / "security/rules/rules.json").is_file()
        assert (assets / "android/profiles/phone.json").is_file()
        for suffix in ("", "-wal", "-shm"):
            Path(str(store.path) + suffix).unlink(missing_ok=True)
        assert store.get_plan("saved-data")["spec"] == saved_plan["spec"]
        checks["project_files_and_rebuilt_asset_index"] = True
        assert not {"psycopg", "pymysql", "sqlglot", "pypinyin", "ragas", "deepeval"}.intersection(
            sys.modules
        )
        checks["optional_dependencies_lazy"] = True
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        logs = tempfile.TemporaryFile()
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-m",
                "iatest",
                "web",
                "--project",
                "installed",
                "--port",
                str(port),
            ],
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=logs,
            stderr=subprocess.STDOUT,
        )
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            base = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 45
            while True:
                try:
                    logs.seek(0)
                    output = logs.read().decode("utf-8", "replace")
                    authorization = re.search(r"/session\?token=([A-Za-z0-9_-]+)", output)
                    if authorization:
                        with opener.open(base + authorization.group(0), timeout=10) as response:
                            assert response.status == 200
                    with opener.open(base, timeout=10) as response:
                        assert response.status == 200
                        break
                except (urllib.error.URLError, TimeoutError):
                    if process.poll() is not None or time.monotonic() >= deadline:
                        logs.seek(0, os.SEEK_END)
                        logs.seek(max(0, logs.tell() - 5000))
                        raise RuntimeError(
                            "Installed Web console failed to start: "
                            + logs.read().decode("utf-8", "replace")
                        )
                    time.sleep(0.1)
            for path in (
                "/testing?project=installed&tab=capabilities",
                "/mobile?project=installed",
                "/assets?project=installed",
                "/results?project=installed",
                "/evaluation?project=installed&view=assets&mode=import",
                "/evaluation?project=installed&view=assets&mode=table-import",
                "/evaluation-template?project=installed&kind=target",
                "/evaluation-template?project=installed&kind=table",
                "/testing?project=installed&group=interaction",
                "/static/app.css",
                "/static/app.js",
                "/static/site.css",
                "/static/site.js",
            ):
                with opener.open(base + path, timeout=10) as response:
                    assert response.status == 200 and response.read(), path
            checks["installed_web_templates_and_assets"] = True
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            checks["owned_web_process_stopped"] = process.poll() is not None
            logs.close()
    print(
        json.dumps(
            {
                "passed": all(checks.values()),
                "version": importlib.metadata.version("iatest-framework"),
                "checks": checks,
            }
        )
    )


if __name__ == "__main__":
    main()
