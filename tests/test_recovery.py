from pathlib import Path

import pytest

from mechcurve.mechanics import analyze_record
from mechcurve.recovery import crossing, recovery_summary, resolve_policy


def signal(stresses, offset=0):
    return [
        {
            "source_row": i + 3,
            "time_s": float(i),
            "stress_MPa": float(stress),
            "strain_pct": strain,
            "extension_mm": strain,
            "force_N": None,
        }
        for i, stress in enumerate(stresses)
        for strain in [(float(stress) - 2) * 0.004 + (offset if 4 <= i <= 6 else 0)]
    ]


def analyze(stresses, stress=None, maximum_gap=0, offset=0):
    points = signal(stresses, offset)
    opts = {
        "history": "cyclic",
        "recovery": {"max_unload_extrapolation_MPa": maximum_gap},
    }
    if stress is not None:
        opts["recovery"]["reference_stress_MPa"] = stress
    record = analyze_record(points, ["stress_MPa", "strain_pct", "time_s"], {}, opts)
    c = record["cycles"][0]
    assert c["status"] == "complete"
    c["cycle"] = 1
    return c


@pytest.mark.parametrize("reference", [5, 10, 15])
def test_preload_and_unload_endpoint_do_not_enter_assessment(reference):
    c = analyze([2, 11, 26, 80, 52, 18, 4.5, 25, 50], reference)
    assert c["reference_strain_pct"] == 0
    assert c["residual_segment_pp"] == pytest.approx(0.010)
    assert c["matched_residual_pp"] == pytest.approx(0, abs=1e-13)
    assert c["matched_applied_pct"] == pytest.approx((80 - reference) * 0.004)
    assert c["recoverable_pp"] == pytest.approx(c["matched_applied_pct"])
    assert c["recovery_loading_rows"] != c["recovery_unloading_rows"]
    assert c["fully_recoverable"] is True


def test_nominal_program_floor_can_be_unreached_and_never_implies_pass():
    signal_levels = [2, 11, 26, 80, 52, 22, 11.3, 25, 50]
    c = analyze(signal_levels, 10)
    assert c["end_stress_MPa"] == 11.3 and c["fully_recoverable"] is None
    assert c["recoverable_pp"] is None and c["recovery_loading_rows"] == [3, 4]
    estimate = analyze(signal_levels, 10, 1.4)
    assert estimate["recovery_method"] == "extrapolated"
    assert estimate["recovery_extrapolation"]["endpoint_row"] == estimate["end_row"]
    assert estimate["recovery_extrapolation"]["gap_MPa"] == pytest.approx(1.3)
    assert estimate["recovery_unloading_rows"] is None
    assert estimate["matched_residual_pp"] == pytest.approx(0, abs=1e-13)
    assert estimate["fully_recoverable"] is True
    assert analyze(signal_levels, 10, 1.2)["fully_recoverable"] is None


def test_unresolved_stress_and_unobserved_loading_are_unassessed():
    u = analyze([2, 11, 26, 80, 52, 18, 4.5, 25, 50])
    assert u["recovery_reason"] == "reference_stress_unresolved"
    v = analyze([12, 14, 26, 80, 52, 18, 4.5, 25, 50], 10, 3)
    assert v["recovery_reason"] == "first_loading_crossing_unavailable"
    assert v["fully_recoverable"] is None


def test_gap_missing_channel_or_clock_reset_cannot_bridge():
    ps = signal([2, 18])
    assert crossing(ps, 0, 1, 10, 1)["rows"] == [3, 4]
    for key, bad in [("source_row", 5), ("time_s", -1), ("strain_pct", None)]:
        ps[1][key] = bad
        assert crossing(ps, 0, 1, 10, 1) is None
        ps = signal([2, 18])


def test_stress_policy_precedence_and_mixed_stresses_no_pooled_max():
    meta = {"steps": [{"lower_MPa": 5}, {"lower_MPa": 5}]}
    assert resolve_policy(meta)["stress_MPa"] == 5
    assert resolve_policy(meta, {}, {"reference_stress_MPa": 10})["stress_MPa"] == 10
    assert (
        resolve_policy(
            meta,
            {"recovery": {"reference_stress_MPa": 15}},
            {"reference_stress_MPa": 10},
        )["stress_MPa"]
        == 15
    )
    meta["steps"][1]["lower_MPa"] = 10
    assert resolve_policy(meta)["stress_MPa"] is None
    a = analyze([2, 11, 26, 80, 52, 18, 4.5, 25, 50], 5)
    b = analyze([2, 11, 26, 80, 52, 18, 4.5, 25, 50], 10)
    summary = recovery_summary([a, b])
    assert summary["max_fully_recoverable_applied_pct"] is None
    assert [
        g["recovery_reference_stress_MPa"] for g in summary["recovery_by_reference"]
    ] == [5, 10]


def test_negative_residual_outside_limit_fails():
    c = analyze([2, 11, 26, 80, 52, 18, 4.5, 25, 50], 10, offset=-0.04)
    assert c["matched_residual_pp"] == pytest.approx(-0.04)
    assert c["fully_recoverable"] is False


def test_endpoint_false_failure_does_not_leak_into_same_stress_decision():
    c = analyze([2, 11, 26, 80, 52, 25, 13, 30, 50], 15)
    assert c["residual_segment_pp"] > 0.03
    assert c["matched_residual_pp"] == pytest.approx(0, abs=1e-13)
    assert c["fully_recoverable"] is True


