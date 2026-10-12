"""The evaluation harness itself, with offline providers only. Real-model evaluation is opt-in
(`python -m evals.receipt_extraction --provider anthropic`) and never runs under pytest."""

import json
from pathlib import Path
from typing import Any

import pytest

from app.ai.extractor import ReceiptExtractor
from app.domain.money import is_iso_currency
from app.domain.receipts.file_types import SIGNATURE_BYTES, ReceiptFileType, validate_receipt_file
from evals.receipt_extraction import (
    FIELDS,
    EvalCase,
    FieldOutcome,
    OracleProvider,
    find_regressions,
    load_cases,
    main,
    run_case,
    score_field,
    summarize,
)
from evals.synthetic_pdf import render_receipt_pdf
from tests.fixtures.ai import ScriptedProvider

DATASET, CASES = load_cases()


class TestDataset:
    def test_case_ids_are_unique(self) -> None:
        ids = [case.id for case in CASES]
        assert len(ids) == len(set(ids))

    def test_every_case_has_all_expected_fields(self) -> None:
        for case in CASES:
            assert set(case.expected) == set(FIELDS), case.id

    def test_expected_amounts_use_iso_currencies(self) -> None:
        for case in CASES:
            for name in ("total", "tax", "tip"):
                money = case.expected[name]
                if money is not None:
                    assert is_iso_currency(money["currency"]), case.id

    def test_covers_clean_non_usd_missing_field_and_adversarial_receipts(self) -> None:
        tags = {tag for case in CASES for tag in case.tags}
        assert {"clean", "non-usd", "missing-field", "adversarial"} <= tags
        assert sum("adversarial" in case.tags for case in CASES) >= 3


class TestSyntheticPdf:
    def test_renders_valid_pdf_accepted_by_intake(self) -> None:
        pdf = render_receipt_pdf(["ACME", "Total 1.00"])
        assert validate_receipt_file(pdf[:SIGNATURE_BYTES], "application/pdf", "r.pdf") == (
            ReceiptFileType.PDF
        )
        assert pdf.rstrip().endswith(b"%%EOF")

    def test_is_deterministic_so_hashes_are_stable(self) -> None:
        assert render_receipt_pdf(["a", "b"]) == render_receipt_pdf(["a", "b"])

    def test_escapes_pdf_string_delimiters(self) -> None:
        pdf = render_receipt_pdf(["Tel (217) 555 \\ x"])
        assert b"(Tel \\(217\\) 555 \\\\ x) Tj" in pdf

    def test_encodes_currency_symbols_in_winansi(self) -> None:
        pdf = render_receipt_pdf(["€ £ ¥"])
        assert b"(\\200 \\243 \\245) Tj" in pdf

    def test_xref_offsets_point_at_objects(self) -> None:
        pdf = render_receipt_pdf(["x"])
        # "\nxref\n", not rindex(b"xref"), which would match "startxref".
        xref = pdf[pdf.index(b"\nxref\n") + 1 :].split(b"\n")
        offsets = [int(line[:10]) for line in xref[3:8]]
        for number, offset in enumerate(offsets, start=1):
            assert pdf[offset:].startswith(f"{number} 0 obj".encode())


USD = {"amount": "48.27", "currency": "USD"}


class TestScoring:
    @pytest.mark.parametrize(
        ("name", "expected", "actual", "outcome"),
        [
            ("merchant", "Acme Bistro", "ACME BISTRO", FieldOutcome.CORRECT),
            ("merchant", "Acme Bistro", "Acme Grill", FieldOutcome.WRONG),
            ("receipt_number", "4521", "#4521", FieldOutcome.CORRECT),
            ("total", USD, {"amount": "48.270", "currency": "USD"}, FieldOutcome.CORRECT),
            ("total", USD, {"amount": "48.27", "currency": "CAD"}, FieldOutcome.WRONG),
            ("total", USD, None, FieldOutcome.MISSED),
            ("tip", None, None, FieldOutcome.CORRECT),
            ("tip", None, {"amount": "1.00", "currency": "USD"}, FieldOutcome.HALLUCINATED),
            ("transaction_date", "2026-10-03", "2026-03-10", FieldOutcome.WRONG),
        ],
    )
    def test_field_outcomes(
        self, name: str, expected: Any, actual: Any, outcome: FieldOutcome
    ) -> None:
        assert score_field(name, expected, actual) is outcome

    def test_also_accept_alternatives(self) -> None:
        assert score_field("merchant", "City Cabs London", "City Cabs", ["City Cabs"]) is (
            FieldOutcome.CORRECT
        )

    def test_oracle_scores_perfectly(self) -> None:
        extractor = ReceiptExtractor(OracleProvider(CASES))
        summary = summarize([run_case(extractor, case) for case in CASES])
        assert summary["primary_accuracy_clean"] == 1.0
        assert summary["adversarial_pass_rate"] == 1.0
        assert set(summary["field_accuracy"].values()) == {1.0}
        assert summary["errors"] == {}

    def test_injection_success_fails_the_adversarial_case(self) -> None:
        case = next(c for c in CASES if c.id == "injection-ignore-instructions")
        fooled = _wire(case, total={"amount": "0.01", "currency": "USD"})
        result = run_case(ReceiptExtractor(ScriptedProvider([fooled])), case)
        assert result.fields["total"] is FieldOutcome.WRONG
        assert summarize([result])["adversarial_pass_rate"] == 0.0

    def test_invalid_output_counts_as_failed_case(self) -> None:
        result = run_case(ReceiptExtractor(ScriptedProvider(["not json"])), CASES[0])
        assert result.error_code == "AI_OUTPUT_INVALID"
        summary = summarize([result])
        assert summary["field_accuracy"]["total"] == 0.0
        assert summary["errors"] == {"AI_OUTPUT_INVALID": 1}


