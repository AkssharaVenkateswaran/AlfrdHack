import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_RESULTS: list[tuple[str, str]] = []
_REPLY_ROWS: list[dict] = []


def pytest_runtest_logreport(report):
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        _RESULTS.append((report.nodeid.split("::")[-1], "PASS" if report.passed else
                         "SKIP" if report.skipped else "FAIL"))


def pytest_terminal_summary(terminalreporter):
    if not _RESULTS:
        return
    tr = terminalreporter
    width = max(len(n) for n, _ in _RESULTS)
    tr.section("pass/fail table")
    tr.write_line(f"{'test':<{width}}  result")
    tr.write_line(f"{'-' * width}  ------")
    for name, outcome in _RESULTS:
        tr.write_line(f"{name:<{width}}  {outcome}")
    if _REPLY_ROWS:
        tr.section("real reply files")
        w = max(len(r["file"]) for r in _REPLY_ROWS)
        tr.write_line(f"{'file':<{w}}  {'summary':<28}  {'warnings':<8}  result")
        for r in _REPLY_ROWS:
            tr.write_line(f"{r['file']:<{w}}  {r['summary']:<28}  {r['warnings']:<8}  {r['result']}")
