from unittest.mock import MagicMock
from datalayer.metadata_setup.types import ColumnFingerprint, EvidenceBundle, SchemaMetadata
from datalayer.metadata_setup.inference.hybrid_hypothesizer import HybridHypothesizer
from datalayer.metadata_setup.ledger.models import Claim, PiiClass


def test_hybrid_all_confident():
    # Setup mocks
    heuristic_mock = MagicMock()
    llm_mock = MagicMock()

    # Bundle setup
    schema = SchemaMetadata(tables=[])
    fp1 = ColumnFingerprint(
        table="t",
        name="c1",
        declared_type="TEXT",
        row_count=10,
        null_count=0,
        distinct_count=10,
        primary_key=False,
    )
    fp2 = ColumnFingerprint(
        table="t",
        name="c2",
        declared_type="TEXT",
        row_count=10,
        null_count=0,
        distinct_count=10,
        primary_key=False,
    )
    bundle = EvidenceBundle(
        schema=schema, fingerprints=[fp1, fp2], inclusion_dependencies=[]
    )

    # Heuristic returns high-confidence claims (>= 0.7)
    claim1 = Claim(
        target="t.c1",
        attributes={"semantic_type": "email"},
        confidence=0.9,
        evidence=[],
        pii_class=PiiClass.NONE,
    )
    claim2 = Claim(
        target="t.c2",
        attributes={"semantic_type": "identifier"},
        confidence=0.8,
        evidence=[],
        pii_class=PiiClass.NONE,
    )
    heuristic_mock.hypothesize.return_value = [claim1, claim2]

    hybrid = HybridHypothesizer(
        llm_hypothesizer=llm_mock,
        heuristic_hypothesizer=heuristic_mock,
        threshold=0.7,
    )

    result = hybrid.hypothesize(bundle)

    # Assert
    assert len(result) == 2
    heuristic_mock.hypothesize.assert_called_once_with(bundle)
    llm_mock.hypothesize.assert_not_called()
    assert result == [claim1, claim2]


def test_hybrid_with_fallback():
    heuristic_mock = MagicMock()
    llm_mock = MagicMock()

    schema = SchemaMetadata(tables=[])
    fp1 = ColumnFingerprint(
        table="t",
        name="c1",
        declared_type="TEXT",
        row_count=10,
        null_count=0,
        distinct_count=10,
        primary_key=False,
    )
    fp2 = ColumnFingerprint(
        table="t",
        name="c2",
        declared_type="TEXT",
        row_count=10,
        null_count=0,
        distinct_count=10,
        primary_key=False,
    )
    bundle = EvidenceBundle(
        schema=schema, fingerprints=[fp1, fp2], inclusion_dependencies=[]
    )

    # Heuristic returns one high-confidence, one low-confidence (< 0.7)
    claim1 = Claim(
        target="t.c1",
        attributes={"semantic_type": "email"},
        confidence=0.9,
        evidence=[],
        pii_class=PiiClass.NONE,
    )
    claim2 = Claim(
        target="t.c2",
        attributes={"semantic_type": "free_text"},
        confidence=0.3,
        evidence=[],
        pii_class=PiiClass.NONE,
    )
    heuristic_mock.hypothesize.return_value = [claim1, claim2]

    # LLM returns a claim for the low-confidence one
    llm_claim = Claim(
        target="t.c2",
        attributes={"semantic_type": "city"},
        confidence=0.65,
        evidence=[],
        pii_class=PiiClass.NONE,
    )
    llm_mock.hypothesize.return_value = [llm_claim]

    hybrid = HybridHypothesizer(
        llm_hypothesizer=llm_mock,
        heuristic_hypothesizer=heuristic_mock,
        threshold=0.7,
    )

    result = hybrid.hypothesize(bundle)

    # Verify heuristic is called
    heuristic_mock.hypothesize.assert_called_once_with(bundle)

    # Verify LLM is called with a bundle containing only t.c2
    llm_mock.hypothesize.assert_called_once()
    called_bundle = llm_mock.hypothesize.call_args[0][0]
    assert len(called_bundle.fingerprints) == 1
    assert called_bundle.fingerprints[0].target == "t.c2"

    # Verify merging: c1 kept heuristic, c2 replaced by LLM
    claims_by_target = {c.target: c for c in result}
    assert claims_by_target["t.c1"] == claim1
    assert claims_by_target["t.c2"] == llm_claim
