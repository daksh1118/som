"""Shared fixtures."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from knowledge_base.domain import KBBundle
from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.memory import InMemoryKB
from services.common.auth import Principal, Role

REPO = Path(__file__).resolve().parents[1]
FIXTURE_DIR = REPO / "knowledge_base" / "fixtures" / "synthetic_v1"


@pytest.fixture(scope="session")
def fixture_dir() -> Path:
    return FIXTURE_DIR


@pytest.fixture(scope="session")
def bundle() -> KBBundle:
    return load_bundle_from_directory(FIXTURE_DIR)


@pytest.fixture(scope="session")
def kb(bundle: KBBundle) -> InMemoryKB:
    return InMemoryKB.from_bundle(bundle, release_id="test-release")


@pytest.fixture
def bundle_copy(tmp_path: Path) -> Path:
    """A writable copy of the synthetic bundle, for mutation tests."""
    dst = tmp_path / "bundle"
    shutil.copytree(FIXTURE_DIR, dst)
    return dst


@pytest.fixture
def make_principal() -> Callable[..., Principal]:
    def _make(user: str = "u1", *roles: Role, tenant: str = "t1", facilities: tuple[str, ...] = ("f1",)) -> Principal:
        return Principal(user_id=user, tenant_id=tenant, roles=frozenset(roles), facility_ids=frozenset(facilities))

    return _make
