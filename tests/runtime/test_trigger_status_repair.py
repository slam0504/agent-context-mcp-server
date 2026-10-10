"""wake_if_due and a status.json that cannot be parsed (spec 6.7): one repair worker is
started even with nothing pending; a fatal index never wakes; a status that cannot even be
read is not repair work: it never wakes by itself, but other due pending work still does."""
import errno
from pathlib import Path

import pytest

from agent_context.runtime import trigger
from agent_context.runtime.launch import wake_if_pending
from agent_context.runtime.pending import create_request
from agent_context.runtime.status import StatusFile, read_status
from agent_context.runtime.trigger import wake_if_due
from agent_context.runtime.wake import read_token
from agent_context.runtime.worker import worker_main
from agent_context.store import sync


@pytest.fixture
def config(project):
    return project.load()


def _build_index(project):
    project.write_doc("a.md")
    assert sync.rebuild(project.load()).outcome == "succeeded"
    project.layout.ensure_dirs()


def _corrupt(project):
    project.layout.ensure_dirs()
    project.layout.status.write_text("{broken", encoding="utf-8")


def test_a_corrupt_status_starts_exactly_one_repair_worker_even_with_nothing_pending(config, project, spawner, clock):
    _build_index(project)
    _corrupt(project)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "already_pending"
    assert wake_if_due(config, project.layout, spawner, clock=clock) == "already_pending"

    assert spawner.calls == [read_token(project.layout).token_id]


def test_after_the_repair_no_hook_wakes_another_worker(config, project, spawner, clock):
    _build_index(project)
    _corrupt(project)
    assert wake_if_pending(config, spawner=spawner, clock=clock) == "spawned"
    token_id = spawner.calls[-1]

    worker_main(project.config_dir, project.local_config, token_id, project.state_dir, clock=clock, spawner=spawner)

    assert read_status(project.layout) == StatusFile.rebuilt(clock.now())
    assert read_token(project.layout) is None
    for _ in range(3):
        assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == [token_id]


def test_a_corrupt_status_with_no_index_yet_is_still_repaired(config, project, spawner, clock):
    _corrupt(project)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"


def test_a_fatal_index_never_wakes_a_worker_for_a_corrupt_status(config, project, spawner, clock, make_db):
    make_db(project.db_path, schema_version=999)
    _corrupt(project)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert wake_if_pending(config, spawner=spawner, clock=clock) is None
    assert spawner.calls == []
    assert project.layout.status.read_text(encoding="utf-8") == "{broken"


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
def test_a_status_that_cannot_be_read_does_not_wake_a_worker_when_nothing_is_pending(
    config, project, spawner, clock, monkeypatch, code,
):
    _build_index(project)
    project.layout.status.write_text("{}", encoding="utf-8")
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(code, "injected")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    assert wake_if_due(config, project.layout, spawner, clock=clock) is None
    assert spawner.calls == []


def test_a_status_that_was_never_written_is_not_a_reason_to_wake(config, project, spawner, clock):
    _build_index(project)

    assert not project.layout.status.exists()
    assert wake_if_due(config, project.layout, spawner, clock=clock) is None


@pytest.mark.parametrize("code", [errno.EIO, errno.EACCES])
def test_a_status_that_cannot_be_read_still_wakes_a_worker_for_other_due_pending_work(
    config, project, spawner, clock, monkeypatch, code,
):
    _build_index(project)
    project.layout.status.write_text("{}", encoding="utf-8")
    create_request(project.layout, operation="reconcile", scope="all", sources=(), reasons=("x",), clock=clock)
    real = Path.read_bytes
    censuses = []
    real_summary = trigger.pending_summary

    def read_bytes(self):
        if self.name == "status.json":
            raise OSError(code, "injected")
        return real(self)

    def counting_summary(layout):
        censuses.append(layout)
        return real_summary(layout)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(trigger, "pending_summary", counting_summary)

    assert wake_if_due(config, project.layout, spawner, clock=clock) == "spawned"

    assert len(censuses) == 1
    assert spawner.calls == [read_token(project.layout).token_id]
