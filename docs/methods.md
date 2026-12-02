# Reading a MechCurve report · 如何读报告

This page covers axial tension and cyclic loading. See the [protocol reference](protocols.md) for other fixtures, time histories and custom instrument channels.

A report follows the recorded physical specimen. A CSV identifies an acquisition. When one specimen resumes in another acquisition, give the two records the same `sample` and explicit `sequence` in the notes. Each original row keeps its own acquisition ID, units and strain reference. Target repetition at a boundary contributes two observations. [Example notes](../examples/demo/notes.json)

## Inputs and units

MechCurve reads CSV, semicolon- or tab-delimited data, including UTF-8, UTF-16 and GB18030 exports. Canonical headers are `time_s`, `extension_mm`, `force_N`, `strain_pct` and `stress_MPa`. Named channels can carry units in their header or a units row. Discovery can associate Bluehill XML metadata and track companion binary files. Numerical samples come from the delimited export. A supplied cross-sectional area in mm² allows conversion between force in N and engineering stress in MPa. Missing observations remain empty. An unavailable strain channel limits which properties can be calculated.

## What each number means

| Quantity | Measured reference and unit |
| --- | --- |
| Peak force | Maximum force on the loading branch, N. Stress and strain at peak force use that same row. |
| Peak stress / maximum strain | Each channel's own observed maximum on that loading branch, with its own row. |
| Applied strain for recovery | Reversal strain minus first-loading strain at the common comparison stress, in percentage points. |
| Recovered strain | Reversal strain minus the strain on this cycle's unloading branch at the common stress, in percentage points. |
| Residual strain | This cycle's unloading strain minus first-loading strain at the same stress, in percentage points. |
| Instrument endpoint diagnostics | Observed unload stress and strain, and differences that reference the instrument endpoint or acquisition start. These fields describe the recorded path. |
| First-loading modulus | Ordinary least squares with intercept on measured points of the first formal loading branch. Specify the relative strain window in percent with `modulus_window_pct`. The default is 0.05%–0.15%. Engineering stress in MPa is fitted against fractional strain, then the slope is converted to GPa. |
| Maximum qualifying applied strain | Largest same-stress applied strain among complete cycles whose absolute residual is strictly below 0.030 pp. Exact equality on either side fails. Ties and the evaluation method are retained. |

### Choosing the comparison stress

The default reference is the unique, explicit programmed unload stress in an acquisition. A record's explicit setting takes priority over a batch setting, which takes priority over the program. A missing or mixed program needs an explicit reference. The analysis reads the **first loading branch** and each complete unloading branch at the same stress. It interpolates on consecutive, valid source rows. After a break in acquisition continuity the reference is unavailable. Each new acquisition has its own first-loading reference.

The optional unloading estimate is enabled only by a positive, explicit limit on the stress gap in MPa. Its anchor is the observed unload endpoint; the local slope spans that endpoint and the same unloading branch 20 MPa above it. The 10 MPa slope window is the sensitivity check. A classification that changes with the window is unassessed. Extrapolated rows and maxima carry the estimated method. The first loading branch must contain an observed bracket.

The 0.030 pp limit is an operational closure criterion at the stated stress. Across acquisitions the software preserves the separate strain zeros. Sample maxima and recovery landmarks are grouped by reference stress.

Fit diagnostics include point count, R² and the measured fit rows. A window with inadequate coverage, too few distinct strain values or a nonpositive slope cannot supply the reported modulus. A weakly linear window retains its quality flag. Load drops can establish candidates. A break annotation or instrument record supplies independent evidence. Post-break elongation requires initial and final gauge lengths. Read the detailed report for the rows and basis behind each event.

## Plots and preliminary trials

