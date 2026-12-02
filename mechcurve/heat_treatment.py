"""Optional compact report for one confirmed cyclic acquisition per treatment."""

from io import BytesIO
from math import isclose, isfinite

import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.colors import LinearSegmentedColormap, ListedColormap, Normalize
from matplotlib.lines import Line2D
from matplotlib.patches import FancyBboxPatch, Rectangle
from matplotlib.ticker import MaxNLocator
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pypdf import PdfWriter

from .axial import representative_cycles
from .axial_plots import words
from .figures import (
    ACCENT,
    INK,
    MODULUS_COLOR,
    MUTED,
    RECOVERY_LABEL,
    complete_cycle_points,
    cycle_color,
    fmt,
    fmt_residual,
    footer,
    modulus_window_label,
    page,
    stress_strain_limits,
    trace_axes,
)
from .locale import diagnosis, tr
from .recovery import RESIDUAL_THRESHOLD_PP, recovery_summary
from .sheets import strain_response


METRICS = ("modulus_GPa", "max_recoverable_pct", "peak_stress_MPa", "residual_pp")
RANGE_KEYS = {*METRICS, "modulus_delta_GPa", "residual_delta_pp"}
PALE = "#edf3f6"
PASS_BG = "#e0f1ea"
PASS_INK = "#006d62"


def validate_profile(profile, record_ids, recovery):
    required = {"title", "target_strain_pct", "specimens"}
    if (
        not isinstance(profile, dict)
        or not required <= profile.keys()
        or profile.keys() - (required | {"heatmap_ranges"})
    ):
        raise ValueError(
            "heat_treatment_report requires title, target_strain_pct and specimens"
        )
    if not isinstance(profile["title"], str) or not profile["title"].strip():
        raise ValueError("heat_treatment_report.title must be nonempty text")
    target = profile["target_strain_pct"]
    if type(target) not in (int, float) or not isfinite(target) or target <= 0:
        raise ValueError("heat_treatment_report.target_strain_pct must be positive")
    if "reference_stress_MPa" not in recovery:
        raise ValueError(
            "heat_treatment_report requires batch recovery.reference_stress_MPa"
        )
    specs = profile["specimens"]
    if not isinstance(specs, list) or not specs:
        raise ValueError("heat_treatment_report.specimens must be a nonempty list")
    ids, acquisitions, routes = set(), set(), set()
    for index, spec in enumerate(specs, 1):
        keys = {"id", "record", "steps"}
        prefix = f"heat_treatment_report.specimens[{index}]"
        if (
            not isinstance(spec, dict)
            or not keys <= spec.keys()
            or spec.keys() - (keys | {"crosshead_speed_mm_min"})
        ):
            raise ValueError(f"{prefix} requires id, record and steps")
        identifier, record, steps = spec["id"], spec["record"], spec["steps"]
        if (
            not isinstance(identifier, str)
            or not identifier.strip()
            or identifier in ids
        ):
            raise ValueError(f"{prefix}.id must be unique nonempty text")
        if (
            not isinstance(record, str)
            or record not in record_ids
            or record in acquisitions
        ):
            raise ValueError(f"{prefix}.record is unknown or repeated: {record}")
        if not isinstance(steps, list) or len(steps) > 2:
            raise ValueError(f"{prefix}.steps must describe zero, one or two stages")
        for stage in steps:
            if (
                not isinstance(stage, dict)
                or stage.keys() != {"temperature_C", "duration_min"}
                or any(
                    type(v) not in (int, float) or not isfinite(v)
                    for v in stage.values()
                )
                or stage["duration_min"] <= 0
            ):
                raise ValueError(
                    f"{prefix}.steps requires finite °C and positive minutes"
                )
        speed = spec.get("crosshead_speed_mm_min")
        if "crosshead_speed_mm_min" in spec and (
            type(speed) not in (int, float) or not isfinite(speed) or speed <= 0
        ):
            raise ValueError(f"{prefix}.crosshead_speed_mm_min must be positive")
        route = tuple(
            (stage["temperature_C"], stage["duration_min"]) for stage in steps
        )
        if route in routes:
            raise ValueError(f"{prefix} repeats a heat-treatment route")
        ids.add(identifier)
        acquisitions.add(record)
        routes.add(route)
    ranges = profile.get("heatmap_ranges", {})
    if not isinstance(ranges, dict) or ranges.keys() - RANGE_KEYS:
        raise ValueError("heat_treatment_report.heatmap_ranges has unknown metrics")
    for key, limits in ranges.items():
        if (
            not isinstance(limits, list)
            or len(limits) != 2
            or any(type(v) not in (int, float) or not isfinite(v) for v in limits)
            or not limits[0] < limits[1]
        ):
            raise ValueError(f"heatmap_ranges.{key} requires [low, high]")


