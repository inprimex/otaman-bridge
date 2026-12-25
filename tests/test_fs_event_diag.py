# TEMPORARY diagnostic v2 (bridge-windows-fsevent). NOT FOR MERGE.
#
# v1 disproved the polling theory: Windows uses the native WindowsApiObserver
# on watchdog 7.1.1, same version that passes on Linux/macOS. v2 separates the
# two candidate mechanisms:
#   (a) start() returns before the watch is actually live  -> first writes LOST
#   (b) the emitter yields events only on its timeout tick -> ~500ms latency
# Fails on purpose: CI runs `pytest -v`, which captures stdout when passing.
from __future__ import annotations

import platform
import time
from pathlib import Path

from otaman_bridge.fs_event_source import BusFileEvent, FileSystemEventSource


def _write(d: Path, stem: str) -> None:
    (d / f"{stem}.md").write_text(f"---\nid: {stem}\n---\nb\n", encoding="utf-8")


def test_startup_race_vs_timeout_latency(tmp_path) -> None:
    got: list[tuple[float, BusFileEvent]] = []
    src = FileSystemEventSource(tmp_path, lambda e: got.append((time.monotonic(), e)))
    src.start()

    # (a) startup race: write immediately, then at increasing delays.
    early = []
    for i, delay in enumerate([0.0, 0.1, 0.25, 0.5, 1.0, 2.0]):
        time.sleep(delay)
        t = time.monotonic()
        _write(tmp_path, f"warm-{i:02d}")
        early.append((f"delay_before={delay}", t))

    time.sleep(3.0)  # generous drain
    warm_seen = len(got)

    # (b) steady-state latency, well after any startup settling.
    base = len(got)
    lat = []
    for i in range(10):
        t = time.monotonic()
        _write(tmp_path, f"steady-{i:02d}")
        deadline = time.monotonic() + 3.0
        while len(got) <= base + i and time.monotonic() < deadline:
            time.sleep(0.005)
        if len(got) > base + i:
            lat.append((got[base + i][0] - t) * 1000)
    src.stop()

    lat_s = ", ".join(f"{x:.0f}" for x in lat)
    raise AssertionError(
        f"DIAGNOSTIC(not-a-real-failure) platform={platform.system()} "
        f"warmup_written=6 warmup_detected={warm_seen} "
        f"steady_detected={len(lat)}/10 steady_latencies_ms=[{lat_s}]"
    )
