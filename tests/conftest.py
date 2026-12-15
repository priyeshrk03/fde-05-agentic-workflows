import pytest

from triage.orchestrator import Orchestrator
from triage.store import Store
from triage.tools import ToolContext


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "triage.db")


@pytest.fixture
def store(db_path):
    s = Store(db_path)
    yield s
    s.close()


@pytest.fixture
def orch(store):
    return Orchestrator(store)


@pytest.fixture
def ctx(store):
    return ToolContext(store=store)