def stage_label(stage, temperature_only=False):
    text = f"{stage['temperature_C']:g} °C"
    return text if temperature_only else text + f" × {stage['duration_min']:g} min"


def collect_rows(profile, analyzed, reference):
    indexed = {r["record"]: r for r in analyzed}
    rows = []
    for spec in profile["specimens"]:
        record = indexed.get(spec["record"])
        if not record or record["plot_role"] != "main" or record["history"] != "cyclic":
            raise ValueError(
                f"Heat-treatment report requires a formal cyclic record: {spec['record']}"
            )
        if record["recovery_policy"]["stress_MPa"] != reference:
            raise ValueError(f"Different recovery reference for {spec['record']}")
        complete = [c for c in record["cycles"] if c["status"] == "complete"]
        target = next(
            (
                c
                for c in complete
                if c["target_axis"] == "strain_pct"
                and isclose(
                    c["target_value"],
                    profile["target_strain_pct"],
                    rel_tol=0,
                    abs_tol=1e-9,
                )
            ),
            None,
        )
        fit, summary = record["initial_loading_fit"], recovery_summary(complete)
        steps = spec["steps"]
        route = " → ".join(stage_label(step) for step in steps)
        rows.append(
            {
                **spec,
                "condition": route or words("原始态", "As received"),
                "specimen_index": record["metadata"].get("specimen_index"),
                "values": dict(
                    zip(
                        METRICS,
                        (
                            fit["modulus_GPa"],
                            summary["max_fully_recoverable_applied_pct"],
                            target["max_stress_MPa"] if target else None,
                            target["matched_residual_pp"] if target else None,
                        ),
                        strict=True,
                    )
                ),
                "fit": fit,
                "recovery": summary,
                "target_cycle": target,
            }
        )
    return rows


def metric_labels(target):
    return [
        words("模量", "Modulus"),
        words("最大完全可恢复应变", "Max fully recoverable strain"),
        words(f"{target:g}% 档峰值应力", f"{target:g}% target peak stress"),
        words(f"{target:g}% 档残余应变", f"{target:g}% target residual strain"),
    ]


def metric_text(row, index, estimate=True):
    value = row["values"][METRICS[index]]
    if value is None and index == 1 and row["recovery"]["recovery_assessed_cycles"]:
        return tr("无达标周")
    text = fmt_residual(value, 4) if index == 3 else fmt(value, (2, 3, 1)[index])
    if estimate and value is not None and is_estimated(row, index):
        text += "*"
    return text


def is_estimated(row, index):
    if index == 1:
        return "extrapolated" in row["recovery"]["max_recovery_methods"]
    target = row["target_cycle"]
    return (
        index == 3
        and target is not None
        and target["recovery_method"] == "extrapolated"
    )


def passes_target(row):
    return bool(row["target_cycle"] and row["target_cycle"]["fully_recoverable"])


UNITS = ("GPa", "%", "MPa", "pp")


def summary_headers(target):
    return [
        words("原始态 / 热处理制度", "Condition / heat treatment"),
        *(
            f"{label}\n({unit})"
            for label, unit in zip(metric_labels(target), UNITS, strict=True)
        ),
    ]


def recovery_note(reference, extrapolation):
    threshold = f"{RESIDUAL_THRESHOLD_PP:.3f}"
    return words(
        f"同 {reference:g} MPa 回弹。残余绝对值 < {threshold} 个百分点为达标。"
        + (f" * 为短程外推估算，上限 {extrapolation:g} MPa。" if extrapolation else ""),
        f"Same {reference:g} MPa recovery. Pass: |residual| < {threshold} pp."
        + (
            f" * Short extrapolation, up to {extrapolation:g} MPa."
            if extrapolation
            else ""
        ),
    )


def specimen_id(row):
    index = row["specimen_index"]
    return row["id"] if index is None else f"{row['id']}  ·  S{index}"


