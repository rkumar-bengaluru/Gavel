import uuid

# One id per pytest session; labels this session's test containers (used from Task 3).
SESSION = uuid.uuid4().hex

import pytest

from gavel.target.local import LocalTarget


@pytest.fixture(params=["local"])
def target(request, tmp_path):
    home, scratch = tmp_path / "home", tmp_path / "scratch"
    home.mkdir()
    scratch.mkdir()
    return LocalTarget(str(home), scratch=str(scratch), unsandboxed_for_tests=True)
