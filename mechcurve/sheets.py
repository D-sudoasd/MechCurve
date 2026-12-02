"""A printable performance sheet for one physical specimen, including resumed runs."""

from itertools import pairwise
from .locale import tr, diagnosis, language

import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import MaxNLocator

from .axial import cycle_landmarks, representative_cycles
from .axial_plots import (
    words,
    terminal_record,
    terminal_panel,
    mark_tension,
    format_landmark,
)
from .mechanics import RESIDUAL_THRESHOLD_PP, recovery_summary
from .figures import (
    history_figure,
    EVENT,
    ACCENT,
    INK,
    MUTED,
    MODULUS_COLOR,
    RECOVERY_LABEL,
    recovery_maximum,
    fmt,
    fmt_residual,
    modulus_window_label,
    plot_axis,
)


def segment_caption(records):
    captions = []
    for record in records:
        complete = [c for c in record["cycles"] if c["status"] == "complete"]
        if not complete:
            continue
        modes = {c["target_axis"] for c in complete if c["target_axis"]}
        mode = {
            "stress_MPa": tr("应力目标"),
            "strain_pct": tr("应变目标"),
            "force_N": tr("力目标"),
        }.get(next(iter(modes)) if len(modes) == 1 else None, tr("实测加载"))
        captions.append(
            tr("第 {0}–{1} 周 · {2}", complete[0]["cycle"], complete[-1]["cycle"], mode)
        )
    if len(captions) > 3:
        return tr("{0} 段加载程序，详见逐周表。", len(captions))
    return "     /     ".join(captions)


STRAIN_SERIES = (
    ("recoverable_pp", "可恢复应变", "o", "#21649d"),
    ("matched_residual_pp", "段内残余应变", "D", "#b85118"),
)


def strain_response(fig, records):
    """Plot complete, paired observations at their measured reversal strain."""
    groups = [
        [
            c
            for c in r["cycles"]
            if c["status"] == "complete"
            and all(
                c[k] is not None
                for k in (
                    "matched_applied_pct",
                    "recoverable_pp",
                    "matched_residual_pp",
                )
            )
        ]
        for r in records
    ]
    valid = [c for group in groups for c in group]
    if not valid:
        fig.text(
            0.12, 0.42, tr("缺少同应力加载与卸载的有效配对。"), color=MUTED, fontsize=10
        )
        return
    references = sorted({c["recovery_reference_stress_MPa"] for c in valid})
    if len(references) > 1:
        labels = recovery_maximum(recovery_summary(valid))
        fig.text(0.115, 0.437, tr("按基准分组"), color=MUTED, fontsize=9)
        fig.text(0.115, 0.408, "   ".join(labels[:3]), color=INK, fontsize=8)
        return
    fig.text(
        0.91,
        0.518,
        ", ".join(f"{level:g}" for level in references) + " MPa",
        ha="right",
        fontsize=8,
        color=MUTED,
    )
    zoom = max(abs(c["matched_residual_pp"]) for c in valid) < 0.10 * max(
        c["matched_applied_pct"] for c in valid
    )
    ax = fig.add_axes([0.115, 0.347, 0.48 if zoom else 0.79, 0.147])
    detail = fig.add_axes([0.704, 0.347, 0.202, 0.147], sharex=ax) if zoom else None
    for segment, group in enumerate(groups):
        if not group:
            continue
        xs = [c["matched_applied_pct"] for c in group]
        for field, label, marker, color in STRAIN_SERIES:
            ys = [c[field] for c in group]
            axes = (
                (ax, detail)
                if detail is not None and field == "matched_residual_pp"
                else (ax,)
            )
            for target in axes:
                for method in ("interpolated", "extrapolated"):
                    use = [
                        k for k, c in enumerate(group) if c["recovery_method"] == method
                    ]
                    if not use:
                        continue
                    target.scatter(
                        [xs[k] for k in use],
                        [ys[k] for k in use],
                        marker="s" if method == "extrapolated" else marker,
                        s=36 if segment else 17,
                        facecolors="none"
                        if segment or method == "extrapolated"
                        else color,
                        edgecolors=color,
                        linewidths=0.9,
                        label=tr(label),
                        zorder=3,
                    )
    for index, (previous, current) in enumerate(pairwise(groups)):
        if (
            previous
            and current
            and previous[-1]["matched_applied_pct"] == current[0]["matched_applied_pct"]
            and previous[-1]["recovery_reference_stress_MPa"]
            == current[0]["recovery_reference_stress_MPa"]
            and index < 3
        ):
            a, b = previous[-1], current[0]
            ax.annotate(
                tr("第 {0}、{1} 周", a["cycle"], b["cycle"]),
                xy=(a["matched_applied_pct"], a["recoverable_pp"]),
                xytext=(-8, 9),
                textcoords="offset points",
                arrowprops={
                    "arrowstyle": "-",
                    "color": MUTED,
                    "lw": 0.55,
                    "shrinkA": 1,
                    "shrinkB": 3,
                },
                fontsize=7.5,
                ha="right",
                color=INK,
            )
    for target in (ax, detail):
        if target is None:
            continue
        plot_axis(
            target,
            tr("施加应变 (%)"),
            tr("应变 (百分点)") if target is ax else tr("残余 (百分点)"),
        )
        target.axhline(0, color="#88989e", lw=0.65, zorder=0)
        target.axhline(
            RESIDUAL_THRESHOLD_PP, color="#8e563c", lw=1.0, ls=(0, (5, 3)), zorder=1
        )
        target.axhline(
            -RESIDUAL_THRESHOLD_PP, color="#8e563c", lw=1, ls=(0, (5, 3)), zorder=1
        )
        target.tick_params(labelsize=8)
        target.xaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10]))
        target.yaxis.set_major_locator(MaxNLocator(nbins=4))
    if detail is not None:
        detail.set_title(tr("残余局部放大"), loc="left", fontsize=8, color=MUTED, pad=4)
        lo, hi = detail.get_ylim()
        ticks = MaxNLocator(nbins=6, steps=[1, 2, 2.5, 5, 10]).tick_values(lo, hi)
        detail.set_yticks(ticks)
        detail.set_ylim(ticks[0], ticks[-1])
    handles = [
        Line2D([], [], ls="", marker=m, color=color, label=tr(label), markersize=5)
        for _, label, m, color in STRAIN_SERIES
    ]
    handles.append(
        Line2D(
            [],
            [],
            ls=(0, (5, 3)),
            lw=1.1,
            color="#8e563c",
            label=tr("残余判定线 ±{0:g} pp", RESIDUAL_THRESHOLD_PP),
        )
    )
    ax.legend(
        handles=handles,
        loc="upper left",
        frameon=False,
        fontsize=8,
        handlelength=1.5,
        borderpad=0.2,
    )