def table(fig, bounds, headers, rows, widths, size, highlighted=()):
    ax = fig.add_axes(bounds)
    ax.axis("off")
    grid = ax.table(
        cellText=rows,
        colLabels=headers,
        colWidths=widths,
        cellLoc="center",
        bbox=[0, 0, 1, 1],
    )
    grid.auto_set_font_size(False)
    grid.set_fontsize(size)
    for (i, j), cell in grid.get_celld().items():
        cell.set_edgecolor("white")
        cell.set_linewidth(0.55)
        text = cell.get_text()
        if not i:
            cell.set_facecolor(INK)
            cell.set_height(cell.get_height() * 1.8)
            text.set(color="white", weight="bold")
        elif (i - 1, j) in highlighted:
            cell.set_facecolor(PASS_BG)
            text.set(color=PASS_INK, weight="bold")
        else:
            cell.set_facecolor(PALE if i % 2 == 0 else "white")
            if j == 0:
                text.set(ha="left", color=MODULUS_COLOR, weight="bold")
                cell.PAD = 0.03
        if i == 0 and j == 0:
            text.set_ha("left")
            cell.PAD = 0.03


def cover(rows, profile, method):
    title = words("热处理性能简表", "Heat-treatment performance")
    window = modulus_window_label(rows[0]["fit"])
    fig = page(
        title,
        words(
            f"{profile['title']}  ·  {len(profile['specimens'])} 个工艺  ·  首圈拟合 {window}",
            f"{profile['title']}  ·  {len(profile['specimens'])} conditions  ·  First-loading fit {window}",
        ),
    )
    body = [
        [row["condition"], *(metric_text(row, k) for k in range(len(METRICS)))]
        for row in rows
    ]
    highlighted = {
        (i, k) for i, row in enumerate(rows) if passes_target(row) for k in (2, 4)
    }
    height = min(0.678, 0.038 + len(rows) * 0.0255)
    table(
        fig,
        [0.067, 0.793 - height, 0.866, height],
        summary_headers(profile["target_strain_pct"]),
        body,
        [0.386, 0.123, 0.172, 0.154, 0.165],
        9,
        highlighted,
    )
    fig.text(0.067, 0.085, method, fontsize=8.5, color=MUTED)
    fig.text(
        0.067,
        0.059,
        words(
            "应力取名义应变档的实测峰值。绿色标出该档达标。— 表示缺少该项依据。",
            "Stress is the measured peak of the nominal target cycle. Green indicates a pass. — indicates missing evidence.",
        ),
        fontsize=8.5,
        color=MUTED,
    )
    return fig


def heatmap(
    fig,
    bounds,
    grid,
    primary,
    secondary,
    metric,
    values,
    baseline,
    ranges,
    *,
    delta,
    different_speed,
):
    index, caption, palette = metric
    cm = LinearSegmentedColormap.from_list("performance", palette)
    numeric = [v for v in values.values() if v is not None]
    if baseline is not None:
        numeric.append(baseline)
    low, high = ranges if ranges else (min(numeric, default=0), max(numeric, default=1))
    if not ranges and delta:
        high = max(abs(low), abs(high), 1e-9)
        low = -high
    if low == high:
        pad = max(abs(low) * 0.05, 1e-9)
        low, high = low - pad, high + pad
    scale = Normalize(low, high, clip=True)
    x0, y0, width, height = bounds
    ax = fig.add_axes(bounds)
    ax.set(xlim=(-1.25, len(secondary)), ylim=(len(primary), -0.95))
    ax.axis("off")
    size = 9 * min(1, 8 / len(primary), 5 / len(secondary))
    fig.text(x0, y0 + height + 0.018, caption, fontsize=11, weight="bold")
    ax.text(
        -1.25,
        -0.47,
        words("第一步热处理", "First treatment"),
        fontsize=size,
        weight="bold",
        color=MODULUS_COLOR,
        va="center",
    )
    durations = {s[1] for s in secondary if s is not None}
    for j, step in enumerate(secondary):
        label = (
            words("单步", "One stage")
            if step is None
            else stage_label(
                {"temperature_C": step[0], "duration_min": step[1]},
                temperature_only=len(durations) == 1,
            )
        )
        ax.text(
            j + 0.5,
            -0.47,
            label,
            ha="center",
            va="center",
            color=MODULUS_COLOR,
            weight="bold",
            fontsize=size,
        )
    for i, step in enumerate(primary):
        ax.text(
            -1.25,
            i + 0.5,
            stage_label({"temperature_C": step[0], "duration_min": step[1]}),
            color=MODULUS_COLOR,
            weight="bold",
            va="center",
            fontsize=size,
        )
        for j, next_step in enumerate(secondary):
            row = grid.get((step, next_step))
            value = values.get(row["id"]) if row else None
            passed = index == 3 and row is not None and passes_target(row) and not delta
            ax.add_patch(
                FancyBboxPatch(
                    (j + 0.035, i + 0.046),
                    0.93,
                    0.90,
                    boxstyle="round,pad=0,rounding_size=0.09",
                    facecolor=cm(scale(value)) if value is not None else PALE,
                    edgecolor=PASS_INK if passed else "none",
                    lw=1.1,
                )
            )
            if row:
                identifier = row["id"] + ("†" if row["id"] in different_speed else "")
                ax.text(
                    j + 0.5,
                    i + 0.29,
                    identifier,
                    ha="center",
                    va="center",
                    fontsize=size - 2.3,
                    color=MUTED,
                )
            if delta:
                text = (
                    "—" if value is None else f"{value:+.{(2 if index == 0 else 4)}f}"
                )
            else:
                text = metric_text(row, index, estimate=False) if row else "—"
            ax.text(
                j + 0.5,
                i + (0.66 if row else 0.50),
                text,
                ha="center",
                va="center",
                fontsize=size + 0.5,
                weight="bold",
                color=PASS_INK if passed else INK,
            )
    inset = width * 1.25 / (1.25 + len(secondary))
    cax = fig.add_axes([x0 + inset, y0 - 0.037, width - inset, 0.011])
    colorbar = fig.colorbar(
        plt.cm.ScalarMappable(norm=scale, cmap=cm), cax=cax, orientation="horizontal"
    )
    colorbar.set_ticks([low + j * (high - low) / 4 for j in range(5)])
    colorbar.ax.tick_params(labelsize=7, length=2)
    colorbar.outline.set_visible(False)


