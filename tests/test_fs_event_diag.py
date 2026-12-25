# TEMPORARY diagnostic v4 (bridge-windows-fsevent). NOT FOR MERGE.
#
# v3 confirmed: Windows latency == Observer timeout (1000/203/63ms for
# None/0.2/0.05); Linux and macOS are indifferent. Open question v4 answers:
# is the timeout-bound Windows emitter NEW in watchdog 7.x, or was it always
# so? main was green on 2026-10-07 (watchdog 6.0.0 era); 7.0.0 shipped
# 2026-10-31. Answer decides whether to also report upstream / pin.
from __future__ import annotations

import platform
import subprocess
import sys
import textwrap

PROBE = textwrap.dedent("""
    import tempfile, time
    from pathlib import Path
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
    import watchdog.version as V

    class H(FileSystemEventHandler):
        def __init__(s, sink): s.sink = sink
        def on_created(s, e):
            if not e.is_directory: s.sink.append(time.monotonic())

    got = []
    d = Path(tempfile.mkdtemp())
    obs = Observer()
    obs.schedule(H(got), str(d), recursive=False)
    obs.start(); time.sleep(0.5)
    lat = []
    for i in range(6):
        t = time.monotonic()
        (d / f"x{i}.md").write_text("x", encoding="utf-8")
        dl = time.monotonic() + 3.0
        while len(got) <= i and time.monotonic() < dl: time.sleep(0.002)
        if len(got) > i: lat.append((got[i]-t)*1000)
    obs.stop(); obs.join(timeout=3.0)
    med = sorted(lat)[len(lat)//2] if lat else -1
    print(f"RESULT watchdog={V.VERSION_STRING} observer={Observer.__module__} n={len(lat)} median={med:.0f}ms")
""")


def _probe(spec: str) -> str:
    try:
        r = subprocess.run(
            ["uv", "run", "--no-project", "--with", spec, "python", "-c", PROBE],
            capture_output=True, text=True, timeout=300,
        )
        for ln in (r.stdout or "").splitlines():
            if ln.startswith("RESULT"):
                return f"{spec} -> {ln[7:]}"
        return f"{spec} -> FAILED rc={r.returncode} {(r.stderr or '')[-160:].strip()}"
    except Exception as e:  # noqa: BLE001
        return f"{spec} -> ERROR {type(e).__name__}: {e}"


def test_compare_watchdog_6_vs_7(tmp_path) -> None:
    out = [_probe("watchdog==6.0.0"), _probe("watchdog==7.1.1")]
    raise AssertionError(
        f"DIAGNOSTIC(not-a-real-failure) platform={platform.system()} py={sys.version_info[:2]} "
        + " || ".join(out)
    )
