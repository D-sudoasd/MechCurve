"""Same-stress recovery for cyclic acquisitions, with source-row evidence."""

import math
from collections import defaultdict
from itertools import pairwise

RESIDUAL_THRESHOLD_PP = 0.03
TAIL_WINDOW_MPA = 20.0


def validate_options(options):
    keys = {"reference_stress_MPa", "max_unload_extrapolation_MPa"}
    if not isinstance(options, dict) or options.keys() - keys:
        raise ValueError(
            "recovery requires reference_stress_MPa and/or max_unload_extrapolation_MPa"
        )
    for key, value in options.items():
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"recovery.{key} must be finite and nonnegative, in MPa")


def resolve_policy(meta, record=None, batch=None):
    record, batch = record or {}, batch or {}
    local = record.get("recovery", {})
    validate_options(local)
    validate_options(batch)
    policy = {
        "stress_MPa": None,
        "source": None,
        "max_unload_extrapolation_MPa": local.get(
            "max_unload_extrapolation_MPa", batch.get("max_unload_extrapolation_MPa", 0)
        ),
    }
    for scope, options in (("record", local), ("batch", batch)):
        if "reference_stress_MPa" in options:
            policy.update(stress_MPa=options["reference_stress_MPa"], source=scope)
            return policy
    steps = record.get("targets", meta.get("steps", []))
    if steps and all(
        type(s.get("lower_MPa")) in (int, float)
        and math.isfinite(s["lower_MPa"])
        and s["lower_MPa"] >= 0
        for s in steps
    ):
        levels = {float(s["lower_MPa"]) for s in steps}
        if len(levels) == 1:
            policy.update(
                stress_MPa=steps[0]["lower_MPa"],
                source="notes_targets" if "targets" in record else "instrument_program",
            )
    return policy


def fully_recoverable(status, residual_pp):
    if status != "complete" or residual_pp is None or not math.isfinite(residual_pp):
        return None
    # Decimal input often goes through floating point unit conversion. Treat
    # numerical noise at a difference of 1e-12 pp as equality, not a pass.
    return round(abs(residual_pp), 12) < RESIDUAL_THRESHOLD_PP


def crossing(points, start, stop, stress, direction):
    """Find the first directed same-stress crossing within an observed branch."""
    for index in range(start, stop):
        a, b = points[index], points[index + 1]
        if b["source_row"] != a["source_row"] + 1:
            continue
        if (
            a["time_s"] is not None
            and b["time_s"] is not None
            and b["time_s"] < a["time_s"]
        ):
            continue
        s1, s2 = a["stress_MPa"], b["stress_MPa"]
        e1, e2 = a["strain_pct"], b["strain_pct"]
        if any(v is None or not math.isfinite(v) for v in (s1, s2, e1, e2)):
            continue
        if s1 != s2 and direction * s1 <= direction * stress <= direction * s2:
            return {
                "stress_MPa": stress,
                "strain_pct": e1 + (e2 - e1) * (stress - s1) / (s2 - s1),
                "rows": [a["source_row"], b["source_row"]],
            }
    return None


def unloading_value(points, start, stop, policy):
    stress = policy["stress_MPa"]
    measured = crossing(points, start, stop, stress, -1)
    if measured is not None:
        return measured["strain_pct"], measured["rows"], "interpolated", None, None
    end = points[stop]
    end_stress, end_strain = end["stress_MPa"], end["strain_pct"]
    if (
        end_stress is None
        or end_strain is None
        or not math.isfinite(end_stress)
        or not math.isfinite(end_strain)
    ):
        return None, None, None, None, "missing_unload_endpoint"
    gap = end_stress - stress
    if not 0 < gap <= policy["max_unload_extrapolation_MPa"]:
        return None, None, None, None, "unloading_did_not_reach_reference"
    # An apparent missing bracket inside the stress range can be a missing
    # strain value or a discontinuity. It is not an extrapolation case.
    tail_points = points[start : stop + 1]
    if any(
        p["stress_MPa"] is None
        or not math.isfinite(p["stress_MPa"])
        or p["strain_pct"] is None
        or not math.isfinite(p["strain_pct"])
        or p["stress_MPa"] <= stress
        for p in tail_points
    ):
        return None, None, None, None, "unloading_evidence_incomplete"
    if any(
        b["source_row"] != a["source_row"] + 1
        or (
            a["time_s"] is not None
            and b["time_s"] is not None
            and b["time_s"] < a["time_s"]
        )
        for a, b in pairwise(tail_points)
    ):
        return None, None, None, None, "unloading_evidence_incomplete"

    slope_points = [
        crossing(points, start, stop, end_stress + width, -1)
        for width in (TAIL_WINDOW_MPA, TAIL_WINDOW_MPA / 2)
    ]
    if any(p is None or p["strain_pct"] <= end_strain for p in slope_points):
        return None, None, None, None, "unloading_tail_slope_unavailable"
    estimates = [
        end_strain - gap * (p["strain_pct"] - end_strain) / width
        for p, width in zip(
            slope_points, (TAIL_WINDOW_MPA, TAIL_WINDOW_MPA / 2), strict=True
        )
    ]
    evidence = {
        "endpoint_row": end["source_row"],
        "endpoint_stress_MPa": end_stress,
        "endpoint_strain_pct": end_strain,
        "gap_MPa": gap,
        "slope_point": slope_points[0],
        "sensitivity_point": slope_points[1],
        "sensitivity_unload_strain_pct": estimates[1],
    }
    return estimates[0], None, "extrapolated", evidence, None