def sample_sheet(destination, name, records):
    first = records[0]
    fit = first["initial_loading_fit"]
    terminal = terminal_record(records)
    cycles = [(r, c) for r in records for c in r["cycles"]]
    completed = [(r, c) for r, c in cycles if c["status"] == "complete"]
    summary = recovery_summary(c for _, c in cycles)
    fig = plt.figure(figsize=(8.27, 11.69), facecolor="white")
    fig.text(0.075, 0.966, name, fontsize=22, weight="bold", color=INK, va="top")
    has_tensile = any(r["history"] == "tension" for r in records)
    program = (
        words("循环与拉伸", "Cyclic + tensile")
        if cycles and has_tensile
        else tr("循环拉伸")
        if cycles
        else tr("单调拉伸")
    )
    description = tr("{0}   ·   {1} 段正式采集", program, len(records))
    if cycles:
        description += tr("   ·   {0} 个完整周次", len(completed))
    fig.text(0.077, 0.917, description, fontsize=10, color=MUTED)
    highlights = [
        (
            tr("首周拉伸弹性模量") if cycles else tr("首加载拉伸弹性模量"),
            fmt(fit["modulus_GPa"], 2) + " GPa"
            if fit["modulus_GPa"] is not None
            else tr("未测得"),
        )
    ]
    if cycles:
        stress = summary["recovery_reference_stress_MPa"]
        maximum = summary["max_fully_recoverable_applied_pct"]
        context = fmt(stress, 1) + " MPa" if stress is not None else tr("同应力")
        title = tr("最大达标应变 · {0}", context)
        if maximum is not None:
            displayed = fmt(maximum) + "%"
            if "extrapolated" in summary["max_recovery_methods"]:
                displayed += " · " + tr("估算")
        elif (
            summary["recovery_assessed_cycles"]
            and not summary["fully_recoverable_cycles"]
        ):
            displayed = tr("无达标周")
        else:
            displayed = (
                tr("按基准分组")
                if len(summary["recovery_by_reference"]) > 1
                else tr("无法评价")
            )
        highlights.append((title, displayed))
    elif terminal["tensile"].get("uts_MPa") is not None:
        highlights.append(
            (
                words("抗拉强度", "Tensile strength"),
                fmt(terminal["tensile"]["uts_MPa"], 1) + " MPa",
            )
        )
    elif terminal["peak_stress"] is not None:
        highlights.append(
            (
                words("实测峰值应力", "Measured peak stress"),
                fmt(terminal["peak_stress"]["stress_MPa"], 1) + " MPa",
            )
        )
    for (label, value), y in zip(highlights, (0.951, 0.906), strict=False):
        fig.text(
            0.690 if language() == "en" else 0.716,
            y,
            label,
            ha="right",
            va="center",
            fontsize=9.5,
            color=MUTED,
        )
        fig.text(
            0.928,
            y,
            value,
            ha="right",
            va="center",
            fontsize=22 if len(value) <= 10 else 15.5,
            weight="bold",
            color=MODULUS_COLOR,
        )
    quality = tr(
        "模量拟合    {0}    ·    {1} 个点    ·    R² = {2}",
        modulus_window_label(fit),
        fit["n"],
        fmt(fit["r2"], 5),
    )
    if fit["modulus_GPa"] is None or fit["r2"] is not None and fit["r2"] < 0.995:
        quality += "    ·    " + diagnosis(fit["reason"])
    fig.text(0.077, 0.893, quality, fontsize=9, color=MUTED)
    fig.add_artist(
        Line2D(
            [0.077, 0.932],
            [0.875, 0.875],
            transform=fig.transFigure,
            color=ACCENT,
            lw=1,
        )
    )
    fig.text(
        0.077,
        0.849,
        tr("加载–卸载回线") if cycles else tr("拉伸曲线"),
        fontsize=12.5,
        weight="bold",
    )
    if completed:
        fig.text(0.416, 0.849, tr("周次"), fontsize=8, color=MUTED)
    ax = fig.add_axes(
        [0.115, 0.614 if cycles else 0.510, 0.79, 0.194 if cycles else 0.300]
    )
    axes = history_figure(fig, ax, records, [0.478, 0.856, 0.425, 0.007])
    if not cycles:
        mark_tension(ax, terminal, axes)
    caption = segment_caption(records)
    if len(records) > 1:
        caption += tr("。各段应变沿用本段起点。")
    if caption and cycles:
        fig.text(0.110, 0.559, caption, fontsize=8.2, color=MUTED)
    if cycles:
        fig.text(
            0.077,
            0.528,
            tr("可恢复与残余应变随施加应变的变化"),
            fontsize=12.5,
            weight="bold",
        )
        if len(records) > 1:
            fig.text(
                0.924,
                0.529,
                tr("初测实心   ·   续测空心"),
                ha="right",
                color=MUTED,
                fontsize=8,
            )
        strain_response(fig, records)
    else:
        terminal_panel(fig, terminal)
    fig.text(
        0.077,
        0.282 if cycles else 0.394,
        tr("逐周性能") if cycles else tr("拉伸性能"),
        fontsize=12.5,
        weight="bold",
    )
    if cycles:
        if summary["recovery_assessed_cycles"]:
            stats = tr(
                "达标 {0} / {1} 周",
                summary["fully_recoverable_cycles"],
                summary["recovery_assessed_cycles"],
            )
            peak_cycles = summary["max_fully_recoverable_cycle_numbers"]
            if peak_cycles:
                where = (
                    tr("第 ") + tr("、").join(map(str, peak_cycles)) + tr(" 周")
                    if len(peak_cycles) <= 3
                    else tr("{0} 个周次", len(peak_cycles))
                )
                stats += tr("     ·     {0}达到最大值", where)
            fig.text(
                0.928,
                0.283,
                stats,
                ha="right",
                fontsize=8.5,
                color=ACCENT,
                weight="bold",
            )
        labels = [
            tr("段 / 周"),
            tr("峰值力\n(N)"),
            tr("峰值力处应力\n(MPa)"),
            tr("最大应变\n(%)"),
            tr("同应力施加\n(%)"),
            tr("可恢复\n(百分点)"),
            tr("同应力残余\n(pp)"),
            tr("比较应力\n(MPa)"),
            tr("恢复判定"),
        ]
        selected = representative_cycles(
            cycles,
            limit=8
            if has_tensile or terminal["event"]["source_row"] is not None
            else 11,
        )
        rows = [
            [
                f"{r['sequence']} / {c['cycle']}"
                + (" *" if c["status"] != "complete" else ""),
                *[
                    fmt_residual(c[k])
                    if k == "matched_residual_pp"
                    else fmt(
                        c[k], 1 if k in ("peak_force_N", "stress_at_peak_MPa") else 3
                    )
                    for k in (
                        "peak_force_N",
                        "stress_at_peak_MPa",
                        "max_strain_pct",
                        "matched_applied_pct",
                        "recoverable_pp",
                        "matched_residual_pp",
                        "recovery_reference_stress_MPa",
                    )
                ],
                tr(RECOVERY_LABEL[c["fully_recoverable"]])
                + (
                    " · " + tr("估算") if c["recovery_method"] == "extrapolated" else ""
                ),
            ]
            for r, c in selected
        ]
        note = (
            tr("* 为未完成段。")
            if any(c["status"] != "complete" for _, c in selected)
            else ""
        )
        note += (
            tr("表列代表周次，完整指标见逐周 CSV。")
            if len(selected) < len(cycles)
            else ""
        )
        note += tr(
            "同应力残余绝对值 < {0:g} 个百分点为达标。方形为外推估算。",
            RESIDUAL_THRESHOLD_PP,
        )
    else:
        t = terminal["tensile"]
        peak = terminal["peak_observed"] or {}
        labels = [
            words("最大力 (N)", "Max force (N)"),
            words("峰值应力处应变 (%)", "Strain at peak σ (%)"),
            "Rp0.2 (MPa)",
            words("事件前应力 (MPa)", "Pre-event σ (MPa)"),
            words("断后标距伸长率 (%)", "Post-break elong. (%)"),
        ]
        rows = [
            [
                fmt(v)
                for v in (
                    peak.get("force_N"),
                    (terminal["peak_stress"] or {}).get("strain_pct"),
                    t.get("rp02_MPa"),
                    (terminal["event"]["before"] or {}).get("stress_MPa"),
                    t.get("elongation_after_break_pct"),
                )
            ]
        ]
        note = diagnosis(terminal["event"]["basis"]) + tr("。")
    height = min(0.223, 0.028 + 0.0150 * len(rows))
    ta = fig.add_axes([0.074, (0.266 if cycles else 0.374) - height, 0.858, height])
    ta.axis("off")
    table = ta.table(
        cellText=rows,
        colLabels=labels,
        cellLoc="center",
        bbox=[0, 0, 1, 1],
        colWidths=(
            [0.086, 0.104, 0.118, 0.107, 0.1, 0.103, 0.103, 0.12, 0.159]
            if cycles and language() == "en"
            else None
        ),
    )
    table.auto_set_font_size(False)
    table.set_fontsize(7.3)
    for (i, col), cell in table.get_celld().items():
        cell.set_edgecolor("white")
        cell.set_facecolor(ACCENT if i == 0 else "#ecf3f3" if i % 2 else "#f7f9f9")
        if i == 0:
            cell.set_text_props(color="white", weight="bold")
            cell.set_height(cell.get_height() * 1.60)
        elif (
            cycles
            and col == len(labels) - 1
            and rows[i - 1][-1] == tr(RECOVERY_LABEL[True])
        ):
            cell.set_text_props(color=ACCENT, weight="bold")
    if cycles:
        marks = cycle_landmarks(records)
        first_fail = marks["first_nonqualifying"]
        fig.text(
            0.078,
            0.059,
            format_landmark(words("首次未达标", "First outside limit"), first_fail),
            fontsize=8,
            color=MUTED,
        )
        if has_tensile or terminal["event"]["source_row"] is not None:
            e = terminal["event"]
            t = terminal["tensile"]
            before = e["before"] or {}
            fig.text(
                0.078,
                0.089,
                words("终止段", "Terminal segment")
                + f" {terminal['sequence']}   ·   "
                + f"UTS {fmt(t.get('uts_MPa'), 1)} MPa   ·   Rp0.2 {fmt(t.get('rp02_MPa'), 1)} MPa   ·   "
                + words("事件前应变 ", "Pre-event strain ")
                + fmt(before.get("strain_pct"))
                + " %",
                fontsize=8,
                color=INK,
            )
        if terminal["event"]["status"] != "unlocated":
            fig.text(
                0.93,
                0.059,
                words("终止判读", "Termination")
                + " · "
                + tr(EVENT[terminal["event"]["status"]]),
                ha="right",
                fontsize=8,
                color=MODULUS_COLOR,
            )
    fig.text(0.078, 0.025, note, fontsize=8, color=MUTED)
    fig.savefig(destination / tr("样品单页.pdf"))
    plt.close(fig)
