"""Fixtures shared by the ``tests/services`` modules."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests._keys_file_watch import KeysFileWatch


@pytest.fixture
def keys_file_watch(tmp_path: Path) -> KeysFileWatch:
    """Watches the ``tmp_path / "keys.json"`` a ``KeyStore`` fixture of these modules writes; call ``reset()`` after setup."""
    return KeysFileWatch(tmp_path / "keys.json")
