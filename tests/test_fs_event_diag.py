# TEMPORARY diagnostic v3 (bridge-windows-fsevent). NOT FOR MERGE.
#
# v2 result: no startup race (6/6 warmup detected on every platform), and
# Windows latency is a CONSTANT 1000ms per event (Linux 0-1ms, macOS 5-17ms).
# 1000ms == watchdog's DEFAULT_OBSERVER_TIMEOUT, and fs_event_source.py:72
# constructs `Observer()` with no timeout. Hypothesis: the Windows
# ReadDirectoryChangesW emitter is timeout-bound, so every event waits a full
# tick, while the inotify/FSEvents backends push promptly regardless.
#
# v3 tests the FIX directly: same watcher, explicit small timeout. If Windows
# latency tracks the timeout, mechanism and remedy are both confirmed.
from __future__ import annotations

import platform
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer


class _H(FileSystemEventHandler):
    def __init__(self, sink): self.sink = sink
    def on_created(self, event):
        if not event.is_directory:
            self.sink.append(time.monotonic())


def _measure(d: Path, timeout, n=8):
    got = []
    obs = Observer() if timeout is None else Observer(timeout=timeout)
    obs.schedule(_H(got), str(d), recursive=False)
    obs.start()
    time.sleep(0.5)
    lat = []
    for i in range(n):
        t = time.monotonic()
        (d / f"t{timeout}-{i}.md").write_text("x", encoding="utf-8")
        dl = time.monotonic() + 3.0
        while len(got) <= i and time.monotonic() < dl:
            time.sleep(0.002)
        if len(got) > i:
            lat.append((got[i] - t) * 1000)
    obs.stop(); obs.join(timeout=3.0)
    return lat


def test_timeout_drives_windows_latency(tmp_path) -> None:
    res = {}
    for to in (None, 0.2, 0.05):
        d = tmp_path / f"d{to}"
        d.mkdir()
        lat = _measure(d, to)
        med = sorted(lat)[len(lat) // 2] if lat else -1
        res[str(to)] = f"n={len(lat)} median={med:.0f}ms"
    parts = " | ".join(f"timeout={k}: {v}" for k, v in res.items())
    raise AssertionError(
        f"DIAGNOSTIC(not-a-real-failure) platform={platform.system()} {parts}"
    )
