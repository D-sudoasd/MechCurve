"""Adversarial GPU acceleration, device-policy, concurrency, and audit tests for MechCurve."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from mechcurve import axial, cli, gpu, mechanics, pipeline


@dataclass
class _MockDevice:
    name: str
    vendor_id: int
    max_compute_units: int
    global_mem_size: int
    extensions: str = "cl_khr_fp64"
    type: int = 4  # CL_DEVICE_TYPE_GPU
    host_unified_memory: bool = False


class _MockPlatform:
    def __init__(self, name: str, devices: list[_MockDevice]) -> None:
        self.name = name
        self._devices = devices

    def get_devices(self) -> list[_MockDevice]:
        return list(self._devices)


def _available_gpu_backends() -> list[str]:
    backends: list[str] = []
    for name in ("cupy", "opencl"):
        if gpu.gpu_info(name).backend == name:
            backends.append(name)
    return backends


_GPU_BACKENDS = _available_gpu_backends()


def test_opencl_selection_prefers_discrete_nvidia_and_rejects_gfx1036():
    amd_igpu = _MockDevice(
        name="gfx1036",
        vendor_id=gpu.AMD_VENDOR_ID,
        max_compute_units=1,
        global_mem_size=int(36.03 * 1024**3),
        extensions="cl_khr_fp64",
        host_unified_memory=True,
    )
    nvidia_rtx = _MockDevice(
        name="NVIDIA GeForce RTX 5060 Ti",
        vendor_id=gpu.NVIDIA_VENDOR_ID,
        max_compute_units=36,
        global_mem_size=16 * 1024**3,
        extensions="cl_khr_fp64",
        host_unified_memory=False,
    )
    no_fp64_gpu = _MockDevice(
        name="Discrete GPU Without FP64",
        vendor_id=gpu.NVIDIA_VENDOR_ID,
        max_compute_units=48,
        global_mem_size=24 * 1024**3,
        extensions="cl_khr_byte_addressable_store",
        host_unified_memory=False,
    )

    platforms = [
        _MockPlatform("AMD Accelerated Parallel Processing", [amd_igpu]),
        _MockPlatform("NVIDIA CUDA", [no_fp64_gpu, nvidia_rtx]),
    ]
    selected = gpu._select_opencl_device(platforms=platforms)
    assert selected is not None
    _, dev = selected
    assert dev.name == "NVIDIA GeForce RTX 5060 Ti"
    assert dev.vendor_id == gpu.NVIDIA_VENDOR_ID

    # Standalone AMD gfx1036 iGPU must be strictly rejected
    assert (
        gpu._select_opencl_device(
            platforms=[_MockPlatform("AMD Accelerated Parallel Processing", [amd_igpu])]
        )
        is None
    )
    # Non-fp64 GPU must be strictly rejected
    assert (
        gpu._select_opencl_device(
            platforms=[_MockPlatform("NVIDIA CUDA", [no_fp64_gpu])]
        )
        is None
    )


def test_real_hardware_selects_discrete_nvidia_and_opt_out_env(monkeypatch):
    monkeypatch.delenv("SYNRAD_GPU", raising=False)
    monkeypatch.delenv("MECHCURVE_DEVICE", raising=False)
    monkeypatch.delenv("MECHCURVE_NO_GPU", raising=False)
    gpu.configure_device(None)

    info = gpu.gpu_info("auto")
    assert info.available is True
    assert info.backend in {"cupy", "opencl"}
    assert info.vendor_id == gpu.NVIDIA_VENDOR_ID
    assert info.fp64_supported is True
    assert "gfx1036" not in info.device_name.lower()
    assert "nvidia" in info.device_name.lower()

    # OpenCL backend directly selects discrete NVIDIA as well
    ocl_info = gpu.gpu_info("opencl")
    assert ocl_info.backend == "opencl"
    assert ocl_info.vendor_id == gpu.NVIDIA_VENDOR_ID
    assert "gfx1036" not in ocl_info.device_name.lower()

    # Opt-out environment variables force CPU cleanly
    for var, val in (
        ("SYNRAD_GPU", "0"),
        ("MECHCURVE_DEVICE", "cpu"),
        ("MECHCURVE_NO_GPU", "1"),
    ):
        monkeypatch.setenv(var, val)
        assert gpu.gpu_info("auto").backend == "cpu"
        assert gpu.gpu_info("auto").available is False
        monkeypatch.delenv(var)

    # Context manager overrides and restores cleanly
    with gpu.device_context("cpu"):
        assert gpu.gpu_info().backend == "cpu"
    assert gpu.gpu_info().available is True

    # Invalid device arguments raise explicit errors, never silently fall back
    with pytest.raises(ValueError):
        gpu.gpu_info("tpu")
    with pytest.raises(TypeError):
        gpu.gpu_info(123)  # type: ignore[arg-type]


@pytest.mark.parametrize("backend", _GPU_BACKENDS)
def test_gpu_kernels_float64_equivalence_and_exact_savgol(backend: str):
    rng = np.random.default_rng(42)
    n = 12_000
    strain = np.linspace(0.0, 6.0, n, dtype=np.float64)
    stress = 210.0 * np.sin(0.5 * strain) + 30.0 * strain + rng.normal(0.0, 0.05, n)

    # 1. Trapezoidal work integral
    w_cpu = gpu.trapezoidal_work_gpu(strain, stress, scale=0.005, device="cpu")
    w_gpu = gpu.trapezoidal_work_gpu(strain, stress, scale=0.005, device=backend)
    assert abs(w_gpu - w_cpu) < 1e-10

    # 2. Linear OLS fit
    ols_cpu = gpu.linear_ols_fit_gpu(strain, stress, device="cpu")
    ols_gpu = gpu.linear_ols_fit_gpu(strain, stress, device=backend)
    for a, b in zip(ols_gpu, ols_cpu, strict=True):
        assert abs(a - b) < 1e-10

    # 3. Sliding-window tangent modulus (including a NaN island and flat region)
    s_mod = strain[:2048].copy()
    y_mod = stress[:2048].copy()
    y_mod[500] = np.nan
    y_mod[900:960] = 42.0
    m_cpu, r_cpu = gpu.sliding_window_modulus_gpu(
        s_mod, y_mod, window_size=25, device="cpu"
    )
    m_gpu, r_gpu = gpu.sliding_window_modulus_gpu(
        s_mod, y_mod, window_size=25, device=backend
    )
    assert np.array_equal(np.isnan(m_gpu), np.isnan(m_cpu))
    assert np.array_equal(np.isnan(r_gpu), np.isnan(r_cpu))
    fin = np.isfinite(m_cpu)
    assert np.max(np.abs(m_gpu[fin] - m_cpu[fin])) < 1e-10
    assert np.max(np.abs(r_gpu[fin] - r_cpu[fin])) < 1e-10

    # 4. Savitzky-Golay smoothing and 1st/2nd derivatives on exact quadratic
    dx = 0.05
    t = (np.arange(512, dtype=np.float64) - 256.0) * dx
    poly = 3.5 * t**2 - 1.2 * t + 7.0
    for deriv, exact in ((0, poly), (1, 7.0 * t - 1.2), (2, np.full_like(t, 7.0))):
        sg_cpu = gpu.savgol_smooth_derivative_gpu(
            poly, window_length=21, polyorder=3, deriv=deriv, delta=dx, device="cpu"
        )
        sg_gpu = gpu.savgol_smooth_derivative_gpu(
            poly, window_length=21, polyorder=3, deriv=deriv, delta=dx, device=backend
        )
        assert np.max(np.abs(sg_gpu - sg_cpu)) < 1e-10
        # Interior points recover exact polynomial & derivatives
        assert np.max(np.abs(sg_gpu[20:-20] - exact[20:-20])) < 1e-9

    # 5. Batch curve resampling (including out-of-range NaNs and duplicate x plateau)
    b, m, q = 16, 512, 256
    base_x = np.linspace(0.0, 5.0, m, dtype=np.float64)
    xc = np.tile(base_x, (b, 1))
    xc[3, 100] = xc[3, 99]  # duplicate x step
    yc = np.sin(xc + np.arange(b)[:, None] * 0.1)
    yc[5, 200] = np.nan
    xg = np.linspace(-0.5, 5.5, q, dtype=np.float64)
    xg[10] = np.nan
    rs_cpu = gpu.batch_resample_curves_gpu(xc, yc, xg, device="cpu")
    rs_gpu = gpu.batch_resample_curves_gpu(xc, yc, xg, device=backend)
    assert np.array_equal(np.isnan(rs_gpu), np.isnan(rs_cpu))
    fin_rs = np.isfinite(rs_cpu)
    assert np.max(np.abs(rs_gpu[fin_rs] - rs_cpu[fin_rs])) < 1e-10

    # 6. Batch cycle hysteresis (including a cycle containing NaN)
    cyc_y = stress.copy()
    cyc_y[2500] = np.nan
    starts = np.arange(0, 10_000, 200, dtype=np.int32)
    turns = starts + 100
    ends = starts + 199
    h_cpu = gpu.batch_cycle_hysteresis_gpu(
        strain, cyc_y, starts, turns, ends, device="cpu"
    )
    h_gpu = gpu.batch_cycle_hysteresis_gpu(
        strain, cyc_y, starts, turns, ends, device=backend
    )
    for arr_g, arr_c in zip(h_gpu, h_cpu, strict=True):
        assert np.array_equal(np.isnan(arr_g), np.isnan(arr_c))
        fin_h = np.isfinite(arr_c)
        assert np.max(np.abs(arr_g[fin_h] - arr_c[fin_h])) < 1e-10


@pytest.mark.parametrize("backend", _GPU_BACKENDS)
def test_gpu_adversarial_edge_cases_and_validation(backend: str):
    empty = np.empty(0, dtype=np.float64)
    single = np.array([1.25], dtype=np.float64)
    all_nan = np.full(64, np.nan, dtype=np.float64)
    has_inf = np.array([0.0, 1.0, np.inf, 3.0], dtype=np.float64)

    # Empty & 1-element arrays must never crash OpenCL/CuPy
    assert gpu.trapezoidal_work_gpu(empty, empty, device=backend) == 0.0
    assert gpu.trapezoidal_work_gpu(single, single, device=backend) == 0.0
    assert math.isnan(gpu.trapezoidal_work_gpu(all_nan, all_nan, device=backend))
    assert math.isnan(gpu.trapezoidal_work_gpu(has_inf, has_inf, device=backend))

    m0, r0 = gpu.sliding_window_modulus_gpu(empty, empty, 5, device=backend)
    assert m0.size == 0 and r0.size == 0
    m1, r1 = gpu.sliding_window_modulus_gpu(single, single, 5, device=backend)
    assert m1.size == 0 and r1.size == 0
    mn, rn = gpu.sliding_window_modulus_gpu(all_nan, all_nan, 5, device=backend)
    assert np.all(np.isnan(mn)) and np.all(np.isnan(rn))

    assert gpu.savgol_smooth_derivative_gpu(empty, 5, 2, device=backend).size == 0
    sg1 = gpu.savgol_smooth_derivative_gpu(single, 5, 2, device=backend)
    assert sg1.shape == (1,) and abs(sg1[0] - 1.25) < 1e-12
    assert np.all(np.isnan(gpu.savgol_smooth_derivative_gpu(all_nan, 5, 2, device=backend)))

    rs0 = gpu.batch_resample_curves_gpu(
        np.empty((0, 4)), np.empty((0, 4)), np.array([1.0]), device=backend
    )
    assert rs0.shape == (0, 1)
    rs_empty_grid = gpu.batch_resample_curves_gpu(
        np.zeros((2, 4)), np.zeros((2, 4)), empty, device=backend
    )
    assert rs_empty_grid.shape == (2, 0)

    e_int = np.empty(0, dtype=np.int32)
    hl, hr, hn = gpu.batch_cycle_hysteresis_gpu(
        empty, empty, e_int, e_int, e_int, device=backend
    )
    assert hl.size == 0 and hr.size == 0 and hn.size == 0

    # Non-contiguous, negative-stride, read-only integer views must work identically to CPU
    raw_u16 = np.arange(1000, 0, -1, dtype=np.uint16)
    view_x = raw_u16[::-2]  # negative stride, non-contiguous, uint16
    view_x.flags.writeable = False
    raw_i32 = np.arange(0, 2000, 2, dtype=np.int32)
    view_y = raw_i32[::2]
    view_y.flags.writeable = False

    w_c = gpu.trapezoidal_work_gpu(view_x, view_y, device="cpu")
    w_g = gpu.trapezoidal_work_gpu(view_x, view_y, device=backend)
    assert abs(w_g - w_c) < 1e-10
    o_c = gpu.linear_ols_fit_gpu(view_x, view_y, device="cpu")
    o_g = gpu.linear_ols_fit_gpu(view_x, view_y, device=backend)
    assert max(abs(a - b) for a, b in zip(o_g, o_c, strict=True)) < 1e-10
    sg_c = gpu.savgol_smooth_derivative_gpu(view_y, 11, 2, device="cpu")
    sg_g = gpu.savgol_smooth_derivative_gpu(view_y, 11, 2, device=backend)
    assert np.max(np.abs(sg_g - sg_c)) < 1e-10

    # Validation errors MUST raise and NEVER be swallowed into CPU fallback
    with pytest.raises(ValueError):
        gpu.trapezoidal_work_gpu(np.arange(4), np.arange(5), device=backend)
    with pytest.raises(TypeError):
        gpu.trapezoidal_work_gpu(np.arange(4), np.arange(4), scale=True, device=backend)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        gpu.linear_ols_fit_gpu(single, single, device=backend)
    with pytest.raises(ValueError):
        gpu.linear_ols_fit_gpu(has_inf, has_inf, device=backend)
    with pytest.raises(ValueError):
        gpu.linear_ols_fit_gpu(np.ones(10), np.arange(10), device=backend)
    with pytest.raises(ValueError):
        gpu.sliding_window_modulus_gpu(np.arange(10), np.arange(10), 2, device=backend)
    with pytest.raises(TypeError):
        gpu.sliding_window_modulus_gpu(
            np.arange(10), np.arange(10), True, device=backend  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        gpu.savgol_smooth_derivative_gpu(np.arange(10), 4, 2, device=backend)
    with pytest.raises(ValueError):
        gpu.savgol_smooth_derivative_gpu(np.arange(10), 5, 2, delta=0.0, device=backend)
    with pytest.raises(TypeError):
        gpu.savgol_smooth_derivative_gpu(
            np.arange(10), 5, 2, delta=False, device=backend  # type: ignore[arg-type]
        )
    with pytest.raises(IndexError):
        gpu.batch_cycle_hysteresis_gpu(
            np.arange(10), np.arange(10), [0], [5], [10], device=backend
        )
    with pytest.raises(TypeError):
        gpu.batch_cycle_hysteresis_gpu(
            np.arange(10), np.arange(10), [0.5], [5.0], [9.0], device=backend
        )


def test_gpu_thread_safety_under_concurrent_calls():
    rng = np.random.default_rng(123)
    x = np.linspace(0.0, 10.0, 2048, dtype=np.float64)
    y = 180.0 * np.sin(0.4 * x) + 15.0 * x + rng.normal(0.0, 0.02, x.size)
    ref_w = gpu.trapezoidal_work_gpu(x, y, device="cpu")
    ref_m, _ = gpu.sliding_window_modulus_gpu(x, y, 21, device="cpu")
    ref_sg = gpu.savgol_smooth_derivative_gpu(y, 15, 3, deriv=1, delta=x[1] - x[0], device="cpu")

    backends = _GPU_BACKENDS or ["cpu"]

    def worker(idx: int) -> None:
        dev = backends[idx % len(backends)]
        w = gpu.trapezoidal_work_gpu(x, y, device=dev)
        assert abs(w - ref_w) < 1e-10
        m, _ = gpu.sliding_window_modulus_gpu(x, y, 21, device=dev)
        assert np.max(np.abs(m - ref_m)) < 1e-10
        sg = gpu.savgol_smooth_derivative_gpu(
            y, 15, 3, deriv=1, delta=x[1] - x[0], device=dev
        )
        assert np.max(np.abs(sg - ref_sg)) < 1e-10

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(32)))


def test_gpu_runtime_error_falls_back_cleanly_to_cpu(monkeypatch):
    x = np.linspace(0.0, 4.0, 100, dtype=np.float64)
    y = 200.0 * x + 1.0
    expected_w = gpu.trapezoidal_work_gpu(x, y, device="cpu")
    expected_ols = gpu.linear_ols_fit_gpu(x, y, device="cpu")

    broken_cupy = SimpleNamespace(
        asarray=lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("simulated GPU OOM"))
    )
    monkeypatch.setattr(gpu, "_CUPY_MODULE", broken_cupy)
    monkeypatch.setattr(
        gpu,
        "resolve_device",
        lambda _d=None: gpu.GPUInfo("cupy", "Mock GPU", gpu.NVIDIA_VENDOR_ID, 36, True, True),
    )

    # Runtime GPU error transparently falls back to CPU
    assert abs(gpu.trapezoidal_work_gpu(x, y, device="gpu") - expected_w) < 1e-12
    got_ols = gpu.linear_ols_fit_gpu(x, y, device="gpu")
    assert max(abs(a - b) for a, b in zip(got_ols, expected_ols, strict=True)) < 1e-12

    # User validation errors still raise immediately even when GPU is broken
    with pytest.raises(ValueError):
        gpu.linear_ols_fit_gpu(np.array([1.0]), np.array([2.0]), device="gpu")


def test_large_axial_branch_and_cli_no_gpu_preserve_exact_metrics(tmp_path: Path):
    # Verify large-record (>8192 pts) branch_work & initial_loading_fit match GPU vs CPU
    n = 10_000
    pts = [
        {
            "source_row": i + 1,
            "time_s": i * 0.001,
            "strain_pct": i * 0.0002,
            "stress_MPa": 2.0 * (i * 0.0002) * 100.0 + 1.0,
            "phase": "loading",
        }
        for i in range(n)
    ]
    with gpu.device_context("cpu"):
        w_cpu = axial.branch_work(pts)
        fit_cpu = mechanics.initial_loading_fit(pts, [], n - 1, ordered_only=False)
    with gpu.device_context("gpu"):
        w_gpu = axial.branch_work(pts)
        fit_gpu = mechanics.initial_loading_fit(pts, [], n - 1, ordered_only=False)
    assert w_cpu is not None and w_gpu is not None
    assert abs(w_gpu - w_cpu) < 1e-10
    assert abs(fit_gpu["modulus_GPa"] - fit_cpu["modulus_GPa"]) < 1e-10
    assert abs(fit_gpu["r2"] - fit_cpu["r2"]) < 1e-10

    # Verify CLI --no-gpu vs --device auto on examples/demo produce identical recovery & modulus
    demo = Path(__file__).resolve().parents[1] / "examples" / "demo"
    notes_path = demo / "notes.json"
    out_gpu = tmp_path / "out_gpu"
    out_cpu = tmp_path / "out_cpu"

    rc_gpu = cli.main(
        ["analyze", str(demo), "--output", str(out_gpu), "--notes", str(notes_path), "--lang", "en", "--device", "auto"]
    )
    rc_cpu = cli.main(
        ["analyze", str(demo), "--output", str(out_cpu), "--notes", str(notes_path), "--lang", "en", "--no-gpu"]
    )
    assert rc_gpu == 0 and rc_cpu == 0

    run_gpu = next(p for p in out_gpu.iterdir() if p.is_dir() and p.name.startswith("run-"))
    run_cpu = next(p for p in out_cpu.iterdir() if p.is_dir() and p.name.startswith("run-"))
    sum_gpu = json.loads((run_gpu / "axial-summary.json").read_text(encoding="utf-8"))
    sum_cpu = json.loads((run_cpu / "axial-summary.json").read_text(encoding="utf-8"))
    assert sum_gpu == sum_cpu
    assert len(sum_gpu) == 3
    assert (run_gpu / "cycle-branches.csv").read_text(encoding="utf-8") == (
        run_cpu / "cycle-branches.csv"
    ).read_text(encoding="utf-8")
    assert pipeline.status(run_gpu)["status"] == "complete"
    assert pipeline.status(run_cpu)["status"] == "complete"
