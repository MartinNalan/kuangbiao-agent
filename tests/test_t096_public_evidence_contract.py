from __future__ import annotations

import unittest

from pydantic import ValidationError

from mining_qa.evidence_contract import (
    assess_target_coverage,
    normalize_clause_no,
    source_matches_reference,
)
from mining_qa.retrieval_planner import EvidenceReference, QueryVariant
from mining_qa.schemas import (
    EvidenceBundleResponse,
    EvidenceRequest,
    KnowledgeSnapshot,
    Source,
)


SYNTHETIC_STANDARD = "SYN/T 9001-2099"


def synthetic_source(
    *,
    standard_no: str = SYNTHETIC_STANDARD,
    chapter: str = "1.2.3",
    retrieval_suffix: str = "alpha",
) -> Source:
    return Source(
        document_id="synthetic-document-alpha",
        retrieval_unit_id=f"synthetic-retrieval-{retrieval_suffix}",
        content_unit_ids=[f"synthetic-content-{retrieval_suffix}"],
        title="合成规范甲",
        standard_no=standard_no,
        chapter=chapter,
        section_path="合成章节",
        quote="1.2.3 合成直接证据，仅用于公开合同测试。",
        source_type="local_kb",
        text_access="pdf_text",
        validation_status="approved_for_service",
        effective_status="current",
    )


def synthetic_target(*, unique_ref_matches: bool = False) -> QueryVariant:
    return QueryVariant(
        target="合成目标甲",
        query="核对合成规范甲的合成条款",
        required_refs=(
            EvidenceReference(
                standard_no=SYNTHETIC_STANDARD,
                clause_no="1.2.3",
            ),
        ),
        unique_ref_matches=unique_ref_matches,
    ).with_contract(1)


class T096PublicEvidenceContractTests(unittest.TestCase):
    def test_ready_bundle_requires_the_minimum_snapshot_identity(self) -> None:
        with self.assertRaises(ValidationError):
            KnowledgeSnapshot.model_validate(
                {
                    "evidence_runtime_id": "synthetic-runtime-v1",
                    "evidence_contract_version": "1.1",
                }
            )
        with self.assertRaises(ValidationError):
            EvidenceBundleResponse(
                request_id="synthetic-request",
                trace_id="synthetic-trace",
                session_id="synthetic-session",
                question="合成问题",
                retrieval_question="合成检索问题",
                status="ready",
                answerable=True,
            )

    def test_evidence_request_rejects_unknown_fields(self) -> None:
        with self.assertRaises(ValidationError):
            EvidenceRequest.model_validate(
                {
                    "question": "合成问题",
                    "unexpected_field": "must be rejected",
                }
            )

    def test_wrong_standard_or_clause_does_not_cover_a_target(self) -> None:
        target = synthetic_target()
        for source in (
            synthetic_source(standard_no="SYN/T 9002-2099"),
            synthetic_source(chapter="9.9"),
        ):
            with self.subTest(standard_no=source.standard_no, chapter=source.chapter):
                assessment = assess_target_coverage((target,), [source])
                self.assertFalse(assessment.all_required_covered)
                self.assertEqual(assessment.coverage[0].status, "missing")
                self.assertEqual(assessment.coverage[0].covered_source_indices, [])

    def test_duplicate_source_cannot_satisfy_a_unique_reference(self) -> None:
        target = synthetic_target(unique_ref_matches=True)
        source = synthetic_source()
        duplicate = source.model_copy(deep=True)
        assessment = assess_target_coverage((target,), [source, duplicate])
        self.assertFalse(assessment.all_required_covered)
        self.assertEqual(assessment.coverage[0].status, "missing")
        self.assertEqual(assessment.coverage[0].covered_source_indices, [])

    def test_clause_normalization_preserves_the_complete_hierarchy(self) -> None:
        self.assertEqual(normalize_clause_no("第１． ２。３条"), "1.2.3")
        reference = EvidenceReference(
            standard_no="SYN／T ９００１－２０９９",
            clause_no="第１．２．３条",
        )
        self.assertTrue(
            source_matches_reference(
                synthetic_source(chapter="１。 ２．３"),
                reference,
            )
        )
        self.assertFalse(
            source_matches_reference(
                synthetic_source(chapter="1.2"),
                reference,
            )
        )


if __name__ == "__main__":
    unittest.main()
