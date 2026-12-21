"""The services container: one factory per service, one ``SearchService``, ``ExplainService``, ``RouteService``, ``JobsService`` and ``KeysService`` class, whichever adapter calls it."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from archon_search.config import SearchConfig
from archon_search.jobs.store import JobStore
from archon_search.key_manager import ENV_VAR, KeyStore, get_key_file
from archon_search.services.authz import AuthIdentity
from archon_search.services.container import (
    build_explain_service,
    build_explain_service_from_state,
    build_jobs_service,
    build_jobs_service_from_state,
    build_keys_service,
    build_keys_service_from_state,
    build_route_service,
    build_route_service_from_state,
    build_search_service,
    build_search_service_from_state,
)
from archon_search.services.explain_service import ExplainService
from archon_search.services.jobs_service import JobsService
from archon_search.services.keys_command import KeysRevokeCommand, KeysRotateCommand
from archon_search.services.keys_service import (
    DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL,
    KeysService,
)
from archon_search.services.route_service import RouteService
from archon_search.services.search_service import SearchService
from archon_search.services.service_error import ServiceError, ServiceErrorKind


def _collaborators() -> dict[str, MagicMock]:
    return {
        "embedder_cache": MagicMock(name="embedder_cache"),
        "hyde_generator": MagicMock(name="hyde_generator"),
        "rag_fusion_generator": MagicMock(name="rag_fusion_generator"),
        "telemetry_writer": MagicMock(name="telemetry_writer"),
        "doc_id_hasher": MagicMock(name="doc_id_hasher"),
    }


def test_container_builds_the_same_service_class_whatever_the_callers_arguments() -> None:
    """Minimal (MCP/shim-style), full and state-based wiring all construct ``SearchService`` with the same arguments."""
    pipeline, config = MagicMock(), SearchConfig()
    collaborators = _collaborators()
    state = SimpleNamespace(pipeline=pipeline, config=config, **collaborators)
    with patch("archon_search.services.container.SearchService") as service_class:
        build_search_service(pipeline, config)
        build_search_service(pipeline, config, **collaborators)
        build_search_service_from_state(state)
    minimal_call, full_call, state_call = service_class.call_args_list
    assert minimal_call.args == (pipeline, config)
    assert minimal_call.kwargs == dict.fromkeys(collaborators)
    assert full_call.args == (pipeline, config)
    assert full_call.kwargs == collaborators
    assert state_call == full_call


def test_container_returns_a_real_search_service_carrying_the_collaborators() -> None:
    """Unpatched, the factory returns the class itself, not a subclass or wrapper."""
    collaborators = _collaborators()
    service = build_search_service(MagicMock(), SearchConfig(), **collaborators)
    assert type(service) is SearchService
    assert service._embedder_cache is collaborators["embedder_cache"]
    assert service._doc_id_hasher is collaborators["doc_id_hasher"]


def test_container_reads_app_state_per_call_so_swapped_objects_are_seen() -> None:
    """A pipeline, config or writer swapped on the state after the first build is used by the next build."""
    state = SimpleNamespace(pipeline=MagicMock(name="first"), config=SearchConfig())
    first = build_search_service_from_state(state)
    swapped_pipeline, swapped_config, writer = MagicMock(name="second"), SearchConfig(), MagicMock()
    state.pipeline = swapped_pipeline
    state.config = swapped_config
    state.telemetry_writer = writer
    second = build_search_service_from_state(state)
    assert first._pipeline is not swapped_pipeline
    assert first._telemetry_writer is None
    assert second._pipeline is swapped_pipeline
    assert second._config is swapped_config
    assert second._telemetry_writer is writer


def test_state_without_optional_collaborators_builds_with_none() -> None:
    """Absent optional attributes (cache, generators, writer, hasher) are ``None``, not an error."""
    service = build_search_service_from_state(SimpleNamespace(pipeline=MagicMock(), config=SearchConfig()))
    assert service._embedder_cache is None
    assert service._hyde_generator is None
    assert service._rag_fusion_generator is None
    assert service._telemetry_writer is None
    assert service._doc_id_hasher is None


@pytest.mark.parametrize("missing", ["pipeline", "config"])
def test_state_without_pipeline_or_config_fails_loudly(missing: str) -> None:
    """The two required collaborators are never defaulted."""
    attributes = {"pipeline": MagicMock(), "config": SearchConfig()}
    del attributes[missing]
    with pytest.raises(AttributeError):
        build_search_service_from_state(SimpleNamespace(**attributes))


def _explain_collaborators() -> dict[str, MagicMock]:
    return {
        "embedder_cache": MagicMock(name="embedder_cache"),
        "hyde_generator": MagicMock(name="hyde_generator"),
        "rag_fusion_generator": MagicMock(name="rag_fusion_generator"),
        "telemetry_writer": MagicMock(name="telemetry_writer"),
    }


def test_container_builds_the_explain_service_per_call_from_state() -> None:
    """Minimal, full and state-based wiring construct ``ExplainService`` with the same arguments; the state is read afresh."""
    pipeline, config = MagicMock(), SearchConfig()
    collaborators = _explain_collaborators()
    state = SimpleNamespace(pipeline=pipeline, config=config, **collaborators)
    with patch("archon_search.services.container.ExplainService") as service_class:
        build_explain_service(pipeline, config)
        build_explain_service(pipeline, config, **collaborators)
        build_explain_service_from_state(state)
    minimal_call, full_call, state_call = service_class.call_args_list
    assert minimal_call.args == (pipeline, config)
    assert minimal_call.kwargs == dict.fromkeys(collaborators)
    assert full_call.args == (pipeline, config)
    assert full_call.kwargs == collaborators
    assert state_call == full_call

    swapped_state = SimpleNamespace(pipeline=MagicMock(name="first"), config=SearchConfig())
    first = build_explain_service_from_state(swapped_state)
    swapped_pipeline, swapped_cache = MagicMock(name="second"), MagicMock()
    swapped_state.pipeline = swapped_pipeline
    swapped_state.embedder_cache = swapped_cache
    second = build_explain_service_from_state(swapped_state)
    assert type(first) is ExplainService
    assert first._pipeline is not swapped_pipeline
    assert first._embedder_cache is None
    assert second._pipeline is swapped_pipeline
    assert second._embedder_cache is swapped_cache


def test_explain_state_without_optional_collaborators_builds_with_none() -> None:
    service = build_explain_service_from_state(SimpleNamespace(pipeline=MagicMock(), config=SearchConfig()))
    assert service._embedder_cache is None
    assert service._hyde_generator is None
    assert service._rag_fusion_generator is None
    assert service._telemetry_writer is None


@pytest.mark.parametrize("missing", ["pipeline", "config"])
def test_explain_state_without_pipeline_or_config_fails_loudly(missing: str) -> None:
    attributes = {"pipeline": MagicMock(), "config": SearchConfig()}
    del attributes[missing]
    with pytest.raises(AttributeError):
        build_explain_service_from_state(SimpleNamespace(**attributes))


def test_container_builds_the_route_service_per_call_from_state() -> None:
    """State-based wiring constructs ``RouteService`` with the same arguments as the direct builder; the state is read afresh."""
    pipeline, config = MagicMock(), SearchConfig()
    with patch("archon_search.services.container.RouteService") as service_class:
        build_route_service(pipeline, config)
        build_route_service_from_state(SimpleNamespace(pipeline=pipeline, config=config))
    direct_call, state_call = service_class.call_args_list
    assert direct_call.args == (pipeline, config)
    assert state_call == direct_call

    swapped_state = SimpleNamespace(pipeline=MagicMock(name="first"), config=SearchConfig())
    first = build_route_service_from_state(swapped_state)
    swapped_pipeline = MagicMock(name="second")
    swapped_state.pipeline = swapped_pipeline
    second = build_route_service_from_state(swapped_state)
    assert type(first) is RouteService
    assert first is not second
    assert first._pipeline is not swapped_pipeline
    assert second._pipeline is swapped_pipeline


@pytest.mark.parametrize("missing", ["pipeline", "config"])
def test_route_state_without_pipeline_or_config_fails_loudly(missing: str) -> None:
    attributes = {"pipeline": MagicMock(), "config": SearchConfig()}
    del attributes[missing]
    with pytest.raises(AttributeError):
        build_route_service_from_state(SimpleNamespace(**attributes))


def test_route_service_from_state_carries_the_telemetry_writer_and_none_when_absent() -> None:
    writer = MagicMock()
    pipeline, config = MagicMock(), SearchConfig()
    with_writer = build_route_service_from_state(SimpleNamespace(pipeline=pipeline, config=config, telemetry_writer=writer))
    without = build_route_service_from_state(SimpleNamespace(pipeline=pipeline, config=config))
    assert with_writer._telemetry_writer is writer
    assert without._telemetry_writer is None


def test_container_builds_the_jobs_service_per_call_from_state() -> None:
    """State-based wiring builds a fresh ``JobsService`` per call over ``state.job_store``; the direct builder holds the same store."""
    store = MagicMock(spec=JobStore, name="job_store")
    direct = build_jobs_service(store)
    state = SimpleNamespace(job_store=store)
    first = build_jobs_service_from_state(state)
    second = build_jobs_service_from_state(state)
    assert type(direct) is JobsService
    assert type(first) is JobsService
    assert first is not second
    assert direct._store is first._store is second._store is store

    swapped = MagicMock(name="swapped")
    state.job_store = swapped
    assert build_jobs_service_from_state(state)._store is swapped


def test_container_jobs_state_without_a_job_store_fails_loudly() -> None:
    with pytest.raises(AttributeError, match="job_store"):
        build_jobs_service_from_state(SimpleNamespace())


OLD_TOKEN = "ab" * 32
NEW_TOKEN = "cd" * 32
FILE_TOKEN = "ef" * 32
ADMIN = AuthIdentity(namespace="default", admin=True)
WIDE_FILE_MODE = 0o644
MODE_BITS = 0o777


@pytest.fixture
def keys_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private data dir for the key file, with no key in the environment."""
    monkeypatch.setenv("ARCHON_SEARCH_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(ENV_VAR, raising=False)
    return tmp_path


async def _default_record_id(store: KeyStore, token: str) -> str:
    """The id of a record whose hash is *token*'s, the record a rotation to *token* leaves behind."""
    return (await store.record_rotation(OLD_TOKEN, 0, token)).new_key_id


async def _revoke(service: KeysService, key_id: str) -> None:
    await service.revoke(KeysRevokeCommand(key_id=key_id), ADMIN)


async def test_build_keys_service_from_state_guards_the_live_api_key_of_the_state(tmp_path: Path) -> None:
    """C4: the revoke guard of a state-built service reads ``state.api_key`` at call time, so a later change is seen."""
    store = KeyStore(tmp_path / "keys.json")
    default_id = await _default_record_id(store, NEW_TOKEN)
    state = SimpleNamespace(key_store=store, api_key=NEW_TOKEN)
    service = build_keys_service_from_state(state)

    with pytest.raises(ServiceError) as refused:
        await _revoke(service, default_id)
    assert refused.value.kind is ServiceErrorKind.KEY_CONFLICT

    state.api_key = "rotated-elsewhere"  # a rotation through the other interface publishes here
    await _revoke(service, default_id)
    assert [r.status for r in await store.load() if r.id == default_id] == ["revoked"]


async def test_build_keys_service_from_state_never_touches_a_key_file_while_the_state_holds_a_key(
    keys_data_dir: Path, tmp_path: Path
) -> None:
    store = KeyStore(tmp_path / "keys.json")
    state = SimpleNamespace(key_store=store, api_key=NEW_TOKEN)
    service = build_keys_service_from_state(state)

    await _revoke(service, await _default_record_id(store, "token-held-by-no-state"))

    assert not get_key_file().exists()


async def test_build_keys_service_from_state_without_an_api_key_guards_the_key_in_the_key_file(
    keys_data_dir: Path, tmp_path: Path
) -> None:
    """C4 fallback: a stand-alone MCP app has no ``api_key``; the peek reads the key file."""
    get_key_file().write_text(f"{ENV_VAR}={FILE_TOKEN}\n")
    store = KeyStore(tmp_path / "keys.json")
    default_id = await _default_record_id(store, FILE_TOKEN)
    service = build_keys_service_from_state(SimpleNamespace(key_store=store))

    with pytest.raises(ServiceError) as refused:
        await _revoke(service, default_id)

    assert refused.value.kind is ServiceErrorKind.KEY_CONFLICT


async def test_build_keys_service_from_state_peek_leaves_the_key_file_mode_alone(
    keys_data_dir: Path, tmp_path: Path
) -> None:
    """A refused revoke only reads the key file: it must not tighten the permissions of ``.search.env``."""
    key_file = get_key_file()
    key_file.write_text(f"{ENV_VAR}={FILE_TOKEN}\n")
    key_file.chmod(WIDE_FILE_MODE)
    store = KeyStore(tmp_path / "keys.json")
    default_id = await _default_record_id(store, FILE_TOKEN)
    service = build_keys_service_from_state(SimpleNamespace(key_store=store))

    with pytest.raises(ServiceError):
        await _revoke(service, default_id)

    assert key_file.stat().st_mode & MODE_BITS == WIDE_FILE_MODE


async def test_build_keys_service_from_state_without_an_api_key_guards_the_key_of_the_environment(
    keys_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = KeyStore(tmp_path / "keys.json")
    default_id = await _default_record_id(store, FILE_TOKEN)
    monkeypatch.setenv(ENV_VAR, FILE_TOKEN)
    service = build_keys_service_from_state(SimpleNamespace(key_store=store, api_key=None))

    with pytest.raises(ServiceError) as refused:
        await _revoke(service, default_id)

    assert refused.value.kind is ServiceErrorKind.KEY_CONFLICT
    assert refused.value.detail == DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL


async def test_build_keys_service_from_state_without_an_api_key_and_no_key_file_revokes_and_creates_no_file(
    keys_data_dir: Path, tmp_path: Path
) -> None:
    """The fallback peek never generates a key: nothing is guarded and a revoke never creates ``.search.env``."""
    store = KeyStore(tmp_path / "keys.json")
    key_id = await _default_record_id(store, NEW_TOKEN)
    service = build_keys_service_from_state(SimpleNamespace(key_store=store))

    await _revoke(service, key_id)

    assert not get_key_file().exists()
    assert [r.status for r in await store.load() if r.id == key_id] == ["revoked"]


async def test_build_keys_service_from_state_without_an_api_key_and_a_bad_variable_guards_nothing(
    keys_data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = KeyStore(tmp_path / "keys.json")
    key_id = await _default_record_id(store, NEW_TOKEN)
    monkeypatch.setenv(ENV_VAR, "not-a-hex-key")
    service = build_keys_service_from_state(SimpleNamespace(key_store=store))

    await _revoke(service, key_id)

    assert [r.status for r in await store.load() if r.id == key_id] == ["revoked"]


async def test_build_keys_service_from_state_without_an_api_key_reads_the_rotation_key_from_the_files(
    keys_data_dir: Path,
) -> None:
    """Without ``state.api_key`` the rotation reader is the key-file one, which may generate the file (the public rotate test only covers an ``api_key`` on the state)."""
    service = build_keys_service_from_state(SimpleNamespace(key_store=MagicMock(spec=KeyStore)))

    token = await service._read_current_token()

    assert get_key_file().read_text().strip() == f"{ENV_VAR}={token}"


async def test_build_keys_service_from_state_wires_the_store_the_grace_and_the_three_callables(
    keys_data_dir: Path, tmp_path: Path
) -> None:
    """C4: a rotation through the state-built service reads, grants grace and publishes as the state says.

    The store is the state's (the new record lands in it); the grace is ``config.auth.rotate_grace_seconds`` (the old key
    stays active until now + grace), ``0`` without a config (the old key is revoked at once); the reader finds the old key
    in ``state.api_key``, the publisher writes the new token back to it, and the peek then guards that new key.
    """
    config = SearchConfig()
    config.auth.rotate_grace_seconds = 123
    store = KeyStore(tmp_path / "keys.json")
    old_id = await _default_record_id(store, OLD_TOKEN)
    state = SimpleNamespace(key_store=store, config=config, api_key=OLD_TOKEN)

    before = datetime.now(UTC)
    outcome = await build_keys_service_from_state(state).rotate(KeysRotateCommand(), ADMIN)
    after = datetime.now(UTC)

    assert outcome.old_key_id == old_id  # the reader took the old key from state.api_key
    assert outcome.old_key_status == "active"
    assert outcome.old_key_expires_at is not None
    assert before + timedelta(seconds=123) <= outcome.old_key_expires_at <= after + timedelta(seconds=123)
    records = {record.id: record for record in await store.load()}  # the state's store holds the rotation
    assert records[outcome.new_key_id].status == "active"
    assert records[old_id].status == "active"
    assert state.api_key == outcome.token  # the publisher
    with pytest.raises(ServiceError) as refused:  # the peek follows the published key
        await _revoke(build_keys_service_from_state(state), outcome.new_key_id)
    assert refused.value.kind is ServiceErrorKind.KEY_CONFLICT

    without_config_store = KeyStore(tmp_path / "keys-without-config.json")
    without_config_old_id = await _default_record_id(without_config_store, OLD_TOKEN)
    without_config = SimpleNamespace(key_store=without_config_store, api_key=OLD_TOKEN)

    immediate = await build_keys_service_from_state(without_config).rotate(KeysRotateCommand(), ADMIN)

    assert immediate.old_key_id == without_config_old_id
    assert immediate.old_key_status == "revoked"
    assert immediate.old_key_expires_at is None


def test_build_keys_service_from_state_without_a_key_store_fails_loudly() -> None:
    with pytest.raises(AttributeError, match="key_store"):
        build_keys_service_from_state(SimpleNamespace(api_key="token"))


async def test_build_keys_service_passes_the_callables_through_to_the_guard(tmp_path: Path) -> None:
    """The guard calls the peek it was given, not the rotation reader."""
    store = KeyStore(tmp_path / "keys.json")
    default_id = await _default_record_id(store, NEW_TOKEN)
    read = AsyncMock(name="read", return_value="unused")
    peek = AsyncMock(name="peek", return_value=NEW_TOKEN)

    service = build_keys_service(store, 7, read, peek, MagicMock(name="publish"))

    with pytest.raises(ServiceError):
        await _revoke(service, default_id)
    peek.assert_awaited_once()
    read.assert_not_awaited()