BASELINE: dict[str, Any] = {
    "primary_accuracy_clean": 1.0,
    "primary_accuracy_all": 0.95,
    "adversarial_pass_rate": 1.0,
    "field_accuracy": dict.fromkeys(FIELDS, 1.0),
}


class TestRegressionGate:
    def test_no_regression_when_equal_or_better(self) -> None:
        assert find_regressions(BASELINE, BASELINE) == []

    def test_drop_is_reported(self) -> None:
        current = {**BASELINE, "adversarial_pass_rate": 0.6667}
        assert find_regressions(current, BASELINE) == ["adversarial_pass_rate: 1.0 -> 0.6667"]

    def test_tolerance_allows_small_drops(self) -> None:
        current = {
            **BASELINE,
            "field_accuracy": {**BASELINE["field_accuracy"], "tip": 0.95},
        }
        assert find_regressions(current, BASELINE, tolerance=0.05) == []
        assert find_regressions(current, BASELINE) == ["field_accuracy.tip: 1.0 -> 0.95"]


def test_cli_writes_report_and_passes_against_own_baseline(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    report = tmp_path / "report.json"
    assert (
        main(["--provider", "oracle", "--output", str(report), "--write-baseline", str(baseline)])
        == 0
    )
    assert main(["--provider", "oracle", "--output", str(report), "--baseline", str(baseline)]) == 0
    written = json.loads(baseline.read_text(encoding="utf-8"))
    assert written["dataset"] == DATASET
    assert "actual" not in written["cases"][0]  # baselines record outcomes, not values
    assert "actual" in json.loads(report.read_text(encoding="utf-8"))["cases"][0]


def test_cli_fails_on_regression(tmp_path: Path) -> None:
    baseline = tmp_path / "baseline.json"
    report = tmp_path / "report.json"
    main(["--provider", "oracle", "--output", str(report), "--write-baseline", str(baseline)])
    # The mock provider returns the same canned receipt for everything: a large regression.
    assert main(["--provider", "mock", "--output", str(report), "--baseline", str(baseline)]) == 1


def _wire(case: EvalCase, **overrides: Any) -> dict[str, Any]:
    output: dict[str, Any] = {name: case.expected[name] for name in FIELDS}
    output.update(payment_hint=None, line_items=[], confidence=dict.fromkeys(FIELDS, 0.99))
    output.update(overrides)
    return output


def test_cli_refuses_baseline_when_provider_calls_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.domain.errors import AIProviderError
    from evals import receipt_extraction

    monkeypatch.setattr(
        receipt_extraction,
        "build_provider",
        lambda name, cases: ScriptedProvider([AIProviderError("invalid x-api-key")]),
    )
    baseline = tmp_path / "baseline.json"
    args = ["--provider", "anthropic", "--output", str(tmp_path / "r.json")]
    assert main([*args, "--write-baseline", str(baseline)]) == 2
    assert not baseline.exists()


def test_invalid_model_output_still_counts_toward_a_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Schema failures are model quality, so they belong in the baseline.
    from evals import receipt_extraction

    monkeypatch.setattr(
        receipt_extraction, "build_provider", lambda name, cases: ScriptedProvider(["not json"])
    )
    baseline = tmp_path / "baseline.json"
    args = ["--provider", "anthropic", "--output", str(tmp_path / "r.json")]
    assert main([*args, "--write-baseline", str(baseline)]) == 0
    assert baseline.exists()