def heatmap_pages(rows, profile, method):
    baseline = next((row for row in rows if not row["steps"]), None)
    grid = {}
    for row in rows:
        if row["steps"]:
            steps = [(s["temperature_C"], s["duration_min"]) for s in row["steps"]]
            grid[(steps[0], steps[1] if len(steps) == 2 else None)] = row
    if not grid:
        return
    primary = sorted({first for first, _ in grid})
    secondary = sorted(
        {second for _, second in grid}, key=lambda s: s or (-float("inf"), 0)
    )
    target = profile["target_strain_pct"]
    labels = metric_labels(target)
    blue = ("#e8f1f5", "#72accb")
    green = ("#e5f1eb", "#82beaa")
    warm = ("#deefe9", "#f1e8dc", "#e5a58a")
    diverge = ("#78adcc", "#eff4f6", "#e6a88c")
    colors = (blue, green, blue, warm)
    combined_title = words(
        f"最大完全可恢复应变与 {target:g}% 档残余",
        f"Fully recoverable strain and {target:g}% residual",
    )
    layouts = [
        (labels[0], (0,), False),
        (combined_title, (1, 3), False),
        (labels[2], (2,), False),
    ]
    if baseline is not None:
        layouts.append(
            (
                words(
                    "热处理工艺相对原始态的差值", "Change from the as-received state"
                ),
                (0, 3),
                True,
            )
        )
    durations = {s[1] for s in secondary if s is not None}
    speed = baseline.get("crosshead_speed_mm_min") if baseline else None
    different_speed = {
        row["id"]
        for row in grid.values()
        if speed is not None and row.get("crosshead_speed_mm_min") not in (None, speed)
    }
    for title, metrics, delta in layouts:
        fig = page(
            title,
            words(
                "按第一步和第二步热处理排列",
                "Grouped by first and second heat treatment",
            ),
        )
        if baseline:
            fig.add_artist(
                Rectangle(
                    (0.067, 0.752),
                    0.866,
                    0.047,
                    transform=fig.transFigure,
                    facecolor=PALE,
                    edgecolor="none",
                )
            )
            readout = "     ".join(
                f"{labels[k]} {metric_text(baseline, k)} {UNITS[k]}" for k in metrics
            )
            fig.text(
                0.080,
                0.776,
                baseline["condition"],
                color=MODULUS_COLOR,
                weight="bold",
                va="center",
            )
            fig.text(
                0.151, 0.776, f"{baseline['id']}    {readout}", fontsize=9, va="center"
            )
        bounds = (
            [[0.242, 0.254, 0.57, 0.43]]
            if len(metrics) == 1
            else [[0.067, 0.254, 0.407, 0.43], [0.529, 0.254, 0.407, 0.43]]
        )
        for box, k in zip(bounds, metrics, strict=True):
            key = METRICS[k]
            values = {row["id"]: row["values"][key] for row in grid.values()}
            standard = baseline["values"][key] if baseline else None
            caption, palette = labels[k] + f" / {UNITS[k]}", colors[k]
            if delta:
                values = {
                    name: v - standard
                    if v is not None and standard is not None
                    else None
                    for name, v in values.items()
                }
                key = "modulus_delta_GPa" if k == 0 else "residual_delta_pp"
                caption = label_delta(k, target) + f" / {UNITS[k]}"
                palette, standard = diverge, 0
            heatmap(
                fig,
                box,
                grid,
                primary,
                secondary,
                (k, caption, palette),
                values,
                standard,
                profile.get("heatmap_ranges", {}).get(key),
                delta=delta,
                different_speed=different_speed if delta else (),
            )
        if 3 in metrics:
            fig.text(0.067, 0.151, method, color=MUTED, fontsize=8.5)
        if len(durations) == 1:
            duration = next(iter(durations))
            fig.text(
                0.067,
                0.122,
                words(
                    f"第二步时效均为 {duration:g} min。",
                    f"Second-stage aging lasts {duration:g} min.",
                ),
                color=MUTED,
                fontsize=8.5,
            )
        if delta and different_speed:
            fig.text(
                0.067,
                0.094,
                words(
                    f"† 表示该工艺的横梁设定与原始态 {speed:g} mm/min 不同。",
                    f"† Crosshead setting differs from the as-received {speed:g} mm/min.",
                ),
                color=MUTED,
                fontsize=8.1,
            )
        yield title, fig


