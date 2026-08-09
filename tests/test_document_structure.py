from __future__ import annotations

import unittest

from mining_qa.document_structure import (
    build_document_structure,
    enumerate_children,
)
from mining_qa.structure_parsing import (
    extract_cross_references,
    normalize_structure_number,
    parse_line_start_heading,
)
from mining_qa.kb_build_utils import infer_clause_no, split_clause_like_text
from mining_qa.kb_rebuild import structural_units_from_pages


def governed_payload(lines: list[str]) -> dict:
    return {
        "document_id": "synthetic-document",
        "bibliographic": {"standard_code": "DZ/T 0000-2099"},
        "pages": [
            {
                "standard_page": 1,
                "source_global_page": 101,
                "source_page_json": "private/page0101.json",
                "lines": [
                    {
                        "index": index,
                        "text": text,
                        "score": 0.99,
                        "box": [100, 100 + index * 30, 900, 125 + index * 30],
                    }
                    for index, text in enumerate(lines)
                ],
            }
        ],
    }


class StructureParsingTests(unittest.TestCase):
    def test_number_normalisation_does_not_rewrite_source(self) -> None:
        source = "Ｃ． １０ 标题"
        match = parse_line_start_heading(source)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.normalized_number, "C.10")
        self.assertEqual(source, "Ｃ． １０ 标题")
        self.assertEqual(normalize_structure_number("Ｅ．１． １１．１"), "E.1.11.1")

    def test_spaced_and_unspaced_headings_are_equivalent(self) -> None:
        variants = ("C. 10 可行性评价", "C．10 可行性评价", "C.10可行性评价")
        matches = [parse_line_start_heading(value) for value in variants]
        self.assertTrue(all(match and match.reliable for match in matches))
        self.assertEqual(
            {match.normalized_number for match in matches if match},
            {"C.10"},
        )
        nested = parse_line_start_heading("E.1. 11.1 地质可靠程度参数")
        self.assertEqual(nested.normalized_number if nested else None, "E.1.11.1")

    def test_inline_reference_is_not_a_heading(self) -> None:
        source = "根据报告类型，参考附录 A.15、附录B.15 或附录 C.15 中的要求。"
        self.assertIsNone(parse_line_start_heading(source))
        self.assertEqual(
            [item.normalized_number for item in extract_cross_references(source)],
            ["A.15", "B.15", "C.15"],
        )
        self.assertIsNone(parse_line_start_heading("附录 C.15 中规定了附件要求。"))

    def test_table_and_figure_titles_have_distinct_roles(self) -> None:
        table = parse_line_start_heading("表 C.1 分类表")
        figure = parse_line_start_heading("图 C． 2 转换关系图")
        self.assertEqual(table.role if table else None, "table_heading")
        self.assertEqual(figure.role if figure else None, "figure_heading")
        numeric_cell = parse_line_start_heading("1. 01 ~1.30")
        self.assertFalse(numeric_cell.reliable if numeric_cell else True)


class DocumentStructureTests(unittest.TestCase):
    def test_build_and_enumerate_ignores_cross_reference_duplicates(self) -> None:
        payload = governed_payload(
            [
                "附录 A(资料性附录)",
                "A.1 第一主题",
                "内容参见 C.1。",
                "A. 2 第二主题",
                "附录 C(资料性附录)",
                "C.1 第一章",
                "C. 2 第二章",
                "正文参考附录 C.2，但这不是第二个标题。",
            ]
        )
        structure = build_document_structure(
            payload,
            expected_top_levels={"A": ("A.1", "A.2"), "C": ("C.1", "C.2")},
        )
        result = enumerate_children(
            structure,
            "附录C",
            expected_numbers=("C.1", "C.2"),
        )
        self.assertTrue(result["complete"])
        self.assertEqual(
            [item["clause_no"] for item in result["items"]],
            ["C.1", "C.2"],
        )
        cross_refs = [
            node
            for node in structure.nodes
            if node.node_role == "cross_reference" and node.reference_target == "C.2"
        ]
        self.assertEqual(len(cross_refs), 1)
        self.assertNotEqual(cross_refs[0].node_role, "heading")

    def test_missing_and_duplicate_headings_are_reported(self) -> None:
        payload = governed_payload(
            [
                "附录 C(资料性附录)",
                "C.1 第一章",
                "C.3 第三章",
                "C.3 重复第三章",
            ]
        )
        structure = build_document_structure(
            payload,
            expected_top_levels={"C": ("C.1", "C.2", "C.3")},
        )
        kinds = {item.anomaly_type for item in structure.anomalies}
        self.assertIn("duplicate_heading", kinds)
        self.assertIn("missing_expected_heading", kinds)
        self.assertFalse(
            enumerate_children(
                structure,
                "附录C",
                expected_numbers=("C.1", "C.2", "C.3"),
            )["complete"]
        )

    def test_nested_parent_and_source_order_are_deterministic(self) -> None:
        payload = governed_payload(
            [
                "附录 E(资料性附录)",
                "E.1 主章",
                "E.1.11 子章",
                "E.1. 11.1 孙章",
            ]
        )
        first = build_document_structure(payload)
        second = build_document_structure(payload)
        headings = [node for node in first.nodes if node.node_role == "heading"]
        self.assertEqual(headings[-1].clause_no, "E.1.11.1")
        self.assertEqual(headings[-1].parent_clause_no, "E.1.11")
        self.assertEqual(
            [node.node_id for node in first.nodes],
            [node.node_id for node in second.nodes],
        )


class KnowledgeBuildStructureTests(unittest.TestCase):
    def test_governed_splitter_recovers_spaced_heading_without_splitting_reference(self) -> None:
        text = "\n".join(
            (
                "C.9.11 资源储量估算结果",
                "本节内容参考附录 C.15，但不是新标题。",
                "C. 10 可行性评价",
                "评价内容。",
                "C.11 结论",
                "结论内容。",
            )
        )

        chunks = split_clause_like_text(text)

        self.assertEqual(
            [item["clause_no"] for item in chunks],
            ["C.9.11", "C.10", "C.11"],
        )
        self.assertIn("参考附录 C.15", chunks[0]["text"])
        self.assertNotIn("C. 10 可行性评价", chunks[0]["text"])
        self.assertEqual(infer_clause_no("Ｅ．１． １１．１ 参数"), "E.1.11.1")

    def test_page_builder_uses_the_same_heading_only_boundary(self) -> None:
        pages = [
            {
                "page_no": 24,
                "source_ref": "private-page-24.json",
                "clean_text": "\n".join(
                    (
                        "C.9.11 资源储量估算结果",
                        "参考附录 C.15 的规定。",
                        "C. 10 可行性评价",
                        "评价内容。",
                        "表 C.1 成果汇总表",
                        "表格内容。",
                    )
                ),
            }
        ]

        units = structural_units_from_pages(
            "synthetic-document", pages, "parsed_from_ocr"
        )

        self.assertEqual(
            [(item["unit_type"], item["clause_no"]) for item in units],
            [
                ("clause", "C.9.11"),
                ("clause", "C.10"),
                ("table_heading", "C.1"),
            ],
        )
        self.assertIn("参考附录 C.15", units[0]["raw_text"])


if __name__ == "__main__":
    unittest.main()
