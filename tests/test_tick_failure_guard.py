"""The guard in conftest.py: a swallowed monitor tick must fail the test.

The monitor catches a raising tick and logs it so the loop keeps running. That
is right for the app and wrong for a test: the test passes while every tick
quietly fails (this is how a fake that cannot serve the monitor went unnoticed).
These tests run a small inner suite in a subprocess-free pytester session and
check the guard's verdict, with and without the opt-out marker.
"""

import pytest

# The inner runs log the failures on purpose, and those records reach this
# session's loggers too, so every test here opts out of the guard.
pytestmark = pytest.mark.allow_tick_failure

pytest_plugins = ["pytester"]

INNER_CONFTEST = """
from tests.conftest import _no_swallowed_tick_failures, pytest_runtest_makereport  # noqa: F401
"""

SWALLOWING_TEST = """
import logging

def test_swallowed_tick():
    logging.getLogger("app.core.monitoring.monitor").exception("Monitor tick failed; continuing.")
"""

SWALLOWING_TEST_MARKED = """
import logging
import pytest

@pytest.mark.allow_tick_failure
def test_swallowed_tick_expected():
    logging.getLogger("app.core.monitoring.monitor").exception("Monitor tick failed; continuing.")
"""

STUDY_TEST = """
import logging

def test_study_swallowed_tick():
    logging.getLogger("app.core.monitoring.monitor").exception("Study session tick failed; continuing.")
"""

UNRELATED_TEST = """
import logging

def test_other_error_is_not_ours():
    logging.getLogger("app.core.monitoring.monitor").error("disk full")
"""


@pytest.fixture()
def inner(pytester):
    pytester.makeconftest(INNER_CONFTEST)
    return pytester


def test_a_swallowed_monitor_tick_fails_the_test(inner):
    inner.makepyfile(test_inner=SWALLOWING_TEST)
    result = inner.runpytest_inprocess("-q")
    result.assert_outcomes(errors=0, failed=1)
    result.stdout.fnmatch_lines(["*swallowed*Monitor tick failed*"])


def test_a_swallowed_study_tick_fails_the_test(inner):
    inner.makepyfile(test_inner=STUDY_TEST)
    result = inner.runpytest_inprocess("-q")
    result.assert_outcomes(failed=1)


def test_the_marker_lets_an_expected_failure_pass(inner):
    inner.makepyfile(test_inner=SWALLOWING_TEST_MARKED)
    result = inner.runpytest_inprocess("-q")
    result.assert_outcomes(passed=1)


def test_other_error_records_do_not_trip_the_guard(inner):
    inner.makepyfile(test_inner=UNRELATED_TEST)
    result = inner.runpytest_inprocess("-q")
    result.assert_outcomes(passed=1)