def test_short_extrapolation_that_changes_decision_with_window_is_unassessed():
    points = signal([2, 11, 26, 80, 52, 31.3, 21.3, 11.3, 25, 50])
    for i, eps in [(5, 0.146), (6, 0.086), (7, 0.066)]:
        points[i].update(strain_pct=eps, extension_mm=eps)
    record = analyze_record(
        points,
        ["stress_MPa", "strain_pct", "time_s"],
        {},
        {
            "history": "cyclic",
            "recovery": {"reference_stress_MPa": 10, "max_unload_extrapolation_MPa": 2},
        },
    )
    cycle = record["cycles"][0]
    assert cycle["recovery_method"] == "extrapolated"
    assert cycle["matched_residual_pp"] < 0.030
    assert cycle["recovery_reason"] == "extrapolation_threshold_sensitive"
    assert cycle["fully_recoverable"] is None


def test_delivery_and_cache_key_include_recovery_policy(tmp_path):
    import csv
    import json

    from openpyxl import load_workbook

    from mechcurve.locale import tr
    from mechcurve.pipeline import analyze, query

    path = tmp_path / "test.csv"
    points = signal([2, 11, 26, 80, 52, 25, 13, 30, 50])
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["time_s", "extension_mm", "strain_pct", "stress_MPa"]
        )
        writer.writeheader()
        for point in points:
            writer.writerow({k: point[k] for k in writer.fieldnames})

    def run(reference):
        return analyze(
            path,
            tmp_path / "reports",
            {
                "recovery": {"reference_stress_MPa": reference},
                "records": {path.name: {"history": "cyclic"}},
            },
            lang="en",
        )

    report = run(15)
    first = query(report["run"], path.name, cycle=1)
    assert report["recovery_basis"] == "same_stress" and first["fully_recoverable"]
    assert first["recovery_reference_source"] == "batch"
    with (Path(report["run"]) / tr("逐周指标.csv", lang="en")).open(
        encoding="utf-8-sig"
    ) as stream:
        row = next(csv.DictReader(stream))
    assert (
        json.loads(row["recovery_unloading_rows"]) == first["recovery_unloading_rows"]
    )
    workbook = load_workbook(
        report["recovery_workbook"], read_only=True, data_only=True
    )
    evidence = workbook["Cycle evidence"].values
    metrics = dict(zip(next(evidence), next(evidence), strict=True))
    assert metrics["matched_residual_pp"] == pytest.approx(first["matched_residual_pp"])
    workbook.close()

    changed = run(10)
    assert changed["run"] != report["run"]
    assert changed["reuse"]["records"] == 0
    assert query(changed["run"], path.name, cycle=1)["fully_recoverable"] is None


def test_nan_and_bool_edge_cases_in_recovery_and_fit():
    import math

    from mechcurve.axial import branch_work, secant
    from mechcurve.figures import stress_strain_limits
    from mechcurve.mechanics import initial_loading_fit
    from mechcurve.recovery import assess_cycles

    # Bool lower_MPa mixed with 0 must not collide via Python 0 == False
    meta = {"steps": [{"lower_MPa": 0}, {"lower_MPa": False}]}
    assert resolve_policy(meta)["stress_MPa"] is None

    # NaN turn_strain_pct or unload endpoint must never propagate NaN metrics
    pts = signal([2, 11, 26, 80, 52, 18, 4.5, 25, 50])
    cycle = {
        "cycle": 1,
        "status": "complete",
        "start_row": pts[0]["source_row"],
        "turn_row": pts[3]["source_row"],
        "end_row": pts[6]["source_row"],
        "reference_row": pts[0]["source_row"],
        "turn_strain_pct": float("nan"),
    }
    assess_cycles(pts, [cycle], {"stress_MPa": 10.0, "source": "record", "max_unload_extrapolation_MPa": 0})
    assert cycle["recovery_reason"] == "no_positive_applied_strain"
    assert cycle["matched_residual_pp"] is None
    assert cycle["fully_recoverable"] is None

    # NaN unload endpoint reports missing_unload_endpoint (not unreached)
    pts_nan = signal([2, 11, 26, 80, 52, 22, 11.3, 25, 50])
    pts_nan[6]["strain_pct"] = float("nan")
    c2 = {
        "cycle": 1,
        "status": "complete",
        "start_row": pts_nan[0]["source_row"],
        "turn_row": pts_nan[3]["source_row"],
        "end_row": pts_nan[6]["source_row"],
        "reference_row": pts_nan[0]["source_row"],
        "turn_strain_pct": pts_nan[3]["strain_pct"],
    }
    assess_cycles(pts_nan, [c2], {"stress_MPa": 10.0, "source": "record", "max_unload_extrapolation_MPa": 5.0})
    assert c2["recovery_reason"] == "missing_unload_endpoint"

    # Empty points list in initial_loading_fit returns structured missing result
    empty_fit = initial_loading_fit([], [], 0)
    assert empty_fit["modulus_GPa"] is None and empty_fit["n"] == 0

    # Bool area_mm2 or reversal_threshold must raise ValueError
    with pytest.raises(ValueError):
        analyze_record(pts, ["stress_MPa", "strain_pct", "time_s"], {}, {"area_mm2": True})
    with pytest.raises(ValueError):
        analyze_record(pts, ["stress_MPa", "strain_pct", "time_s"], {}, {"reversal_threshold": True})

    # NaN in branch_work, secant, and stress_strain_limits handled safely
    assert branch_work(pts_nan[:7]) is None
    assert secant(pts_nan[0], pts_nan[6]) is None
    limits = stress_strain_limits([pts_nan])
    assert limits is not None and all(math.isfinite(v) for pair in limits for v in pair)
