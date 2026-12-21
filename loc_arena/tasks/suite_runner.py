"""The sandbox's pytest entry point. Report individual test outcomes independently of terminal output."""

import json
import sys

import pytest


class Outcomes:
    """A failed setup or teardown overrides a passing test body."""

    def __init__(self) -> None:
        """Collect results for one suite invocation."""
        self.passed: set[str] = set()
        self.failed: set[str] = set()

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """Record each test by its path, name and parameter set."""
        if report.failed:
            self.failed.add(report.nodeid)
        elif report.when == "call" and report.passed and not hasattr(report, "wasxfail"):
            self.passed.add(report.nodeid)


if __name__ == "__main__":
    token = input()
    outcomes = Outcomes()
    status = pytest.main(sys.argv[1:], plugins=[outcomes])
    result = {"passed": sorted(outcomes.passed - outcomes.failed), "failed": sorted(outcomes.failed)}
    print(f"\n{token} {json.dumps(result)}")
    sys.exit(status)
