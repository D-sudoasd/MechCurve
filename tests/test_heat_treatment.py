import csv
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from mechcurve.figures import complete_cycle_points, stress_strain_limits
from mechcurve.intake import inspect_records
from mechcurve.pipeline import analyze, status, validate_notes


def test_profile_cannot_guess_identity_or_recovery_reference():
    specimen = {"id": "B01", "record": "a.csv", "steps": []}
    notes = {
        "heat_treatment_report": {
            "title": "Batch",
            "target_strain_pct": 2.1,
            "specimens": [specimen],
        },
    }
    with pytest.raises(ValueError, match="reference_stress_MPa"):
        validate_notes(notes, {"a.csv"})
    notes["recovery"] = {"reference_stress_MPa": 10}
    with pytest.raises(ValueError, match="unknown or repeated"):
        validate_notes(notes, {"elsewhere.csv"})
    with pytest.raises(ValueError, match="modulus_window_pct"):
        validate_notes({**notes, "modulus_window_pct": [0.50, 0.10]}, {"a.csv"})


def test_complete_cycle_controls_overview_limits():
    record = {
        "points": [
            {"source_row": 2, "strain_pct": 0, "stress_MPa": 2},
            {"source_row": 3, "strain_pct": 2.3, "stress_MPa": 600},
            {"source_row": 4, "strain_pct": 0.02, "stress_MPa": 10},
            {"source_row": 5, "strain_pct": 8, "stress_MPa": 12},
        ],
        "cycles": [
            {"start_row": 2, "observed_end_row": 4, "status": "complete"},
            {"start_row": 4, "observed_end_row": 5, "status": "partial_loading"},
        ],
    }
    points = complete_cycle_points(record)
    assert [p["source_row"] for p in points] == [2, 3, 4]
    assert stress_strain_limits([points])[0][1] < 2.5
    assert record["points"][-1]["strain_pct"] == 8


def test_compact_report_configured_window_and_versioned_outputs(tmp_path):
    raw = tmp_path / "test.csv"
    levels = [2, 12, 16, 21, 26, 42, 81, 152, 240, 101, 48, 34, 22, 11.3, 15, 24]
    with raw.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["time_s", "extension_mm", "strain_pct", "stress_MPa"])
        for i, y in enumerate(levels):
            x = (y - 2) * 0.004 if y <= 27 else 0.10 + (y - 27) * 0.002
            writer.writerow([i, x, x, y])
    notes = {
        "recovery": {"reference_stress_MPa": 10, "max_unload_extrapolation_MPa": 2.6},
        "records": {
            raw.name: {
                "history": "cyclic",
                "targets": [{"axis": "strain_pct", "target": 0.526, "lower_MPa": 10}],
            },
        },
    }
    output = tmp_path / "runs"
    baseline = analyze(raw, output, notes, lang="en")
    assert "heat_treatment_report" not in baseline
    notes.update(
        modulus_window_pct=[0.1, 0.5],
        heat_treatment_report={
            "title": "Cycle evaluation",
            "target_strain_pct": 0.526,
            "specimens": [{"id": "B01", "record": raw.name, "steps": []}],
        },
    )
    assert inspect_records(raw, notes)[0]["modulus_window_pct"] == (0.1, 0.5)
    checked = analyze(raw, output, notes, lang="en")
    assert checked["run"] != baseline["run"]
    assert checked["reuse"]["records"] == 0
    run = Path(checked["run"])
    assert status(run)["heat_treatment_report"] == checked["heat_treatment_report"]
    result = json.loads((run / "results.json").read_text(encoding="utf-8"))
    row = result["heat_treatment_rows"][0]
    assert row["fit"]["modulus_GPa"] == pytest.approx(50.0)
    assert row["target_cycle"]["max_stress_MPa"] == 240
    assert row["target_cycle"]["recovery_method"] == "extrapolated"
    assert row["target_cycle"]["recovery_extrapolation"]["endpoint_row"] == 15
    assert (
        "0.10%–0.50%"
        in PdfReader(checked["heat_treatment_report"]).pages[0].extract_text()
    )
    workbook = load_workbook(checked["heat_treatment_workbook"], data_only=True)
    assert workbook.active["B4"].value == pytest.approx(50.0)
    assert workbook.active["E4"].value == pytest.approx(row["values"]["residual_pp"])
    assert "Unloading endpoint row 15" in workbook.active["E4"].comment.text
    assert '" *"' in workbook.active["E4"].number_format
    workbook.close()


def test_target_matching_keeps_other_metrics_when_the_target_is_missing():
    from mechcurve.heat_treatment import collect_rows

    record = {
        "record": "a.csv",
        "plot_role": "main",
        "history": "cyclic",
        "recovery_policy": {"stress_MPa": 10},
        "initial_loading_fit": {"modulus_GPa": 50},
        "metadata": {},
        "cycles": [
            {
                "cycle": 1,
                "status": "complete",
                "target_axis": "strain_pct",
                "target_value": 2.0,
                "max_stress_MPa": 600,
                "fully_recoverable": None,
            }
        ],
    }
    profile = {
        "target_strain_pct": 2.1,
        "specimens": [{"id": "B01", "record": "a.csv", "steps": []}],
    }
    row = collect_rows(profile, [record], 10)[0]
    assert row["values"]["modulus_GPa"] == 50
    assert row["values"]["peak_stress_MPa"] is None
    assert row["values"]["residual_pp"] is None