def assess_cycles(points, cycles, policy):
    if not cycles:
        return
    loc = {p["source_row"]: i for i, p in enumerate(points)}
    first = cycles[0]
    stress = policy["stress_MPa"]
    load = None
    if stress is not None and first["turn_row"] is not None:
        load = crossing(
            points, loc[first["start_row"]], loc[first["turn_row"]], stress, 1
        )
    for c in cycles:
        c.update(
            recovery_reference_stress_MPa=stress,
            recovery_reference_source=policy["source"],
            recovery_loading_strain_pct=load["strain_pct"] if load else None,
            recovery_loading_rows=load["rows"] if load else None,
            recovery_unloading_strain_pct=None,
            recovery_unloading_rows=None,
            recovery_extrapolation=None,
            recovery_method=None,
            recovery_reason=None,
            matched_applied_pct=None,
            matched_residual_pp=None,
            recoverable_pp=None,
            recovery_pct=None,
            fully_recoverable=None,
            residual_threshold_pp=RESIDUAL_THRESHOLD_PP,
        )
        if c["status"] != "complete":
            reason = "incomplete_cycle"
        elif stress is None:
            reason = "reference_stress_unresolved"
        elif c["reference_row"] != first["reference_row"]:
            reason = "acquisition_discontinuity"
        elif load is None:
            reason = "first_loading_crossing_unavailable"
        elif (
            c["turn_strain_pct"] is None
            or not math.isfinite(c["turn_strain_pct"])
            or c["turn_strain_pct"] <= load["strain_pct"]
        ):
            reason = "no_positive_applied_strain"
        else:
            unload, rows, method, extrapolation, reason = unloading_value(
                points, loc[c["turn_row"]], loc[c["end_row"]], policy
            )
            if unload is not None:
                applied = c["turn_strain_pct"] - load["strain_pct"]
                recovered = c["turn_strain_pct"] - unload
                residual = unload - load["strain_pct"]
                decision = fully_recoverable(c["status"], residual)
                if extrapolation is not None and decision != fully_recoverable(
                    c["status"],
                    extrapolation["sensitivity_unload_strain_pct"] - load["strain_pct"],
                ):
                    decision, reason = None, "extrapolation_threshold_sensitive"
                c.update(
                    recovery_unloading_strain_pct=unload,
                    recovery_unloading_rows=rows,
                    recovery_method=method,
                    recovery_extrapolation=extrapolation,
                    matched_applied_pct=applied,
                    matched_residual_pp=residual,
                    recoverable_pp=recovered,
                    recovery_pct=100 * recovered / applied,
                    fully_recoverable=decision,
                )
        c["recovery_reason"] = reason


def recovery_summary(cycles):
    cycles = list(cycles)
    assessed = [
        c
        for c in cycles
        if c.get("fully_recoverable") is not None
        and c.get("recovery_reference_stress_MPa") is not None
    ]
    by_stress = defaultdict(list)
    for c in cycles:
        stress = c.get("recovery_reference_stress_MPa")
        if stress is not None:
            by_stress[stress].append(c)

    def summarize(group):
        valid = [c for c in group if c.get("fully_recoverable") is not None]
        passing = [c for c in valid if c["fully_recoverable"]]
        maximum = max((c["matched_applied_pct"] for c in passing), default=None)
        ties = [c for c in passing if c["matched_applied_pct"] == maximum]
        return {
            "recovery_assessed_cycles": len(valid),
            "fully_recoverable_cycles": len(passing),
            "max_fully_recoverable_applied_pct": maximum,
            "max_fully_recoverable_cycle_numbers": [c["cycle"] for c in ties],
            "max_recovery_methods": sorted({c["recovery_method"] for c in ties}),
            "recovery_interpolated_cycles": sum(
                c["recovery_method"] == "interpolated" for c in valid
            ),
            "recovery_extrapolated_cycles": sum(
                c["recovery_method"] == "extrapolated" for c in valid
            ),
        }

    groups = [
        dict(recovery_reference_stress_MPa=stress, **summarize(group))
        for stress, group in sorted(by_stress.items())
    ]
    combined = summarize(assessed)
    if len(groups) > 1:
        combined.update(
            max_fully_recoverable_applied_pct=None,
            max_fully_recoverable_cycle_numbers=[],
            max_recovery_methods=[],
        )
    return dict(
        combined,
        residual_threshold_pp=RESIDUAL_THRESHOLD_PP,
        recovery_reference_stress_MPa=groups[0]["recovery_reference_stress_MPa"]
        if len(groups) == 1
        else None,
        recovery_unassessed_cycles=sum(
            c["status"] == "complete" and c.get("fully_recoverable") is None
            for c in cycles
        ),
        recovery_by_reference=groups,
    )


def recovery_evidence(cycle):
    return {
        k: v
        for k, v in cycle.items()
        if k.startswith("recovery_") or k.startswith("matched_")
    }
