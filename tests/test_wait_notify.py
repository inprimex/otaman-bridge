"""wait_notify — session-watchdog 2.1/2.2, run as the hook runs it.

Each test starts the helper as a subprocess with a hook event on stdin and,
where a bridge is needed, a real local daemon with the null transport.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from otaman_bridge import afk
from otaman_bridge.daemon import BridgeDaemon
from otaman_bridge.transports.null import NullTransport

REPO_ROOT = Path(__file__).parent.parent
ACCOUNT = "waittest"
SECRET = "rm -rf /very/secret/path"


@pytest.fixture
def program(tmp_path):
    root = tmp_path / "meta"
    (root / ".otaman").mkdir(parents=True)
    (root / ".agents").mkdir()
    (root / "platform.yaml").write_text(
        "project: smoke\nversion: '1.0'\nrepos: []\n", encoding="utf-8"
    )
    _set_afk_on(root)
    return root


def _set_afk_on(root: Path) -> None:
    afk.write_afk(
        root,
        afk.AfkState(enabled_at=datetime.now(timezone.utc), expires_at=None, source="manual"),
    )


def _endpoint(root: Path) -> Path:
    return root / "bridge" / f"bridge-{ACCOUNT}.endpoint"


def _env(root: Path, agent: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OTAMAN_", "MAESTRO_"))}
    env.pop("CLAUDE_CONFIG_DIR", None)
    env.update(
        HOME=str(root),
        USERPROFILE=str(root),
        OTAMAN_TEST_MODE="1",
        OTAMAN_AGENT=agent,
        OTAMAN_ACTIVE_ACCOUNT=ACCOUNT,
        OTAMAN_BRIDGE_DIR=str(root / "bridge"),
        NO_PROXY="127.0.0.1",
        PYTHONPATH=os.pathsep.join(
            [str(REPO_ROOT / "src"), str(REPO_ROOT.parent / "otaman-core" / "src")]
        ),
    )
    return env


# Reading the state takes a while, so that runs started together really overlap
# between "was it sent?" and "mark it sent". Without this they rarely do.
_SLOW_STATE = """
import sys, time
from otaman_bridge import wait_notify as w
read = w._load_state
w._load_state = lambda path: (read(path), time.sleep(0.15))[0]
sys.exit(w.main())
"""


def _start(root: Path, event, *, agent: str = "core-agent", slow: bool = False):
    proc = subprocess.Popen(
        [sys.executable, *(["-c", _SLOW_STATE] if slow else ["-m", "otaman_bridge.wait_notify"])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=root,
        env=_env(root, agent),
    )
    data = event if isinstance(event, bytes) else json.dumps(event).encode("utf-8")
    proc.stdin.write(data)
    proc.stdin.close()
    proc.stdin = None
    return proc


def _run(root: Path, event, **kwargs) -> str:
    proc = _start(root, event, **kwargs)
    out, err = proc.communicate(timeout=20)
    assert proc.returncode == 0, err
    assert out == b""
    return err.decode("utf-8", "replace")


def _permission(session="s1", prompt="p1", kind="permission_prompt") -> dict:
    return {
        "hook_event_name": "Notification",
        "session_id": session,
        "prompt_id": prompt,
        "notification_type": kind,
        "message": f"Claude needs your permission to run {SECRET}",
        "title": SECRET,
    }


def _failure_event(error="rate_limit", session="s1", prompt="p1") -> dict:
    return {
        "hook_event_name": "StopFailure",
        "session_id": session,
        "prompt_id": prompt,
        "error": error,
        "error_details": SECRET,
        "last_assistant_message": SECRET,
    }


def _record(root: Path) -> dict | None:
    path = root / ".otaman" / "wait-notify-failure.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class _BrokenTransport(NullTransport):
    async def send_info(self, msg):
        raise ConnectionError(f"https://api.example.invalid/bot{SECRET}")


@pytest.fixture
def start_bridge(program):
    daemons = []

    def start(transport=None):
        transport = transport or NullTransport(allowlist={"*"})
        daemon = BridgeDaemon(
            account=ACCOUNT, transport=transport, endpoint_file=_endpoint(program)
        )
        daemon.start()
        daemons.append(daemon)
        return daemon, transport

    yield start
    for daemon in daemons:
        daemon.stop()


@pytest.fixture
def bridge(start_bridge):
    return start_bridge()[1]


class TestMessage:
    @pytest.mark.parametrize(
        "kind,awaited",
        [
            ("permission_prompt", "permission"),
            ("elicitation_dialog", "form"),
            ("elicitation_url_dialog", "form"),
            ("agent_needs_input", "answer"),
        ],
    )
    def test_names_program_agent_and_wait_only(self, program, bridge, kind, awaited):
        _run(program, _permission(kind=kind))
        (info,) = bridge.sent_infos
        assert info.project == "smoke"
        assert info.source_agent == "core-agent"
        for part in ("smoke", "core-agent", awaited):
            assert part in info.body
        assert SECRET not in json.dumps(info.to_dict())

    @pytest.mark.parametrize(
        "error,awaited",
        [
            ("rate_limit", "usage limit"),
            ("authentication_failed", "sign-in"),
            ("billing_error", "billing"),
            ("server_error", "server error"),
        ],
    )
    def test_stop_failure(self, program, bridge, error, awaited):
        _run(program, _failure_event(error))
        (info,) = bridge.sent_infos
        assert awaited in info.body
        assert "core-agent" in info.body
        assert SECRET not in json.dumps(info.to_dict())

    @pytest.mark.parametrize(
        "event",
        [
            _permission(kind="idle_prompt"),
            _permission(kind="auth_success"),
            _failure_event("max_output_tokens"),
            _failure_event("unknown"),
            {"hook_event_name": "Stop", "session_id": "s1"},
            ["not", "an", "object"],
            b"not json",
            b"",
        ],
    )
    def test_everything_else_is_ignored(self, program, bridge, event):
        _run(program, event)
        assert bridge.sent_infos == []
        assert _record(program) is None

    def test_nothing_with_afk_off(self, program, bridge):
        afk.clear_afk(program)
        _run(program, _permission())
        assert bridge.sent_infos == []

    def test_human_console_session_is_skipped(self, program, bridge):
        _run(program, _permission(), agent="human")
        assert bridge.sent_infos == []


def _age_state(root: Path, seconds: float) -> None:
    """Move every remembered message into the past, instead of sleeping."""
    state_file = root / ".otaman" / "wait-notify.state"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    aged = {k: ts - seconds for k, ts in state.items()}
    state_file.write_text(json.dumps(aged), encoding="utf-8")


class TestOneMessage:
    def test_second_dialog_of_the_same_turn_gets_its_own_message(self, program, bridge):
        """prompt_id names the user's turn, so it repeats across dialogs."""
        _run(program, _permission(prompt="same-turn"))
        _age_state(program, 6)
        _run(program, _permission(prompt="same-turn"))
        assert len(bridge.sent_infos) == 2

    def test_guard_holds_back_an_immediate_repeat(self, program, bridge):
        """A hook registered twice runs twice for one dialog, whatever the prompt_id."""
        _run(program, _permission(prompt="p1"))
        _run(program, _permission(prompt="p2"))
        assert len(bridge.sent_infos) == 1

    def test_guard_is_per_session_and_kind(self, program, bridge):
        for event in (
            _permission(),
            _permission(session="s2"),
            _permission(kind="elicitation_dialog"),
        ):
            _run(program, event)
        assert len(bridge.sent_infos) == 3

    def test_same_error_once_an_hour(self, program, bridge):
        _run(program, _failure_event(prompt="p1"))
        _run(program, _failure_event(prompt="p2"))
        assert len(bridge.sent_infos) == 1
        _run(program, _failure_event("server_error"))
        assert len(bridge.sent_infos) == 2

        _age_state(program, 3601)
        _run(program, _failure_event(prompt="p3"))
        assert len(bridge.sent_infos) == 3

    def test_simultaneous_runs_send_once(self, program, bridge):
        procs = [_start(program, _permission(), slow=True) for _ in range(4)]
        for proc in procs:
            _, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, err
        assert len(bridge.sent_infos) == 1

    def test_simultaneous_sessions_all_send(self, program, bridge):
        procs = [_start(program, _permission(session=f"s{i}"), slow=True) for i in range(4)]
        for proc in procs:
            _, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, err
        assert len(bridge.sent_infos) == 4
        assert _record(program) is None


