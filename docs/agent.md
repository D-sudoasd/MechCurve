# Local agent workflow · 本地 Agent 工作流

Install the optional agent dependencies with `python -m pip install -e ".[agent]"`. A host with shell access can use the CLI directly. A host with MCP stdio support can launch the installed `mechcurve-mcp` executable. Substitute the absolute path to your virtual environment if the host does not inherit its PATH.

```json
{
  "mcpServers": {
    "mechcurve": {
      "command": "mechcurve-mcp",
      "args": []
    }
  }
}
```

| Tool | Task |
| --- | --- |
| `list_protocols()` | List supported methods and coordinate pairs. |
| `inspect_directory(input_dir, notes)` | List relative acquisition IDs and associated metadata. |
| `analyze_directory(input_dir, output_dir, notes, lang)` | Read the source directory and create a versioned offline delivery. Supply the notes as a JSON object. Language defaults to `zh`. |
| `summarize_axial(run, sample)` | Read a specimen’s first-loading fit, highest qualifying cycles, first outside the criterion, repeated target visits and terminal evidence. Omit sample to list all formal axial specimens. |
| `read_cycles(run, record, cycle)` | Read a segment or a specific specimen-global cycle. |
| `review_rows(run, record, row, radius)` | Return original observations around a selected physical source row. |
| `verify_delivery(run)` | Recheck artifact hashes and provide paths, counts and parsing failures. |

### Heat-treatment report · 热处理简报

Pass the following notes to `inspect` and `analyze` with `--notes`, or as the
existing MCP `notes` object. Use acquisition IDs returned by inspect and
confirm the cycle program, specimen identity and role against the experiment.

```json
{
  "modulus_window_pct": [0.10, 0.50],
  "recovery": {"reference_stress_MPa": 10},
  "heat_treatment_report": {
    "title": "Heat-treatment comparison",
    "target_strain_pct": 2.1,
    "specimens": [
      {"id": "B01", "record": "B01/cyclic.csv", "steps": []},
      {
        "id": "B02",
        "record": "B02/cyclic.csv",
        "steps": [{"temperature_C": 650, "duration_min": 5}]
      }
    ]
  }
}
```

The list supplies one formal cyclic acquisition per treatment and determines the
table and specimen-page order. An empty `steps` list identifies the as-received
baseline. One or two stages are supported. Only the first complete programmed
visit at the specified nominal target supplies its measured peak stress and
same-stress residual. Each missing measurement remains blank with its evidence
or reason. Add `max_unload_extrapolation_MPa` to `recovery` only when the
experiment permits a short estimate. An explicit positive
`crosshead_speed_mm_min` on a specimen can mark settings different from the
baseline. Optional `heatmap_ranges` fixes color scales for comparison across
reports. For example, `"heatmap_ranges": {"modulus_GPa": [44, 60]}`. The other
keys are `max_recoverable_pct`, `peak_stress_MPa`, `residual_pp`,
`modulus_delta_GPa` and `residual_delta_pp`. The verified run returns `heat_treatment_report` and
`heat_treatment_workbook` paths and records the source rows in `results.json`.

### A reproducible agent task

> Inspect the demo folder and analyze it in English with the supplied notes. Verify the delivery. For Resumed B, return the two 1.3% target visits with acquisition ID, cycle number, comparison stress, same-stress residual and both pairs of evidence rows. Link the specimen sheet and identify which cycle determines the maximum qualifying strain at the stated stress.

The host reads `examples/demo/notes.json` and passes its contents to `analyze_directory`. Capture `run` from the tool response. Query cycle 3 in `resumed-b1.csv` and cycle 4 in `resumed-b2.csv`. For each observation, corroborate `recovery_loading_rows` and `recovery_unloading_rows` with `review_rows`. Results distinguish measured facts, the configured recovery criterion and any interpretation supplied in a note.

### Delivery and reuse

Open the returned `entry` for the most recently verified run in that language. `run.json` holds input and artifact SHA-256 hashes, package runtime versions, font identities, PDF page counts and stage timings. `results.json` holds the event tables and per-specimen fits. The receipt's `stage_metrics` describes the build that created that run. Reopening an identical verified run returns its existing receipt. Changing a sheet layout can reuse both the numerical analysis and independent figure assets. Failed or partial records appear in `failed_records`. The CLI returns exit code 2 for a partial delivery.

### 中文操作顺序

先用 `inspect_directory` 获取原始记录 ID。将样品身份、续测顺序和已知断裂信息写入备注，调用 `analyze_directory`。在返回的 `run` 下，使用 `read_cycles` 和 `review_rows` 核对关键周次及同应力的首载和卸载夹点，再用 `verify_delivery` 检查交付，向实验者提供样品单页、批次报告和逐周表。补充解释应列出对应采集文件和原始行号。

### Mixed protocols and single acquisitions

Pass a file or directory via the existing input argument. Inspect the detected physical channels and classification basis, then analyze with any specimen, geometry or window notes. A visible Excel worksheet has its own record ID. Use that exact ID when examining a reported source row. For a fatigue waveform, `read_cycles` accepts an acquisition-local peak-to-peak excursion number. For other protocol metrics, call `read_cycles` with the record ID alone and read the returned `curve.metrics`. Each metric carries its unit and source rows. [Protocol reference](protocols.md)

### A specimen-first axial query

After `analyze_directory`, call `summarize_axial` with the returned run path. Quote the `record` together with every row. The two entries in `rp02_rows` bracket an interpolated proof stress; the entries `before_row` and `after_row` bracket the measured terminal drop. For resumed specimens read `repeated_targets` to compare visits at identical programmed targets. Use `review_rows` to inspect the underlying observations. The CLI equivalent is `mechcurve summary RUN --sample "Tensile C"`. New runs also provide the compact `axial-summary.json` and per-cycle `cycle-branches.csv` in the offline index.
