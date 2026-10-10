"""Reading status.json for a decision: a file we could not READ is not a file we know to be
damaged (carry-forward from Part A review)."""
import os

import pytest

from agent_context.runtime.status import (
    StatusCorruptError,
    StatusFile,
    StatusUnreadableError,
    read_status,
    read_status_lenient,
    write_status,
)

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="file permissions do not bind root")


def test_a_file_that_cannot_be_read_is_unreadable_not_just_corrupt(layout):
    write_status(layout, StatusFile.initial())
    layout.status.chmod(0o000)
    try:
        with pytest.raises(StatusUnreadableError):
            read_status(layout)
    finally:
        layout.status.chmod(0o600)


def test_unreadable_is_still_a_corrupt_error_for_the_readers_that_do_not_care(layout):
    assert issubclass(StatusUnreadableError, StatusCorruptError)


def test_unparseable_content_is_plain_corrupt(layout):
    layout.status.write_text("{not json", encoding="utf-8")
    with pytest.raises(StatusCorruptError) as excinfo:
        read_status(layout)
    assert not isinstance(excinfo.value, StatusUnreadableError)


def test_lenient_read_returns_the_status_when_it_is_fine(layout):
    write_status(layout, StatusFile.initial())
    assert read_status_lenient(layout) == StatusFile.initial()


@pytest.mark.parametrize("content", [None, b"{not json", b"[]", b'{"state": "idle"}'])
def test_lenient_read_turns_absent_and_damaged_files_into_none(layout, content):
    if content is not None:
        layout.status.write_bytes(content)
    assert read_status_lenient(layout) is None


def test_lenient_read_turns_an_unreadable_file_into_none(layout):
    write_status(layout, StatusFile.initial())
    layout.status.chmod(0o000)
    try:
        assert read_status_lenient(layout) is None
    finally:
        layout.status.chmod(0o600)