def label_delta(index, target):
    if index == 0:
        return words("模量差", "Modulus change")
    return words(f"{target:g}% 档残余应变差", f"{target:g}% residual strain change")


def cycle_key(fig, count, bounds):
    colors = ListedColormap([cycle_color(n, count) for n in range(1, count + 1)])
    indicator = fig.colorbar(
        plt.cm.ScalarMappable(norm=Normalize(0.5, count + 0.5), cmap=colors),
        cax=fig.add_axes(bounds),
        orientation="horizontal",
    )
    stride = max(1, (count + 11) // 12)
    indicator.set_ticks(list(range(1, count + 1, stride)))
    indicator.ax.tick_params(labelsize=7, length=2, pad=1)
    indicator.outline.set_visible(False)
    fig.text(bounds[0] - 0.064, bounds[1], tr("周次"), fontsize=8, color=MUTED)


def curve(ax, record, count, limits=None):
    trace_axes(
        ax, record, count, False, ("strain_pct", "stress_MPa"), complete_only=True
    )
    if limits:
        ax.set_xlim(limits[0])
        ax.set_ylim(limits[1])
    ax.set_xlabel(tr("应变 (%)"), fontsize=9)
    ax.set_ylabel(tr("应力 (MPa)"), fontsize=9)
    ax.tick_params(labelsize=8)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))


def overview_page(group, records, count, limits):
    fig = page(
        tr("正式采集的应力–应变回线"),
        words(
            "共用坐标。颜色区分完整周，实线为加载，虚线为卸载。",
            "Shared axes. Colors identify complete cycles. Solid loading, dashed unloading.",
        ),
    )
    for j, row in enumerate(group):
        y, x = divmod(j, 3)
        left, bottom = 0.096 + 0.301 * x, 0.538 - 0.367 * y
        ax = fig.add_axes([left, bottom, 0.229, 0.201])
        curve(ax, records[row["record"]], count, limits)
        if x:
            ax.set_ylabel("")
        caption = row["condition"]
        size = 12 if len(caption) < 40 else max(8, 12 * 40 / len(caption))
        fig.text(
            left,
            bottom + 0.261,
            caption,
            color=MODULUS_COLOR,
            fontsize=size,
            weight="bold",
            va="center",
        )
        fig.text(
            left, bottom + 0.229, specimen_id(row), color=MUTED, fontsize=8, va="center"
        )
    cycle_key(fig, count, [0.333, 0.070, 0.345, 0.008])
    return fig


