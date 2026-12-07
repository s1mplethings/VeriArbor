from __future__ import annotations

import pytest

from cgkn.artifacts import ArtifactInstance, ArtifactRef, ArtifactStore, ArtifactTypeRegistry, Producer, Provenance
from cgkn.artifacts.lineage import build_lineage, render_lineage
from cgkn.artifacts.types import ArtifactValidationError
from tests.runtime.test_node_execution_authority import setup_authority


pytestmark = [pytest.mark.happy_path, pytest.mark.roundtrip, pytest.mark.determinism]
TYPE = "artifact.raw_requirement@1"


@pytest.fixture
def governed_store(tmp_path):
    authority, contract, _, _ = setup_authority(tmp_path)
    permit = authority.issue_permit(node_id='child', contract=contract)
    authority.begin_node_execution(permit.permit_id)
    (tmp_path / 'schema.json').write_text(
        '{"type":"object","required":["text"],"properties":{"text":{"type":"string"}}}',
        encoding='utf-8',
    )
    registry = ArtifactTypeRegistry(tmp_path, {TYPE: {'schema_ref': 'schema.json'}})
    store = ArtifactStore(authority.staging_dir(permit.permit_id), registry)
    return store, authority, permit.permit_id


def _write(governance, artifact_id: str, text: str, parents=()):
    store, authority, permit_id = governance
    artifact = ArtifactInstance(artifact_id, TYPE, "r", Producer("child", "module.test@1"), {"text": text},
                                Provenance(input_artifact_refs=tuple(parents)))
    return store.write_artifact(artifact, authority=authority, permit_id=permit_id)


def test_multiple_parent_lineage_and_render_order(governed_store) -> None:
    store, _, _ = governed_store
    second = _write(governed_store, "ai.parent.002", "second")
    first = _write(governed_store, "ai.parent.001", "first")
    child = _write(governed_store, "ai.child.001", "child", (second, first))
    tree = build_lineage(store, child)
    assert [item["artifactRef"]["artifactInstanceId"] for item in tree["inputs"]] == ["ai.parent.001", "ai.parent.002"]
    rendered = render_lineage(tree)
    assert rendered.splitlines()[0].startswith("ai.child.001")
    assert rendered == render_lineage(tree)


@pytest.mark.negative
def test_unknown_parent_missing_artifact_and_tamper_fail_closed(governed_store) -> None:
    store, _, _ = governed_store
    missing = ArtifactRef("ai.missing.001", TYPE, "sha256:" + "0" * 64)
    with pytest.raises(ArtifactValidationError):
        _write(governed_store, "ai.child.001", "child", (missing,))
    with pytest.raises(ArtifactValidationError):
        build_lineage(store, "ai.missing.001")


def test_lineage_writer_requires_a_governed_permit(governed_store):
    store, authority, _ = governed_store
    artifact = ArtifactInstance('ai.unauthorized', TYPE, 'r', Producer('child', 'module.test@1'),
                                {'text': 'blocked'}, Provenance())
    with pytest.raises(ValueError, match='PERMIT_REQUIRED'):
        store.write_artifact(artifact)
    with pytest.raises(ValueError, match='PERMIT'):
        store.write_artifact(artifact, authority=authority, permit_id='unknown')
    assert not store.list_artifacts()


@pytest.mark.negative
def test_cycle_is_rejected_even_for_corrupt_store_projection() -> None:
    class Item:
        def __init__(self, name):
            self.id = name; self.status = "fresh"; self.producer = Producer("n", "m@1"); self.provenance = Provenance(); self.ref = type("R", (), {"as_dict": lambda _self: {"artifactInstanceId": name, "artifactType": "artifact.x@1", "contentHash": "sha256:" + "0" * 64}})()
    item = Item("a")
    item.provenance = Provenance(input_artifact_refs=(type("Ref", (), {"artifact_instance_id": "a"})(),))
    class Store:
        def resolve_artifact_ref(self, _value): return item
    with pytest.raises(ArtifactValidationError, match="cycle"):
        build_lineage(Store(), "a")
