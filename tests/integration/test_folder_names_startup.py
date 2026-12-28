"""The server start and the installer's bootstrap sync record the names of the configured folders."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archon_search.config import SearchConfig
from archon_search.install import RealInstaller
from archon_search.store import SearchStore
from archon_search.sync import SearchCollectionSync
from tests.integration.conftest import make_real_app

pytestmark = pytest.mark.integration


def _folder(tmp_path: Path, relative: str) -> str:
    folder = tmp_path / "corpora" / relative
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "doc.txt").write_text(f"{relative} document text.\n")
    return str(folder.resolve())


def _toml(collections: Sequence[str] = (), pinned: Sequence[str] = ()) -> str:
    return f"[collections]\ncollections = {json.dumps(list(collections))}\npinned_collections = {json.dumps(list(pinned))}\n"


def _record(tmp_path: Path) -> dict[str, str]:
    return json.loads((tmp_path / "db" / "folder_names.json").read_text())


def _manifest(tmp_path: Path) -> dict[str, str]:
    return json.loads((tmp_path / "db" / "sync_manifest.json").read_text())


def _stored(client: TestClient) -> set[str]:
    return {info.name for info in client.portal.call(client.app.state.search_store.list_collections)}


def test_startup_recordsAndPrunesNames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned = _folder(tmp_path, "pinned")
    kept = _folder(tmp_path, "kept")
    gone = _folder(tmp_path, "gone")
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([kept, gone], [pinned])):
        assert _record(tmp_path) == {pinned: "pinned", kept: "kept", gone: "gone"}

    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([kept], [pinned])):
        assert _record(tmp_path) == {pinned: "pinned", kept: "kept"}


def test_upgrade_keepsManifestNames(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alpha = _folder(tmp_path, "alpha")
    beta = _folder(tmp_path, "beta")
    offline = str(tmp_path / "corpora" / "offline")  # not on disk: the sync drops its manifest entry
    (tmp_path / "db").mkdir()
    # ``alpha`` holds the name ``beta`` derives; ``offline`` holds one unlike its derivation.
    (tmp_path / "db" / "sync_manifest.json").write_text(json.dumps({"beta": alpha, "old_offline": offline}))

    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([alpha, beta, offline])) as (client, _cfg, _key):
        assert _record(tmp_path) == {alpha: "beta", beta: "corpora_beta", offline: "old_offline"}
        assert _stored(client) == {"beta", "corpora_beta"}
        assert _manifest(tmp_path) == {"beta": alpha, "corpora_beta": beta}


def test_restart_afterConfigEdit_keepsSurvivorName(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _folder(tmp_path, "a/docs")
    second = str((tmp_path / "corpora" / "b" / "docs").resolve())  # missing on disk, so never in the manifest
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([first, second])) as (client, _cfg, _key):
        assert _stored(client) == {"a_docs"}

    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([second])) as (client, _cfg, key):
        assert _stored(client) == set()
        response = client.get("/collections/", headers={"Authorization": f"Bearer {key}"})
        assert response.status_code == 200, response.text
        paths = {entry["name"]: entry["path"] for entry in response.json()}
        assert paths["b_docs"] == second
        assert "docs" not in paths


def test_startup_recordsBeforeWatcherNamesFolders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = _folder(tmp_path, "watched")
    recorded_at_naming: list[bool] = []
    real_build_desired = SearchCollectionSync.build_desired

    def spy(self: SearchCollectionSync, collections: list[str]) -> dict[str, str]:
        recorded_at_naming.append((tmp_path / "db" / "folder_names.json").exists())
        return real_build_desired(self, collections)

    monkeypatch.setattr(SearchCollectionSync, "build_desired", spy)
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([folder]) + "watch = true\n"):
        assert recorded_at_naming[0] is True  # the first naming is the watcher's


def test_startup_badManifestPath_isIgnored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alpha = _folder(tmp_path, "alpha")
    (tmp_path / "db").mkdir()
    manifest = {"ghost": "~no_such_user_archon/x", "nul": "a\u0000b", "legacy_alpha": alpha}
    (tmp_path / "db" / "sync_manifest.json").write_text(json.dumps(manifest))

    with make_real_app(tmp_path, monkeypatch, toml_content=_toml([alpha])) as (client, _cfg, _key):
        assert _record(tmp_path) == {alpha: "legacy_alpha"}
        assert _stored(client) == {"legacy_alpha"}


def test_startup_unresolvableConfiguredPath_stillStarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with make_real_app(tmp_path, monkeypatch, toml_content=_toml(["~no_such_user_archon/x"])) as (client, _cfg, _key):
        assert client.get("/health").status_code == 200
    assert "Could not record the configured folder names" in caplog.text


def _installer(cfg: SearchConfig) -> RealInstaller:
    """Return a ``RealInstaller`` over ``cfg``; ``__init__`` (platform probes, config file lookup) is bypassed."""
    installer = RealInstaller.__new__(RealInstaller)
    installer.cfg = cfg
    return installer


def test_installBootstrap_namesPinnedAsServer(tmp_path: Path) -> None:
    pinned = _folder(tmp_path, "a/docs")
    other = _folder(tmp_path, "b/docs")
    installer = _installer(
        SearchConfig(db_path=str(tmp_path / "db"), pinned_collections=[pinned], collections=[other])
    )

    async def _bootstrap_and_list() -> set[str]:
        await installer._bootstrap_collections()
        store = SearchStore(tmp_path / "db")
        await store.connect()
        try:
            return {info.name for info in await store.list_collections()}
        finally:
            await store.disconnect()

    assert asyncio.run(_bootstrap_and_list()) == {"a_docs"}