def specimen_page(row, record, profile, method, annotations):
    fig = plt.figure(figsize=(8.27, 11.69), facecolor="white")
    condition = row["condition"]
    size = 21 if len(condition) <= 41 else max(12, 21 * 41 / len(condition))
    fig.text(
        0.076,
        0.965,
        condition,
        color=MODULUS_COLOR,
        fontsize=size,
        weight="bold",
        va="top",
    )
    fig.text(0.928, 0.961, specimen_id(row), fontsize=9, color=MUTED, ha="right")
    labels = metric_labels(profile["target_strain_pct"])
    for k, left in enumerate((0.077, 0.285, 0.538, 0.751)):
        value = metric_text(row, k, estimate=False)
        suffix = ""
        if row["values"][METRICS[k]] is not None:
            suffix = "%" if k == 1 else f" {UNITS[k]}"
            if is_estimated(row, k):
                suffix += " *"
        fig.text(left, 0.924, labels[k], fontsize=8.5, color=MUTED)
        fig.text(
            left,
            0.900,
            value + suffix,
            fontsize=14 if len(value) < 12 else 11,
            weight="bold",
            color=MODULUS_COLOR,
        )
    fit = row["fit"]
    cycles = [c for c in record["cycles"] if c["status"] == "complete"]
    window = modulus_window_label(fit)
    reference = record["recovery_policy"]["stress_MPa"]
    quality = words(
        f"{len(cycles)} 个完整周  ·  首圈拟合 {window}  ·  {fit['n']} 个点  ·  R² = {fmt(fit['r2'], 5)}  ·  回弹基准 {reference:g} MPa",
        f"{len(cycles)} complete cycles  ·  Fit {window}  ·  {fit['n']} points  ·  R² = {fmt(fit['r2'], 5)}  ·  Reference {reference:g} MPa",
    )
    fig.text(0.077, 0.880, quality, fontsize=8.5, color=MUTED)
    fig.add_artist(
        Line2D(
            [0.077, 0.932],
            [0.868, 0.868],
            transform=fig.transFigure,
            color=ACCENT,
            lw=1,
        )
    )
    fig.text(0.077, 0.843, tr("加载–卸载回线"), fontsize=12.5, weight="bold")
    ax = fig.add_axes([0.115, 0.614, 0.79, 0.194])
    if cycles:
        count = max(c["cycle"] for c in cycles)
        curve(ax, record, count)
        cycle_key(fig, count, [0.473, 0.850, 0.429, 0.007])
        ax.legend(
            handles=[
                Line2D([], [], ls="-", color=MUTED, label=tr("加载")),
                Line2D([], [], ls="--", color=MUTED, label=tr("卸载")),
            ],
            loc="upper left",
            frameon=False,
            fontsize=8,
        )
    else:
        ax.axis("off")
        ax.text(
            0.02,
            0.6,
            words("缺少完整周回线。", "No complete cycle curves."),
            color=MUTED,
        )
    if annotations:
        note = annotations[0]
        fig.text(
            0.115,
            0.565,
            f"{note['text']}  [row {note['row']}]",
            fontsize=7.8,
            color=MUTED,
            wrap=True,
        )
    fig.text(
        0.077,
        0.528,
        tr("可恢复与残余应变随施加应变的变化"),
        fontsize=12.5,
        weight="bold",
    )
    strain_response(fig, [record])
    fig.text(0.077, 0.282, tr("逐周性能"), fontsize=12.5, weight="bold")
    result = row["recovery"]
    stat = tr(
        "达标 {0} / {1} 周",
        result["fully_recoverable_cycles"],
        result["recovery_assessed_cycles"],
    )
    fig.text(0.926, 0.283, stat, ha="right", fontsize=8.5, color=ACCENT, weight="bold")
    selected = cycles
    if len(cycles) > 8:
        selected = [
            c for _, c in representative_cycles([(record, c) for c in cycles], limit=7)
        ]
        if row["target_cycle"] and row["target_cycle"] not in selected:
            selected.append(row["target_cycle"])
            selected.sort(key=lambda c: c["cycle"])
    if selected:
        body = [
            [
                str(c["cycle"]),
                fmt(c["target_value"], 2) if c["target_axis"] == "strain_pct" else "—",
                fmt(c["max_stress_MPa"], 1),
                fmt(c["matched_applied_pct"]),
                fmt(c["recoverable_pp"]),
                fmt_residual(c["matched_residual_pp"], 4),
                tr(RECOVERY_LABEL[c["fully_recoverable"]])
                + (" *" if c["recovery_method"] == "extrapolated" else ""),
            ]
            for c in selected
        ]
        h = 0.027 + 0.018 * len(body)
        target = row["target_cycle"]
        shade = {
            (j, 6) for j, c in enumerate(selected) if c is target and passes_target(row)
        }
        table(
            fig,
            [0.076, 0.262 - h, 0.852, h],
            [
                tr("周次"),
                words("名义应变 (%)", "Target (%)"),
                words("实测峰值 (MPa)", "Peak (MPa)"),
                words("同应力施加 (%)", "Applied (%)"),
                words("可恢复 (pp)", "Recovered (pp)"),
                words("残余 (pp)", "Residual (pp)"),
                tr("恢复判定"),
            ],
            body,
            [0.085, 0.142, 0.163, 0.161, 0.133, 0.138, 0.178],
            8,
            shade,
        )
    first_fail = next((c for c in cycles if c["fully_recoverable"] is False), None)
    if first_fail is not None and len(selected) <= 7:
        number = first_fail["cycle"]
        applied = fmt(first_fail["matched_applied_pct"])
        residual = fmt_residual(first_fail["matched_residual_pp"], 4)
        note = words(
            f"首个未达标周 {number} · 同应力施加 {applied}% · 残余 {residual} pp",
            f"First nonqualifying cycle {number} · applied {applied}% · residual {residual} pp",
        )
        if first_fail["recovery_method"] == "extrapolated":
            note += " *"
        fig.text(0.077, 0.100, note, fontsize=8.2, color=MUTED)
    if len(selected) < len(cycles):
        fig.text(
            0.077,
            0.079,
            tr("表列代表周次，完整指标见逐周 CSV。"),
            fontsize=7.8,
            color=MUTED,
        )
    if not row["target_cycle"]:
        target = profile["target_strain_pct"]
        fig.text(
            0.077,
            0.061,
            words(
                f"缺少 {target:g}% 名义档完整周。",
                f"No complete cycle at the nominal {target:g}% target.",
            ),
            fontsize=8,
            color=MUTED,
        )
    elif fit["modulus_GPa"] is None:
        fig.text(0.077, 0.061, diagnosis(fit["reason"]), fontsize=8, color=MUTED)
    fig.text(0.077, 0.043, method, fontsize=7.8, color=MUTED)
    return fig


