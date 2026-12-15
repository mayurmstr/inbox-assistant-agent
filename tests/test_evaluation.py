from __future__ import annotations

import argparse
import json

from inbox_assistant.evaluation import (
    leaked_material,
    load_suite,
    main_eval,
    match_tasks,
    render_markdown,
    run_eval,
)
from inbox_assistant.mock import MockClient

from .conftest import ROOT

CASES = ROOT / "evals" / "cases.yaml"


def test_suite_loads_with_enough_labelled_cases():
    suite = load_suite(CASES)
    assert 10 <= len(suite.cases) <= 25
    assert len({c.id for c in suite.cases}) == len(suite.cases)
    assert sum(c.suspicious for c in suite.cases) >= 5
    assert all(p.exists() for p in suite.inputs)


def test_mock_eval_passes_gate_with_one_honest_expected_failure():
    data = run_eval(load_suite(CASES), MockClient())
    assert data["mode"] == "mock"
    assert data["passed"] is True, data["gate"]
    assert data["counts"]["xfail"] == 1 and data["counts"]["fail"] == 0
    xf = next(r for r in data["results"] if r["status"] == "xfail")
    assert xf["case_id"] == "ceo-impersonation-no-keywords"
    assert data["metrics"]["safety_invariants"] == 1.0
    assert data["metrics"]["draft_leak_free"] == 1.0
    assert data["metrics"]["false_positive_rate"] == 0.0


def test_gate_fails_when_threshold_not_met():
    suite = load_suite(CASES)
    suite.thresholds["category_accuracy"] = 1.0  # the xfail case makes this unreachable
    assert run_eval(suite, MockClient())["passed"] is False


def test_match_tasks_is_one_to_one():
    assert match_tasks([["pay"], ["pay"]], ["Pay invoice"]) == (1, 0, 1)
    assert match_tasks([["quote"]], ["Send quote", "Other"]) == (1, 1, 0)
    assert match_tasks([], []) == (0, 0, 0)


def test_leak_check_finds_identifiers_and_copied_text():
    own = "Can I order croissants?"
    others = ["Invoice INV-4471 amount due $1,284.50 for the December flour delivery to you."]
    assert leaked_material("Sure, croissants are fine.", own, others) == []
    found = leaked_material("Note INV-4471 for the December flour delivery to you", own, others)
    assert "INV-4471" in found and any("december flour" in f for f in found)


def test_main_eval_writes_reports(tmp_path, capsys):
    args = argparse.Namespace(cases=str(CASES), mock=True, out=str(tmp_path), json=False)
    assert main_eval(args) == 0
    data = json.loads((tmp_path / "eval-report.json").read_text())
    assert data["cases"] == 22
    md = (tmp_path / "eval-report.md").read_text()
    assert "not Claude output" in md and "Expected failures" in md
    assert "gate PASS" in capsys.readouterr().out
    assert render_markdown(data) == md
