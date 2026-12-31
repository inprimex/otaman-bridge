"""Hook helper — tell an absent human that an agent has stopped and waits.

Run by a plugin hook with the hook's JSON on stdin, the same way as
:mod:`otaman_bridge.stop_notify`::

    python -m otaman_bridge.wait_notify

It reacts to ``Notification`` events that need a human and to ``StopFailure``
events for account and service errors; everything else is ignored. A message
is sent only with AFK on. It names the program, the agent and the kind of wait,
and never carries the command, the question or any other text from the event.

**One message** per ``session_id`` + ``prompt_id`` + kind of wait; the same
error at most once an hour per session. State lives in
``<program>/.otaman/wait-notify.state`` behind a file lock, so sessions that
run the helper at the same moment do not send twice.

**Failed delivery** is recorded in ``<program>/.otaman/wait-notify-failure.json``
(``failed_at``, ``reason``, ``agent``, ``waiting_for``) and removed by the next
successful delivery.

**Fail-safe contract**: always exits 0 and returns within a few seconds.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
import urllib.error
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

# legacy: find_maestro_root renamed find_otaman_root at otaman-core 1.0
from otaman_core._resolve import find_maestro_root  # noqa: E402

from otaman_bridge.afk import read_afk  # noqa: E402
from otaman_bridge.notify_lookup import (  # noqa: E402
    _current_agent,
    _derive_account,
    _post_payload,
    _read_endpoint,
    _session_project,
)

# Notification.notification_type → what the human is asked for. A question with
# options arrives as ``permission_prompt``, so that wording covers both.
NOTIFICATION_WAITS = {
    "permission_prompt": "a permission or an answer",
    "elicitation_dialog": "a form",
    "elicitation_url_dialog": "a form",
    "agent_needs_input": "an answer",
}
# StopFailure.error → the kind of error.
ERROR_WAITS = {
    "rate_limit": "usage limit",
    "authentication_failed": "failed sign-in",
    "oauth_org_not_allowed": "failed sign-in",
    "cloud_credential_error": "failed sign-in",
    "billing_error": "billing problem",
    "account_on_hold": "account on hold",
    "server_error": "server error",
}

# Tunables — exposed at module level so tests can shrink them.
REPEAT_SECONDS = 60 * 60
KEEP_SECONDS = 7 * 24 * 60 * 60
HTTP_TIMEOUT_SECONDS = 4.0
LOCK_TIMEOUT_SECONDS = 1.0

STATE_FILENAME = "wait-notify.state"
LOCK_FILENAME = "wait-notify.lock"
FAILURE_FILENAME = "wait-notify-failure.json"


def _log_warn(msg: str) -> None:
    print(f"otaman wait-notify: {msg}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Event classification


def classify(event: dict) -> tuple[str, str, bool] | None:
    """Return ``(kind, waiting_for, is_error)``, or None if nobody is waited for."""
    name = event.get("hook_event_name")
    if name == "Notification":
        field, table, is_error = "notification_type", NOTIFICATION_WAITS, False
    elif name == "StopFailure":
        field, table, is_error = "error", ERROR_WAITS, True
    else:
        return None
    kind = event.get(field)
    if not isinstance(kind, str) or kind not in table:
        return None
    return kind, table[kind], is_error


# ---------------------------------------------------------------------------
# Shared state


@contextlib.contextmanager
def _locked(state_dir: Path) -> Iterator[None]:
    """Exclusive lock across processes; raises OSError if it stays busy."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / LOCK_FILENAME, "a+b") as handle:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                if os.name == "nt":
                    import msvcrt  # noqa: PLC0415

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl  # noqa: PLC0415

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            # POSIX: closing the file releases the flock.


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, (int, float))}


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def claim(state_dir: Path, key: str, repeat_after: float | None) -> bool:
    """Reserve the message for ``key``. False if it was already sent.

    ``repeat_after=None`` means the key is sent once; otherwise it may be sent
    again after that many seconds.
    """
    path = state_dir / STATE_FILENAME
    with _locked(state_dir):
        now = time.time()
        state = {k: ts for k, ts in _load_state(path).items() if now - ts < KEEP_SECONDS}
        sent_at = state.get(key)
        if sent_at is not None and (repeat_after is None or now - sent_at < repeat_after):
            return False
        state[key] = now
        _write_json(path, state)
    return True


def release(state_dir: Path, key: str) -> None:
    """Drop a claim whose message did not go out, so a later event can retry."""
    path = state_dir / STATE_FILENAME
    with _locked(state_dir):
        state = _load_state(path)
        if state.pop(key, None) is not None:
            _write_json(path, state)