def write_workbook(path, rows, profile, method):
    book = Workbook()
    sheet = book.active
    sheet.title = words("性能简表", "Performance")
    sheet.append([profile["title"]])
    sheet.append([method])
    sheet.merge_cells("A1:E1")
    sheet.merge_cells("A2:E2")
    sheet["A1"].font = Font(size=15, bold=True, color=INK[1:])
    sheet["A2"].font = Font(size=10, color=MUTED[1:])
    sheet.row_dimensions[1].height = 24
    sheet.row_dimensions[2].height = 20
    sheet.append(summary_headers(profile["target_strain_pct"]))
    for cell in sheet[3]:
        cell.fill = PatternFill("solid", fgColor=INK[1:])
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(
            vertical="center",
            wrap_text=True,
            horizontal="left" if cell.column == 1 else "center",
        )
    sheet.row_dimensions[3].height = 32
    for row in rows:
        sheet.append([row["condition"], *row["values"].values()])
        n = sheet.max_row
        a, e, maximum, peak, residual = sheet[n]
        a.font = Font(bold=True, color=MODULUS_COLOR[1:])
        a.comment = Comment(f"{specimen_id(row)}\n{row['record']}", "MechCurve")
        fit = row["fit"]
        e.comment = Comment(
            f"{modulus_window_label(fit)} · n={fit['n']} · R²={fmt(fit['r2'], 6)}\n"
            + words("原始行 ", "Source rows ")
            + ", ".join(map(str, fit["source_rows"]))
            + "\n"
            + diagnosis(fit["reason"]),
            "MechCurve",
        )
        recovery = row["recovery"]
        maximum.comment = Comment(
            words("达标周 ", "Qualifying cycles ")
            + ", ".join(map(str, recovery["max_fully_recoverable_cycle_numbers"]))
            + "\n"
            + (
                tr("估算")
                if "extrapolated" in recovery["max_recovery_methods"]
                else metric_text(row, 1)
            ),
            "MechCurve",
        )
        target = row["target_cycle"]
        if target:
            peak.comment = Comment(
                f"{tr('周次')} {target['cycle']} · row {target['max_stress_row']}",
                "MechCurve",
            )
            evidence = target["recovery_extrapolation"]
            sources = (
                f"Unloading endpoint row {evidence['endpoint_row']}\n"
                f"Unloading slope rows {evidence['slope_point']['rows']}\n"
                f"Sensitivity rows {evidence['sensitivity_point']['rows']}"
                if evidence
                else f"Unloading rows {target['recovery_unloading_rows']}"
            )
            method_label = target["recovery_method"] or tr("无法评价")
            residual.comment = Comment(
                f"{method_label} at {target['recovery_reference_stress_MPa']:g} MPa\n"
                f"Loading rows {target['recovery_loading_rows']}\n{sources}\n"
                f"{target['recovery_reason'] or ''}",
                "MechCurve",
            )
        else:
            peak.comment = Comment(
                words("缺少名义档完整周。", "No complete cycle at the nominal target."),
                "MechCurve",
            )
            residual.comment = Comment(peak.comment.text, "MechCurve")
        for index, (cell, format_code) in enumerate(
            zip(sheet[n][1:], ("0.00", "0.000", "0.0", "0.0000"), strict=True)
        ):
            if cell.value is not None and is_estimated(row, index):
                format_code += ' " *"'
            cell.number_format = format_code
            cell.alignment = Alignment(horizontal="center")
        for cell in sheet[n]:
            if n % 2:
                cell.fill = PatternFill("solid", fgColor=PALE[1:])
        if passes_target(row):
            for cell in (maximum, residual):
                cell.fill = PatternFill("solid", fgColor=PASS_BG[1:])
                cell.font = Font(bold=True, color=PASS_INK[1:])
    sheet.freeze_panes = "B4"
    sheet.auto_filter.ref = f"A3:E{sheet.max_row}"
    for j, width in enumerate((52, 13, 23, 20, 20), 1):
        sheet.column_dimensions[get_column_letter(j)].width = width
    for cell in sheet["A"]:
        if cell.data_type == "f":
            cell.data_type = "s"
    book.save(path)


