"""Administrator-enrolled origins and credential references, separate by purpose."""
from __future__ import annotations

from pathlib import Path
import re

from iatest.ai.connections import endpoint_origin
from iatest.core.env import environment_values
from iatest.core.locking import workspace_config_lock
from iatest.engines.store import identifier
from iatest.evaluation.storage import inside, read_json, write_json


def enroll(root: Path, name: str, origin: str, credential_env="", *, purpose="agent_target", allow_http=False):
    identifier(name)
    if purpose not in {"agent_target", "research_search"}:
        raise ValueError("Unsupported evaluation connection purpose")
    normalized = endpoint_origin(origin, allow_http=allow_http)
    if credential_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", credential_env):
        raise ValueError("Use an environment variable reference")
    path = inside(root / ".iatest/eval-connections.json", root)
    with workspace_config_lock(root):
        value = read_json(path) if path.exists() else {"schema_version": 1, "connections": {}}
        row = {"id": name, "origin": normalized, "credential_env": credential_env, "purpose": purpose}
        if name in value["connections"] and value["connections"][name] != row:
            raise ValueError("Existing connection binding differs; enroll a new connection ID")
        value["connections"][name] = row
        write_json(path, value)
    return row


def resolve(root: Path, name: str, url: str, *, purpose="agent_target"):
    path = inside(root / ".iatest/eval-connections.json", root)
    data = read_json(path) if path.exists() else {"connections": {}}
    row = data["connections"].get(name)
    if not row or row["purpose"] != purpose or row["origin"] != endpoint_origin(url, allow_http=True):
        raise PermissionError("Agent origin, credential and purpose are not enrolled")
    key = row["credential_env"]
    credential = environment_values(root).get(key) if key else ""
    if key and not credential:
        raise ValueError("Enrolled credential reference is unavailable in the source workspace")
    return ({"Authorization": "Bearer " + credential} if credential else {}), credential
