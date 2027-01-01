"""Program, agent and bridge-endpoint lookup shared by the hook helpers.

Used by :mod:`otaman_bridge.stop_notify` and :mod:`otaman_bridge.wait_notify`
so both reach the same daemon and name the same program and agent.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

# legacy: find_maestro_root renamed find_otaman_root at otaman-core 1.0
from otaman_core._resolve import (  # noqa: E402
    active_routing_env,
    read_expected_account,
)


def _derive_account(project_root: Path) -> str | None:
    env_account = active_routing_env()
    if env_account:
        return env_account
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if config_dir:
        base = os.path.basename(config_dir.rstrip("/\\"))
        if base.startswith(".claude-"):
            return base[len(".claude-") :]
        if base in ("", ".claude"):
            return "default"
    marker_account = read_expected_account(project_root)
    if marker_account:
        return marker_account
    return None


def _endpoint_file(account: str) -> Path:
    from otaman_bridge.daemon import endpoint_path  # noqa: PLC0415

    return endpoint_path(account)  # respects OTAMAN_BRIDGE_DIR / MAESTRO_BRIDGE_DIR


def _read_endpoint(account: str) -> tuple[int, str] | None:
    path = _endpoint_file(account)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        port = int(data.get("port") or 0)
        token = str(data.get("token") or "")
        if port > 0 and token:
            return port, token
    except (OSError, ValueError):
        return None
    return None


def _session_project(project_root: Path) -> str:
    platform_yaml = project_root / "platform.yaml"
    if not platform_yaml.is_file():
        return project_root.name
    try:
        text = platform_yaml.read_text(encoding="utf-8")
    except OSError:
        return project_root.name
    for line in text.splitlines():
        if line.startswith("project:"):
            _, _, value = line.partition(":")
            value = value.strip().strip("'").strip('"')
            if value:
                return value
    return project_root.name


def _current_agent(project_root: Path) -> str:
    """Resolve the acting agent's display identity (team-mode B1).

    The ``.agents/current-agent`` marker is retired (Roman's B1 amendment); this
    delegates to the shared core resolver — cwd-ownership authoritative over
    ``OTAMAN_AGENT``. Returns "" when unresolved. Degrades to "" if a lagging
    pinned core lacks the resolver.
    """
    try:
        from otaman_core.identity import resolve_agent_identity  # noqa: PLC0415
    except ImportError:
        return ""
    return resolve_agent_identity(project_root=project_root) or ""


def _post_payload(
    *,
    port: int,
    token: str,
    payload: dict,
    timeout: float,
    headers: dict[str, str] | None = None,
) -> int:
    """POST ``payload`` to the daemon's /notify; return the HTTP status. Raises on failure."""
    url = f"http://127.0.0.1:{port}/notify"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {token}")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read()
        return resp.status