def report_files(lang=None):
    return {
        "heat_treatment_report": tr("性能简表与逐样品分析.pdf", lang=lang),
        "heat_treatment_workbook": tr("性能简表.xlsx", lang=lang),
    }


def write_report(folder, rows, profile, analyzed, reference, annotations, run_label):
    records = {r["record"]: r for r in analyzed}
    selected = [records[row["record"]] for row in rows]
    limits = stress_strain_limits(complete_cycle_points(r) for r in selected)
    cycle_count = max(
        (
            c["cycle"]
            for r in selected
            for c in r["cycles"]
            if c["status"] == "complete"
        ),
        default=1,
    )
    gap = max(r["recovery_policy"]["max_unload_extrapolation_MPa"] for r in selected)
    method = recovery_note(reference, gap)
    files = report_files()
    navigation = []
    with BytesIO() as rendered:
        with PdfPages(rendered) as pdf:

            def add(title, figure, section=None):
                navigation.append((section, title))
                footer(figure, run_label, len(navigation))
                pdf.savefig(figure)
                plt.close(figure)

            for i in range(0, len(rows), 25):
                add(
                    words("性能简表", "Performance"),
                    cover(rows[i : i + 25], profile, method),
                )
            for title, figure in heatmap_pages(rows, profile, method):
                add(title, figure)
            for i in range(0, len(rows), 6):
                group = rows[i : i + 6]
                title = (
                    group[0]["id"]
                    if len(group) == 1
                    else f"{group[0]['id']}–{group[-1]['id']}"
                )
                add(
                    title,
                    overview_page(group, records, cycle_count, limits),
                    words("正式回线总览", "Formal loading histories"),
                )
            for row in rows:
                record = records[row["record"]]
                notes = [
                    a for a in annotations if a["record"] == row["record"]
                ] + record["interpretation"]
                add(
                    f"{row['condition']}  ·  {specimen_id(row)}",
                    specimen_page(row, record, profile, method, notes),
                    words("单样品分析", "Specimen analysis"),
                )
        rendered.seek(0)
        combined = PdfWriter()
        combined.append(rendered)
        parents = {}
        for page_number, (section, title) in enumerate(navigation):
            if section and section not in parents:
                parents[section] = combined.add_outline_item(section, page_number)
            combined.add_outline_item(title, page_number, parent=parents.get(section))
        combined.write(folder / files["heat_treatment_report"])
    write_workbook(folder / files["heat_treatment_workbook"], rows, profile, method)