def record_failure(state_dir: Path, *, reason: str, agent: str, waiting_for: str) -> None:
    _log_warn(f"not delivered: {reason}")
    try:
        with _locked(state_dir):
            _write_json(
                state_dir / FAILURE_FILENAME,
                {
                    "failed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "reason": reason,
                    "agent": agent,
                    "waiting_for": waiting_for,
                },
            )
    except OSError as e:
        _log_warn(f"cannot record the failure: {e}")


def clear_failure(state_dir: Path) -> None:
    try:
        with _locked(state_dir):
            (state_dir / FAILURE_FILENAME).unlink(missing_ok=True)
    except OSError as e:
        _log_warn(f"cannot clear the failure record: {e}")


# ---------------------------------------------------------------------------
# Delivery


def _safe_agent(project_root: Path) -> str:
    try:
        return _current_agent(project_root)
    except Exception as e:  # noqa: BLE001 — a broken ownership map must not hide the wait
        _log_warn(f"cannot resolve the agent: {e}")
        return ""


def _http_reason(error: urllib.error.HTTPError) -> str:
    try:
        detail = str(json.loads(error.read().decode("utf-8")).get("error") or "")
    except (OSError, ValueError, AttributeError):
        detail = ""
    return f"bridge returned HTTP {error.code}" + (f": {detail[:200]}" if detail else "")


def _send(project_root: Path, agent: str, waiting_for: str, is_error: bool) -> tuple[str, bool]:
    """Send the message. Return ``(failure_reason, may_retry)``; "" means delivered.

    ``may_retry`` is False when the message may still arrive, so that a later
    event of the same prompt does not send a second one.
    """
    account = _derive_account(project_root)
    if account is None:
        return "cannot determine the bridge account", True
    endpoint = _read_endpoint(account)
    if endpoint is None:
        return f"no bridge is running for account {account!r} (no endpoint file)", True
    port, token = endpoint

    project = _session_project(project_root)
    who = agent or "an agent"
    what = f"Stopped on: {waiting_for}" if is_error else f"Still waiting for: {waiting_for}"
    payload = {
        "account": account,
        "project": project,
        "severity": "approval",
        "title": f"{who} is waiting for you · {project}",
        "body": f"Program: {project}\nAgent: {who}\n{what}",
        "source_agent": agent,
    }
    try:
        _post_payload(
            port=port,
            token=token,
            payload=payload,
            timeout=HTTP_TIMEOUT_SECONDS,
            headers={"X-Otaman-Await-Delivery": "1"},
        )
    except urllib.error.HTTPError as e:
        return _http_reason(e), e.code != 504
    except urllib.error.URLError as e:
        return f"cannot reach the bridge: {e.reason}", True
    except TimeoutError:
        return "the bridge did not answer in time", False
    except Exception as e:  # noqa: BLE001 — e.g. a dropped connection
        return f"sending failed: {type(e).__name__}", True
    return "", False


def notify(event: dict) -> None:
    wait = classify(event)
    if wait is None:
        return
    kind, waiting_for, is_error = wait

    project_root = find_maestro_root()  # legacy: renamed find_otaman_root at otaman-core 1.0
    if project_root is None or read_afk(project_root) is None:
        return
    agent = _safe_agent(project_root)
    if agent == "human":  # the human's own console session is not an agent
        return

    state_dir = project_root / ".otaman"
    session_id = str(event.get("session_id") or "unknown")
    prompt_id = "" if is_error else str(event.get("prompt_id") or "")
    key = json.dumps([session_id, prompt_id, kind])
    # Without a prompt_id (errors; events before the first input) the same kind
    # is held back for an hour instead of for good.
    repeat_after = None if prompt_id else REPEAT_SECONDS

    claimed = False
    try:
        claimed = claim(state_dir, key, repeat_after)
        if not claimed:
            return
        reason, may_retry = _send(project_root, agent, waiting_for, is_error)
    except Exception as e:  # noqa: BLE001 — anything else is still a failed delivery
        reason, may_retry = f"helper failed: {type(e).__name__}: {e}", True
    if not reason:
        clear_failure(state_dir)
        return
    if claimed and may_retry:
        with contextlib.suppress(OSError):
            release(state_dir, key)
    record_failure(state_dir, reason=reason, agent=agent, waiting_for=waiting_for)


def main() -> int:
    try:
        # Bytes, not text: the hook writes UTF-8 whatever the console code page is.
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if isinstance(event, dict):
            notify(event)
    except Exception as e:  # noqa: BLE001 — never fail the session
        _log_warn(f"ignored: {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
