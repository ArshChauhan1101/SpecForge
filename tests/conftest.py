"""Root fixtures shared by the app-level tests."""

from __future__ import annotations

import pytest

from tests.pipeline import Pipeline


@pytest.fixture
def pipe(tmp_path, monkeypatch) -> Pipeline:
    return Pipeline(tmp_path, monkeypatch)