Color identifies the cycle. Loading is solid and unloading dashed. Short series use distinct colors, longer histories use a sequential colormap. In the recovery panel circles indicate recovered strain and diamonds indicate residual strain. Resumed observations use open markers. Where residuals are small relative to the applied range, the sheet adds a dedicated residual panel with the same horizontal scale. [Matplotlib colormap guidance](https://matplotlib.org/stable/users/explain/colors/colormaps.html) · [Matplotlib line styles](https://matplotlib.org/stable/gallery/lines_bars_and_markers/linestyles.html)

Initial test acquisitions are excluded from formal plots when the selection rule finds a short, incomplete initial run followed by a longer cyclic acquisition in the same package. A fracture candidate is retained for inspection. Override `plot_role` with `"main"` or `"preliminary"` when the experimental record establishes the intended role. Both roles retain source points and a detailed report. Independent specimens need explicit replicate groups for between-specimen statistics. A repeat visit within one specimen keeps its occurrence number.

## 中文读图提示

第一步，读页首红色数值。模量取首个正式采集段的第一加载支，用相对于段起点的应变筛选拟合点。默认窗口为 0.05%–0.15%，拉伸与循环拉伸可通过备注中的 `modulus_window_pct` 指定其他窗口。最大完全可恢复应变是已观测完整循环中达到恢复判据的最大同应力施加应变。

第二步，核对回线和原始行。加载基准为首圈加载支在指定应力处的应变，每圈卸载取同一应力。残余为两者之差。施加应变与可回复量分别从加载基准和同应力卸载点算到换向应变。

第三步，核对参考应力、取值方式和判定。完整周的残余绝对值严格小于 0.030 个百分点为达标。未达到比较应力的循环默认无法评价。仅显式允许的短程外推标为估算。表中的机台卸载端点另有观测原始行。

## Axial evidence in version 0.3 · 循环与拉断取点

**Cycle branches.** Each row of `cycle-branches.csv` identifies the acquisition, specimen-global cycle and the three measured endpoints. Secants use endpoint stress change divided by fractional strain change, in GPa. The loading integral of engineering stress against fractional engineering strain gives `loading_work_MJ_m3`. The negative of the signed unloading integral gives `returned_work_MJ_m3`. Their difference is `net_work_MJ_m3`. Integration uses adjacent measured observations, in acquisition order. Missing interior stress or strain suppresses the dependent integral. Both endpoint secants can still be available. An open path can include stored energy changes; a material dissipation estimate needs additional assumptions.

**Recovery decisions.** `highest_qualifying` includes every tie at the largest qualifying same-stress applied strain for its reference stress. `first_nonqualifying` is the first assessed complete cycle in acquisition order whose absolute same-stress residual reaches or exceeds the cutoff. Later observations can qualify again. The sheet prioritizes these decisions and incomplete segments when it samples rows from a long table. For a repeated programmed target, the summary preserves each visit's measured peak, unload stress, residual and row IDs. A residual change is reported only if the two visits share the record and the same reference and method.

**Tensile landmarks.** Rp0.2 uses a 0.2-percentage-point offset and interpolation on a measured bracketing pair. A terminal-drop candidate requires a sharp decline without reverse travel and a low terminal tail. The default signal rule looks back up to four adjacent acquisition steps. Each included decrement must reach 4% of the signal range and their total must reach 35%. The low sample must be within the bottom 25% of that range and the subsequent tail within its bottom 30%. The motion channel, signal channel, row bracket, fractional drop and low-tail point count are recorded. A single terminal low point is explicitly identified. An independent record-level break marker can confirm a compatible measured bracket; a record-level confirmation without a located interval is retained as such. `break_before_row` supplies an experimenter-identified last valid row. An incompatible or unavailable measured bracket leaves the low row empty. These are acquisition-specific heuristics.

The pre-event strain is an instrument observation. Post-break elongation uses `100 × (Lf − L0) / L0` only with a confirmed break and the two gauge lengths. An experimental flag that the run is complete can support UTS but on its own supplies no fracture evidence. [Instron application note on gauge lengths and fracture measurements](https://www.instron.com/wp-content/uploads/2024/07/autox-specimen-failure.pdf)

**From force and extensometer extension.** Measured channels take precedence. Without a strain channel, a column explicitly named `gauge_extension_mm` or `Extensometer extension (mm)` plus `original_gauge_mm` gives engineering strain as `100 × ΔL / L0`. The input must represent gauge extension relative to the undeformed gauge length. Generic crosshead displacement remains displacement. Without a stress channel, specify `area_mm2`, or a known initial section in `geometry`: `{"fixture":"solid_circular","diameter_mm":3}` or `{"fixture":"rectangular_section","width_mm":2,"thickness_mm":1}`. Derived channel provenance accompanies the record.

中文读图时，先看最高达标施加应变与首个未达标周，再核对这两周的实测卸载应力。加载功、返回功、净功都取自实测应力–应变路径，单位为 MJ/m³。卸载割线描述该周两个端点之间的斜率。拉断样品应分别核对 Rp0.2 插值行、最高应力行、骤降前行和进入低载的行。断后标距伸长率还需要独立的断裂依据与两次标距测量。

## Notes and result schema

The CLI takes this object through `--notes`. MCP `inspect_directory` and `analyze_directory` take the same object in `notes`. Each setting can also appear in `records[record_id].recovery`.

```json
{
  "recovery": {
    "reference_stress_MPa": 10,
    "max_unload_extrapolation_MPa": 2.6
  }
}
```

Omit `max_unload_extrapolation_MPa` for interpolation-only analysis. The example above deliberately enables a 2.6 MPa unloading estimate.

Schema 3 adds `recovery_reference_stress_MPa`, `recovery_reference_source`, `recovery_loading_rows`, `recovery_unloading_rows`, `recovery_method`, `recovery_extrapolation`, `recovery_reason`, `matched_applied_pct` and `matched_residual_pp` to cycle results. `recoverable_pp`, `recovery_pct` and `fully_recoverable` now use the same-stress values. The old reversal-to-endpoint change is available as `unload_endpoint_strain_change_pp`. `total_strain_pp`, `residual_segment_pp` and `residual_increment_pp` remain instrument diagnostics. CSV and workbook evidence-list cells contain JSON.

Older runs remain readable and are marked `legacy_endpoint` by queries. Analyze the raw acquisition again to generate the same-stress results in a new run. No existing run needs conversion.