class TestFailedDelivery:
    def test_no_bridge_is_recorded_then_cleared(self, program, start_bridge):
        _run(program, _permission())
        record = _record(program)
        assert "no bridge" in record["reason"]
        assert record["agent"] == "core-agent"
        assert datetime.fromisoformat(record["failed_at"]).tzinfo

        _, transport = start_bridge()
        _run(program, _permission())  # at once: nothing had been delivered
        assert len(transport.sent_infos) == 1
        assert _record(program) is None

    def test_dead_bridge(self, program):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        _endpoint(program).parent.mkdir()
        _endpoint(program).write_text(json.dumps({"port": port, "token": "t"}), encoding="utf-8")
        _run(program, _permission())
        assert "cannot reach the bridge" in _record(program)["reason"]

    def test_bridge_returns_an_error(self, program, start_bridge):
        daemon, transport = start_bridge()
        _endpoint(program).write_text(
            json.dumps({"port": daemon.port, "token": "wrong"}), encoding="utf-8"
        )
        _run(program, _permission())
        assert "HTTP 401" in _record(program)["reason"]
        assert transport.sent_infos == []

    def test_messenger_error_is_recorded_without_its_text(self, program, start_bridge):
        start_bridge(_BrokenTransport(allowlist={"*"}))
        err = _run(program, _permission())
        reason = _record(program)["reason"]
        assert "HTTP 502" in reason and "ConnectionError" in reason
        assert SECRET not in reason + err

    def test_silent_bridge_returns_within_seconds(self, program):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            _endpoint(program).parent.mkdir()
            _endpoint(program).write_text(
                json.dumps({"port": sock.getsockname()[1], "token": "t"}), encoding="utf-8"
            )
            started = time.monotonic()
            _run(program, _permission())
            assert time.monotonic() - started < 8
        assert "in time" in _record(program)["reason"]


def test_notify_without_the_header_stays_fire_and_forget(start_bridge):
    """stop_notify, ping and afk keep the 202 answer even if the messenger fails."""
    from otaman_bridge.notify_lookup import _post_payload

    daemon, _ = start_bridge(_BrokenTransport(allowlist={"*"}))
    status = _post_payload(
        port=daemon.port,
        token=daemon.token,
        payload={"account": ACCOUNT, "project": "p", "severity": "info", "title": "t"},
        timeout=5,
    )
    assert status == 202


class _SlowTransport(NullTransport):
    async def send_info(self, msg):
        self.sent_infos.append(msg)
        await asyncio.sleep(30)


def test_unconfirmed_message_is_recorded_and_not_sent_again(program, start_bridge):
    """It may still arrive, so the same error must not be sent again."""
    _, transport = start_bridge(_SlowTransport(allowlist={"*"}))
    _run(program, _failure_event())
    assert "HTTP 504" in _record(program)["reason"]
    _run(program, _failure_event())
    assert len(transport.sent_infos) == 1
