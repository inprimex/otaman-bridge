# TEMPORARY diagnostic (bridge-windows-fsevent). NOT FOR MERGE.
#
# CI runs `pytest -v`, which captures stdout for passing tests, so this test
# FAILS ON PURPOSE to surface its payload in the run log. The branch exists
# only to answer: which watchdog did CI resolve, and which Observer did it
# pick on each platform? Deleted once the Windows cause is confirmed.
from __future__ import annotations

import platform


def test_report_watchdog_environment() -> None:
    import watchdog.version
    from watchdog.observers import Observer

    name = getattr(Observer, "__name__", type(Observer).__name__)
    payload = (
        f"platform={platform.system()}/{platform.release()} "
        f"watchdog={watchdog.version.VERSION_STRING} "
        f"observer={getattr(Observer, '__module__', '?')}.{name} "
        f"is_polling={'POLLING' in name.upper()}"
    )
    raise AssertionError(f"DIAGNOSTIC(not-a-real-failure) {payload}")
