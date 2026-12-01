"""Keep documented synthetic examples aligned with the structural contracts."""

import json
import re
from pathlib import Path

from app.modules.automation.manifest import parse_manifest
from app.modules.automation.rule_spec import parse_rule, rule_hash

ROOT = Path(__file__).resolve().parents[4]


def _json_examples(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    return [json.loads(block) for block in re.findall(r"~~~json\n(.*?)\n~~~", text, re.DOTALL)]


def test_documented_rule_examples_match_machine_schema():
    examples = _json_examples(ROOT / "PRPs/automation-engine/rule-execution.md")
    assert len(examples) == 2
    for example in examples:
        assert parse_rule(example).schema_version == 1
        assert len(rule_hash(example)) == 64


def test_documented_source_candidate_is_structural_only():
    examples = _json_examples(
        ROOT / "docs/data-sources/decisions/automation-engine-data-source-decision.md"
    )
    assert len(examples) == 1
    candidate = parse_manifest(examples[0])
    assert candidate.lifecycle == "candidate"
    assert candidate.approval_ref is None
