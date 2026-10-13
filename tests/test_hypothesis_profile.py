"""The Hypothesis tests must not fail because the machine is slow or busy (a FailedHealthCheck: too_slow or a missed
deadline says nothing about the code under test). The profile loaded by tests/conftest.py relaxes exactly those two
checks and leaves everything else, max_examples included, at Hypothesis' default."""
from hypothesis import HealthCheck, settings


def test_the_loaded_profile_ignores_slowness_and_changes_nothing_else():
    current, default = settings(), settings.get_profile("default")

    assert current.deadline is None
    assert HealthCheck.too_slow in current.suppress_health_check
    assert set(current.suppress_health_check) == {HealthCheck.too_slow}
    assert current.max_examples == default.max_examples
    assert current.derandomize == default.derandomize
