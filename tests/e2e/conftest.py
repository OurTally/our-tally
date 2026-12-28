"""These tests run the app in its own processes, so the shared in-process database of the other tests is not made here."""
from collections.abc import Iterator

import pytest

pytest.register_assert_rewrite("tests.e2e.invariants", "tests.e2e.reader", "tests.e2e.world", "tests.e2e.people", "tests.e2e.fake_ai")
from tests.e2e.stack import Stack, running


@pytest.fixture(scope="session", autouse=True)
def database() -> None:
    """Replaces the fixture of the same name one folder up."""


@pytest.fixture(scope="module")
def stack() -> Iterator[Stack]:
    with running() as s:
        yield s
