"""Thread-safe, default-on discrete GPU acceleration for MechCurve (float64).

Backend selection policy (``device="auto"`` by default):
1. Opt-out via ``device="cpu"``, ``configure_device("cpu")``, ``device_context("cpu")``,
   CLI ``--no-gpu`` / ``--device cpu``, ``MECHCURVE_DEVICE=cpu``, ``MECHCURVE_NO_GPU=1``,
   or ``SYNRAD_GPU=0``.
2. Discrete NVIDIA CUDA via CuPy when installed (``float64``).
3. Discrete NVIDIA OpenCL via PyOpenCL (``vendor_id == 0x10DE``, ``cl_khr_fp64``),
   strictly rejecting integrated AMD iGPUs (e.g. ``gfx1036``), Intel iGPUs, and
   software devices.
4. Transparent 100% ``float64`` NumPy CPU fallback on GPU runtime/memory errors.

All input validation runs before GPU dispatch; user/domain errors (``ValueError``,
``TypeError``, ``KeyError``, ``IndexError``, ``FileNotFoundError``) are always raised
and never swallowed into CPU fallback. Exact row-bracketing same-stress recovery
decisions remain strictly deterministic in ``mechcurve.recovery``.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math
import os
import threading
from typing import Any, Iterator
import warnings

import numpy as np

NVIDIA_VENDOR_ID = 0x10DE
AMD_VENDOR_ID = 0x1002
_VALID_DEVICES = frozenset({"auto", "gpu", "cuda", "cupy", "opencl", "cpu"})
_FALSY_ENV = frozenset({"0", "false", "no", "off", "cpu", "none"})
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})
_INTEGRATED_NAME_TOKENS = (
    "gfx1036",
    "radeon(tm) graphics",
    "amd radeon graphics",
    "intel(r) uhd",
    "intel(r) iris",
    "intel(r) hd graphics",
    "llvmpipe",
    "microsoft basic",
    "swiftshader",
)
_USER_ERRORS = (ValueError, TypeError, KeyError, IndexError, FileNotFoundError)

_GPU_LOCK = threading.RLock()
_THREAD_STATE = threading.local()
_GLOBAL_DEVICE: str | None = None
_CUPY_PROBE_DONE = False
_CUPY_MODULE: Any = None
_CUPY_DEVICE_NAME: str | None = None
_CUPY_COMPUTE_UNITS: int | None = None
_CUPY_RESAMPLE_KERNEL: Any = None
_OPENCL_PROBE_DONE = False
_OPENCL_STATE: dict[str, Any] | None = None

_CUDA_BATCH_RESAMPLE_SOURCE = r"""
extern "C" __global__ void batch_resample_curves_cuda(
    const double *x_curves,
    const double *y_curves,
    const double *x_grid,
    const int n_curves,
    const int curve_len,
    const int grid_len,
    double *out
) {
    int g = blockDim.x * blockIdx.x + threadIdx.x;
    int c = blockDim.y * blockIdx.y + threadIdx.y;
    if (g >= grid_len || c >= n_curves) return;

    int base = c * curve_len;
    double target = x_grid[g];
    if (!isfinite(target) || curve_len < 2) {
        out[c * grid_len + g] = nan("");
        return;
    }
    double x0 = x_curves[base];
    double xn = x_curves[base + curve_len - 1];
    if (!isfinite(x0) || !isfinite(xn) || target < x0 || target > xn) {
        out[c * grid_len + g] = nan("");
        return;
    }

    int lo = 0;
    int hi = curve_len - 1;
    while (lo + 1 < hi) {
        int mid = (lo + hi) >> 1;
        if (x_curves[base + mid] <= target) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    double xa = x_curves[base + lo];
    double xb = x_curves[base + hi];
    double ya = y_curves[base + lo];
    double yb = y_curves[base + hi];
    if (!isfinite(xa) || !isfinite(xb) || !isfinite(ya) || !isfinite(yb)) {
        out[c * grid_len + g] = nan("");
        return;
    }
    if (xb == xa) {
        out[c * grid_len + g] = ya;
        return;
    }
    double t = (target - xa) / (xb - xa);
    out[c * grid_len + g] = ya + t * (yb - ya);
}
"""


_OPENCL_KERNEL_SOURCE = r"""
#pragma OPENCL EXTENSION cl_khr_fp64 : enable

__kernel void trapezoidal_chunks(
    __global const double *x,
    __global const double *y,
    const int n_segments,
    const int chunk_size,
    const double scale,
    __global double *chunk_sums
) {
    int cid = get_global_id(0);
    int start = cid * chunk_size;
    if (start >= n_segments) return;
    int stop = start + chunk_size;
    if (stop > n_segments) stop = n_segments;

    double acc = 0.0;
    for (int i = start; i < stop; ++i) {
        acc += scale * (y[i] + y[i + 1]) * (x[i + 1] - x[i]);
    }
    chunk_sums[cid] = acc;
}

__kernel void ols_centered_chunks(
    __global const double *x,
    __global const double *y,
    const int n,
    const int chunk_size,
    const double x_mean,
    const double y_mean,
    __global double *out_sxx,
    __global double *out_sxy,
    __global double *out_syy
) {
    int cid = get_global_id(0);
    int start = cid * chunk_size;
    if (start >= n) return;
    int stop = start + chunk_size;
    if (stop > n) stop = n;

    double sxx = 0.0;
    double sxy = 0.0;
    double syy = 0.0;
    for (int i = start; i < stop; ++i) {
        double dx = x[i] - x_mean;
        double dy = y[i] - y_mean;
        sxx += dx * dx;
        sxy += dx * dy;
        syy += dy * dy;
    }
    out_sxx[cid] = sxx;
    out_sxy[cid] = sxy;
    out_syy[cid] = syy;
}

__kernel void sliding_window_modulus(
    __global const double *strain_pct,
    __global const double *stress_MPa,
    const int n_windows,
    const int window_size,
    __global double *out_modulus_GPa,
    __global double *out_r2
) {
    int idx = get_global_id(0);
    if (idx >= n_windows) return;

    double inv_w = 1.0 / (double)window_size;
    double sx = 0.0;
    double sy = 0.0;
    for (int k = 0; k < window_size; ++k) {
        double xv = strain_pct[idx + k] * 0.01;
        double yv = stress_MPa[idx + k];
        if (!isfinite(xv) || !isfinite(yv)) {
            out_modulus_GPa[idx] = NAN;
            out_r2[idx] = NAN;
            return;
        }
        sx += xv;
        sy += yv;
    }
    double xm = sx * inv_w;
    double ym = sy * inv_w;
    double sxx = 0.0;
    double sxy = 0.0;
    double syy = 0.0;
    for (int k = 0; k < window_size; ++k) {
        double dx = strain_pct[idx + k] * 0.01 - xm;
        double dy = stress_MPa[idx + k] - ym;
        sxx += dx * dx;
        sxy += dx * dy;
        syy += dy * dy;
    }
    if (sxx <= 0.0 || syy <= 0.0) {
        out_modulus_GPa[idx] = NAN;
        out_r2[idx] = NAN;
        return;
    }
    double slope_MPa = sxy / sxx;
    double r2 = (sxy * sxy) / (sxx * syy);
    if (r2 > 1.0) r2 = 1.0;
    if (r2 < 0.0) r2 = 0.0;
    out_modulus_GPa[idx] = slope_MPa * 0.001;
    out_r2[idx] = r2;
}

__kernel void savgol_fir_1d(
    __global const double *y,
    __global const double *coeffs,
    const int n,
    const int window_length,
    __global double *out
) {
    int idx = get_global_id(0);
    if (idx >= n) return;
    int radius = window_length >> 1;
    double acc = 0.0;
    for (int k = 0; k < window_length; ++k) {
        int pos = idx + k - radius;
        if (pos < 0) pos = 0;
        if (pos >= n) pos = n - 1;
        acc += coeffs[k] * y[pos];
    }
    out[idx] = acc;
}

__kernel void batch_resample_curves(
    __global const double *x_curves,
    __global const double *y_curves,
    __global const double *x_grid,
    const int n_curves,
    const int curve_len,
    const int grid_len,
    __global double *out
) {
    int g = get_global_id(0);
    int c = get_global_id(1);
    if (g >= grid_len || c >= n_curves) return;

    int base = c * curve_len;
    double target = x_grid[g];
    if (!isfinite(target) || curve_len < 2) {
        out[c * grid_len + g] = NAN;
        return;
    }
    double x0 = x_curves[base];
    double xn = x_curves[base + curve_len - 1];
    if (!isfinite(x0) || !isfinite(xn) || target < x0 || target > xn) {
        out[c * grid_len + g] = NAN;
        return;
    }

    int lo = 0;
    int hi = curve_len - 1;
    while (lo + 1 < hi) {
        int mid = (lo + hi) >> 1;
        if (x_curves[base + mid] <= target) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    double xa = x_curves[base + lo];
    double xb = x_curves[base + hi];
    double ya = y_curves[base + lo];
    double yb = y_curves[base + hi];
    if (!isfinite(xa) || !isfinite(xb) || !isfinite(ya) || !isfinite(yb)) {
        out[c * grid_len + g] = NAN;
        return;
    }
    if (xb == xa) {
        out[c * grid_len + g] = ya;
        return;
    }
    double t = (target - xa) / (xb - xa);
    out[c * grid_len + g] = ya + t * (yb - ya);
}

__kernel void batch_cycle_hysteresis(
    __global const double *strain_pct,
    __global const double *stress_MPa,
    __global const int *starts,
    __global const int *turns,
    __global const int *ends,
    const int n_cycles,
    __global double *out_loading,
    __global double *out_returned,
    __global double *out_net
) {
    int cid = get_global_id(0);
    if (cid >= n_cycles) return;

    int s = starts[cid];
    int t = turns[cid];
    int e = ends[cid];
    double up = 0.0;
    for (int i = s; i < t; ++i) {
        double e1 = strain_pct[i], e2 = strain_pct[i + 1];
        double s1 = stress_MPa[i], s2 = stress_MPa[i + 1];
        if (!isfinite(e1) || !isfinite(e2) || !isfinite(s1) || !isfinite(s2)) {
            out_loading[cid] = NAN;
            out_returned[cid] = NAN;
            out_net[cid] = NAN;
            return;
        }
        up += 0.005 * (s1 + s2) * (e2 - e1);
    }
    double down = 0.0;
    for (int i = t; i < e; ++i) {
        double e1 = strain_pct[i], e2 = strain_pct[i + 1];
        double s1 = stress_MPa[i], s2 = stress_MPa[i + 1];
        if (!isfinite(e1) || !isfinite(e2) || !isfinite(s1) || !isfinite(s2)) {
            out_loading[cid] = NAN;
            out_returned[cid] = NAN;
            out_net[cid] = NAN;
            return;
        }
        down += 0.005 * (s1 + s2) * (e2 - e1);
    }
    out_loading[cid] = up;
    out_returned[cid] = -down;
    out_net[cid] = up + down;
}
"""


@dataclass(frozen=True)
class GPUInfo:
    """Resolved runtime compute device descriptor."""

    backend: str  # "cupy", "opencl", or "cpu"
    device_name: str
    vendor_id: int | None
    compute_units: int | None
    fp64_supported: bool
    available: bool


def _normalize_device(device: str | None) -> str:
    if device is None:
        return "auto"
    if not isinstance(device, str):
        raise TypeError(f"device must be a string or None, got {type(device).__name__}.")
    norm = device.strip().lower()
    if norm not in _VALID_DEVICES:
        raise ValueError(
            f"Unsupported device {device!r}; expected one of {sorted(_VALID_DEVICES)}."
        )
    return norm


def _env_disables_gpu() -> bool:
    if os.environ.get("SYNRAD_GPU", "").strip().lower() in _FALSY_ENV:
        return True
    if os.environ.get("MECHCURVE_NO_GPU", "").strip().lower() in _TRUTHY_ENV:
        return True
    if os.environ.get("MECHCURVE_DEVICE", "").strip().lower() in _FALSY_ENV:
        return True
    return False


def _env_preferred_device() -> str | None:
    mc_dev = os.environ.get("MECHCURVE_DEVICE", "").strip().lower()
    if mc_dev in _VALID_DEVICES:
        return mc_dev
    if _env_disables_gpu():
        return "cpu"
    return None


def configure_device(device: str | None) -> None:
    """Set the process-wide default compute device (None restores env/auto policy)."""
    normalized = None if device is None else _normalize_device(device)
    with _GPU_LOCK:
        global _GLOBAL_DEVICE
        _GLOBAL_DEVICE = normalized


def get_configured_device() -> str:
    """Return the active default device policy for the current thread."""
    stack = getattr(_THREAD_STATE, "device_stack", None)
    if stack:
        return stack[-1]
    with _GPU_LOCK:
        if _GLOBAL_DEVICE is not None:
            return _GLOBAL_DEVICE
    env_dev = _env_preferred_device()
    return env_dev if env_dev is not None else "auto"


@contextmanager
def device_context(device: str) -> Iterator[None]:
    """Temporarily override the MechCurve compute device on the current thread."""
    normalized = _normalize_device(device)
    stack = getattr(_THREAD_STATE, "device_stack", None)
    if stack is None:
        stack = []
        _THREAD_STATE.device_stack = stack
    stack.append(normalized)
    try:
        yield
    finally:
        stack.pop()


def _is_rejected_opencl_device(dev: Any) -> bool:
    name = str(getattr(dev, "name", "") or "").strip().lower()
    if any(token in name for token in _INTEGRATED_NAME_TOKENS):
        return True
    vendor_id = int(getattr(dev, "vendor_id", 0) or 0)
    cu = int(getattr(dev, "max_compute_units", 0) or 0)
    extensions = str(getattr(dev, "extensions", "") or "")
    if "cl_khr_fp64" not in extensions:
        return True
    host_unified = bool(getattr(dev, "host_unified_memory", False))
    if vendor_id != NVIDIA_VENDOR_ID and host_unified:
        return True
    if vendor_id == AMD_VENDOR_ID and cu <= 4:
        return True
    if cu < 2:
        return True
    return False


def _select_opencl_device(platforms: Any | None = None) -> tuple[Any, Any] | None:
    """Select the highest-ranked discrete fp64 GPU, prioritizing NVIDIA (0x10DE)."""
    gpu_type_mask = 4  # CL_DEVICE_TYPE_GPU
    if platforms is None:
        import pyopencl as cl

        gpu_type_mask = int(cl.device_type.GPU)
        platforms = cl.get_platforms()

    candidates: list[tuple[tuple[int, int, int], Any, Any]] = []
    for platform in platforms:
        try:
            devices = platform.get_devices()
        except Exception:
            continue
        for dev in devices:
            dev_type = int(getattr(dev, "type", 0) or 0)
            if (dev_type & gpu_type_mask) == 0:
                continue
            if _is_rejected_opencl_device(dev):
                continue
            vendor_id = int(getattr(dev, "vendor_id", 0) or 0)
            cu = int(getattr(dev, "max_compute_units", 0) or 0)
            mem = int(getattr(dev, "global_mem_size", 0) or 0)
            rank = (1 if vendor_id == NVIDIA_VENDOR_ID else 0, cu, mem)
            candidates.append((rank, platform, dev))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, platform, dev = candidates[0]
    return platform, dev


def _get_cupy() -> tuple[Any, str, int | None] | None:
    global _CUPY_PROBE_DONE, _CUPY_MODULE, _CUPY_DEVICE_NAME, _CUPY_COMPUTE_UNITS
    with _GPU_LOCK:
        if _CUPY_PROBE_DONE:
            return (
                (_CUPY_MODULE, _CUPY_DEVICE_NAME, _CUPY_COMPUTE_UNITS)
                if _CUPY_MODULE is not None and _CUPY_DEVICE_NAME
                else None
            )
        _CUPY_PROBE_DONE = True
        try:
            import cupy as cp

            if int(cp.cuda.runtime.getDeviceCount()) <= 0:
                return None
            props = cp.cuda.runtime.getDeviceProperties(0)
            raw_name = props.get("name", b"NVIDIA CUDA GPU")
            name = (
                raw_name.decode("utf-8", errors="replace")
                if isinstance(raw_name, bytes)
                else str(raw_name)
            )
            if any(token in name.lower() for token in _INTEGRATED_NAME_TOKENS):
                return None
            probe = cp.asarray([1.0, 2.0], dtype=cp.float64)
            if float((probe * probe).sum().get()) != 5.0:
                return None
            sm_raw = props.get("multiProcessorCount")
            sm_count = int(sm_raw) if sm_raw is not None else None
            _CUPY_MODULE = cp
            _CUPY_DEVICE_NAME = name
            _CUPY_COMPUTE_UNITS = sm_count
            return cp, name, sm_count
        except Exception:
            _CUPY_MODULE = None
            _CUPY_DEVICE_NAME = None
            _CUPY_COMPUTE_UNITS = None
            return None


def _get_opencl_state() -> dict[str, Any] | None:
    global _OPENCL_PROBE_DONE, _OPENCL_STATE
    with _GPU_LOCK:
        if _OPENCL_PROBE_DONE:
            return _OPENCL_STATE
        _OPENCL_PROBE_DONE = True
        try:
            import pyopencl as cl

            selected = _select_opencl_device()
            if selected is None:
                return None
            _, dev = selected
            ctx = cl.Context([dev])
            queue = cl.CommandQueue(ctx)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", category=cl.CompilerWarning)
                program = cl.Program(ctx, _OPENCL_KERNEL_SOURCE).build()
            kernels = {
                "trapezoidal_chunks": cl.Kernel(program, "trapezoidal_chunks"),
                "ols_centered_chunks": cl.Kernel(program, "ols_centered_chunks"),
                "sliding_window_modulus": cl.Kernel(program, "sliding_window_modulus"),
                "savgol_fir_1d": cl.Kernel(program, "savgol_fir_1d"),
                "batch_resample_curves": cl.Kernel(program, "batch_resample_curves"),
                "batch_cycle_hysteresis": cl.Kernel(program, "batch_cycle_hysteresis"),
            }
            _OPENCL_STATE = {
                "cl": cl,
                "device": dev,
                "context": ctx,
                "queue": queue,
                "program": program,
                "kernels": kernels,
                "device_name": str(dev.name).strip(),
                "vendor_id": int(dev.vendor_id),
                "compute_units": int(dev.max_compute_units),
            }
            return _OPENCL_STATE
        except Exception:
            _OPENCL_STATE = None
            return None


def resolve_device(device: str | None = None) -> GPUInfo:
    """Resolve the active compute backend for a requested device string."""
    requested = get_configured_device() if device is None else _normalize_device(device)
    if requested == "cpu":
        return GPUInfo("cpu", "CPU (NumPy)", None, os.cpu_count(), True, False)
    if requested == "auto" and _env_disables_gpu():
        return GPUInfo("cpu", "CPU (NumPy)", None, os.cpu_count(), True, False)

    if requested in {"auto", "gpu", "cuda", "cupy"}:
        cupy_info = _get_cupy()
        if cupy_info is not None:
            _, name, sm_count = cupy_info
            return GPUInfo("cupy", name, NVIDIA_VENDOR_ID, sm_count, True, True)
        if requested in {"cuda", "cupy"}:
            return GPUInfo("cpu", "CPU (NumPy)", None, os.cpu_count(), True, False)

    if requested in {"auto", "gpu", "opencl"}:
        cl_state = _get_opencl_state()
        if cl_state is not None:
            return GPUInfo(
                "opencl",
                cl_state["device_name"],
                cl_state["vendor_id"],
                cl_state["compute_units"],
                True,
                True,
            )

    return GPUInfo("cpu", "CPU (NumPy)", None, os.cpu_count(), True, False)


def gpu_info(device: str | None = None) -> GPUInfo:
    """Public alias returning the resolved GPU/CPU device descriptor."""
    return resolve_device(device)


def _validate_real_scalar(value: Any, name: str) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, float, np.integer, np.floating)
    ):
        raise TypeError(f"{name} must be a real finite number.")
    out = float(value)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be a finite number.")
    return out


def _validate_int_scalar(value: Any, name: str) -> int:
    if isinstance(value, (bool, np.bool_)) or not isinstance(
        value, (int, np.integer)
    ):
        raise TypeError(f"{name} must be an integer.")
    return int(value)


def reset_gpu_cache() -> None:
    """Clear cached CuPy/OpenCL probe state (primarily for tests)."""
    global _CUPY_PROBE_DONE, _CUPY_MODULE, _CUPY_DEVICE_NAME, _CUPY_COMPUTE_UNITS
    global _CUPY_RESAMPLE_KERNEL, _OPENCL_PROBE_DONE, _OPENCL_STATE
    with _GPU_LOCK:
        _CUPY_PROBE_DONE = False
        _CUPY_MODULE = None
        _CUPY_DEVICE_NAME = None
        _CUPY_COMPUTE_UNITS = None
        _CUPY_RESAMPLE_KERNEL = None
        _OPENCL_PROBE_DONE = False
        _OPENCL_STATE = None


def _ensure_f64_c(arr: np.ndarray) -> np.ndarray:
    return np.ascontiguousarray(arr, dtype=np.float64)


def _force_gpu_requested(device: str | None) -> bool:
    eff = get_configured_device() if device is None else _normalize_device(device)
    return eff in {"gpu", "cuda", "cupy", "opencl"}


def _cpu_trapezoidal_work(x: np.ndarray, y: np.ndarray, scale: float) -> float:
    if x.size < 2:
        return 0.0
    terms = scale * (y[:-1] + y[1:]) * (x[1:] - x[:-1])
    return float(math.fsum(terms.tolist()))


def trapezoidal_work_gpu(
    x: np.ndarray,
    y: np.ndarray,
    *,
    scale: float = 0.005,
    device: str | None = None,
) -> float:
    """Integrate ``scale * (y[i] + y[i+1]) * (x[i+1] - x[i])`` in float64."""
    x_arr = _ensure_f64_c(np.asarray(x, dtype=np.float64))
    y_arr = _ensure_f64_c(np.asarray(y, dtype=np.float64))
    if x_arr.ndim != 1 or y_arr.ndim != 1 or x_arr.shape != y_arr.shape:
        raise ValueError("x and y must be 1D arrays with identical lengths.")
    scale_val = _validate_real_scalar(scale, "scale")
    n = int(x_arr.size)
    if n < 2:
        return 0.0
    if not (np.isfinite(x_arr).all() and np.isfinite(y_arr).all()):
        return float("nan")

    info = resolve_device(device)
    force_gpu = _force_gpu_requested(device)
    if info.backend == "cpu" or (not force_gpu and n < 8192):
        return _cpu_trapezoidal_work(x_arr, y_arr, scale_val)

    if info.backend == "cupy":
        try:
            with _GPU_LOCK:
                cp = _CUPY_MODULE
                xd = cp.asarray(x_arr)
                yd = cp.asarray(y_arr)
                val = cp.sum(scale_val * (yd[:-1] + yd[1:]) * (xd[1:] - xd[:-1]))
                return float(val.get())
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_trapezoidal_work(x_arr, y_arr, scale_val)

    if info.backend == "opencl":
        try:
            n_seg = n - 1
            chunk = 256
            n_chunks = (n_seg + chunk - 1) // chunk
            with _GPU_LOCK:
                state = _OPENCL_STATE
                cl = state["cl"]
                ctx = state["context"]
                queue = state["queue"]
                kernel = state["kernels"]["trapezoidal_chunks"]
                mf = cl.mem_flags

                bx = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=x_arr)
                by = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=y_arr)
                partials = np.empty(n_chunks, dtype=np.float64)
                bo = cl.Buffer(ctx, mf.WRITE_ONLY, partials.nbytes)
                kernel.set_args(
                    bx, by, np.int32(n_seg), np.int32(chunk), np.float64(scale_val), bo
                )
                cl.enqueue_nd_range_kernel(queue, kernel, (n_chunks,), None)
                cl.enqueue_copy(queue, partials, bo)
                queue.finish()
            return float(math.fsum(partials.tolist()))
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_trapezoidal_work(x_arr, y_arr, scale_val)

    return _cpu_trapezoidal_work(x_arr, y_arr, scale_val)


def _cpu_linear_ols_fit(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float]:
    xm = float(np.mean(x))
    ym = float(np.mean(y))
    dx = x - xm
    dy = y - ym
    sxx = float(np.dot(dx, dx))
    sxy = float(np.dot(dx, dy))
    syy = float(np.dot(dy, dy))
    if sxx <= 0.0 or syy <= 0.0:
        raise ValueError("OLS linear fit requires non-constant x and y.")
    slope = sxy / sxx
    intercept = ym - slope * xm
    ss_res = float(np.sum((y - (slope * x + intercept)) ** 2))
    r2 = 1.0 - ss_res / syy
    return float(slope), float(intercept), float(r2)


def linear_ols_fit_gpu(
    x: np.ndarray,
    y: np.ndarray,
    *,
    device: str | None = None,
) -> tuple[float, float, float]:
    """Compute free-intercept OLS ``(slope, intercept, r2)`` in float64."""
    x_arr = _ensure_f64_c(np.asarray(x, dtype=np.float64))
    y_arr = _ensure_f64_c(np.asarray(y, dtype=np.float64))
    if x_arr.ndim != 1 or y_arr.ndim != 1 or x_arr.shape != y_arr.shape:
        raise ValueError("x and y must be 1D arrays with identical lengths.")
    n = int(x_arr.size)
    if n < 2:
        raise ValueError("OLS linear fit requires at least two points.")
    if not (np.isfinite(x_arr).all() and np.isfinite(y_arr).all()):
        raise ValueError("OLS linear fit requires finite x and y values.")

    info = resolve_device(device)
    force_gpu = _force_gpu_requested(device)
    if info.backend == "cpu" or (not force_gpu and n < 65_536):
        return _cpu_linear_ols_fit(x_arr, y_arr)

    if info.backend == "cupy":
        try:
            with _GPU_LOCK:
                cp = _CUPY_MODULE
                xd = cp.asarray(x_arr)
                yd = cp.asarray(y_arr)
                xm = float(cp.mean(xd).get())
                ym = float(cp.mean(yd).get())
                dx = xd - xm
                dy = yd - ym
                sxx = float(cp.dot(dx, dx).get())
                sxy = float(cp.dot(dx, dy).get())
                syy = float(cp.dot(dy, dy).get())
                if sxx <= 0.0 or syy <= 0.0:
                    raise ValueError("OLS linear fit requires non-constant x and y.")
                slope = sxy / sxx
                intercept = ym - slope * xm
                resid = yd - (slope * xd + intercept)
                ss_res = float(cp.dot(resid, resid).get())
                return float(slope), float(intercept), float(1.0 - ss_res / syy)
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_linear_ols_fit(x_arr, y_arr)

    if info.backend == "opencl":
        try:
            xm = float(np.mean(x_arr))
            ym = float(np.mean(y_arr))
            chunk = 256
            n_chunks = (n + chunk - 1) // chunk
            with _GPU_LOCK:
                state = _OPENCL_STATE
                cl = state["cl"]
                ctx = state["context"]
                queue = state["queue"]
                kernel = state["kernels"]["ols_centered_chunks"]
                mf = cl.mem_flags

                bx = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=x_arr)
                by = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=y_arr)
                p_xx = np.empty(n_chunks, dtype=np.float64)
                p_xy = np.empty(n_chunks, dtype=np.float64)
                p_yy = np.empty(n_chunks, dtype=np.float64)
                bxx = cl.Buffer(ctx, mf.WRITE_ONLY, p_xx.nbytes)
                bxy = cl.Buffer(ctx, mf.WRITE_ONLY, p_xy.nbytes)
                byy = cl.Buffer(ctx, mf.WRITE_ONLY, p_yy.nbytes)

                kernel.set_args(
                    bx, by, np.int32(n), np.int32(chunk), np.float64(xm), np.float64(ym),
                    bxx, bxy, byy,
                )
                cl.enqueue_nd_range_kernel(queue, kernel, (n_chunks,), None)
                cl.enqueue_copy(queue, p_xx, bxx)
                cl.enqueue_copy(queue, p_xy, bxy)
                cl.enqueue_copy(queue, p_yy, byy)
                queue.finish()

            sxx = float(math.fsum(p_xx.tolist()))
            sxy = float(math.fsum(p_xy.tolist()))
            syy = float(math.fsum(p_yy.tolist()))
            if sxx <= 0.0 or syy <= 0.0:
                raise ValueError("OLS linear fit requires non-constant x and y.")
            slope = sxy / sxx
            intercept = ym - slope * xm
            r2 = (sxy * sxy) / (sxx * syy)
            return float(slope), float(intercept), float(min(max(r2, 0.0), 1.0))
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_linear_ols_fit(x_arr, y_arr)

    return _cpu_linear_ols_fit(x_arr, y_arr)


def _cpu_sliding_window_modulus(
    strain_pct: np.ndarray, stress_MPa: np.ndarray, window_size: int
) -> tuple[np.ndarray, np.ndarray]:
    n = int(strain_pct.size)
    n_win = n - window_size + 1
    if n_win <= 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
    from numpy.lib.stride_tricks import sliding_window_view

    xw = sliding_window_view(strain_pct * 0.01, window_size)
    yw = sliding_window_view(stress_MPa, window_size)
    valid = np.isfinite(xw).all(axis=1) & np.isfinite(yw).all(axis=1)
    xm = np.mean(xw, axis=1, keepdims=True)
    ym = np.mean(yw, axis=1, keepdims=True)
    dx = xw - xm
    dy = yw - ym
    sxx = np.sum(dx * dx, axis=1)
    sxy = np.sum(dx * dy, axis=1)
    syy = np.sum(dy * dy, axis=1)
    good = valid & (sxx > 0.0) & (syy > 0.0)
    mod = np.full(n_win, np.nan, dtype=np.float64)
    r2 = np.full(n_win, np.nan, dtype=np.float64)
    mod[good] = (sxy[good] / sxx[good]) * 0.001
    r2[good] = np.clip((sxy[good] ** 2) / (sxx[good] * syy[good]), 0.0, 1.0)
    return mod, r2


def sliding_window_modulus_gpu(
    strain_pct: np.ndarray,
    stress_MPa: np.ndarray,
    window_size: int,
    *,
    device: str | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute sliding-window OLS tangent modulus (GPa) and R² along a stress–strain curve."""
    x_arr = _ensure_f64_c(np.asarray(strain_pct, dtype=np.float64))
    y_arr = _ensure_f64_c(np.asarray(stress_MPa, dtype=np.float64))
    if x_arr.ndim != 1 or y_arr.ndim != 1 or x_arr.shape != y_arr.shape:
        raise ValueError("strain_pct and stress_MPa must be 1D arrays of equal length.")
    w_size = _validate_int_scalar(window_size, "window_size")
    if w_size < 3:
        raise ValueError("window_size must be an integer >= 3.")
    window_size = w_size
    n = int(x_arr.size)
    n_win = n - window_size + 1
    if n_win <= 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)

    info = resolve_device(device)
    force_gpu = _force_gpu_requested(device)
    if info.backend == "cpu" or (not force_gpu and n_win * window_size < 65_536):
        return _cpu_sliding_window_modulus(x_arr, y_arr, window_size)

    if info.backend == "cupy":
        try:
            with _GPU_LOCK:
                cp = _CUPY_MODULE
                xd = cp.asarray(x_arr) * 0.01
                yd = cp.asarray(y_arr)
                xw = cp.lib.stride_tricks.sliding_window_view(xd, window_size)
                yw = cp.lib.stride_tricks.sliding_window_view(yd, window_size)
                valid = cp.isfinite(xw).all(axis=1) & cp.isfinite(yw).all(axis=1)
                xm = cp.mean(xw, axis=1, keepdims=True)
                ym = cp.mean(yw, axis=1, keepdims=True)
                dx = xw - xm
                dy = yw - ym
                sxx = cp.sum(dx * dx, axis=1)
                sxy = cp.sum(dx * dy, axis=1)
                syy = cp.sum(dy * dy, axis=1)
                good = valid & (sxx > 0.0) & (syy > 0.0)
                mod = cp.full(n_win, np.nan, dtype=cp.float64)
                r2 = cp.full(n_win, np.nan, dtype=cp.float64)
                mod[good] = (sxy[good] / sxx[good]) * 0.001
                r2[good] = cp.clip((sxy[good] ** 2) / (sxx[good] * syy[good]), 0.0, 1.0)
                return cp.asnumpy(mod), cp.asnumpy(r2)
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_sliding_window_modulus(x_arr, y_arr, window_size)

    if info.backend == "opencl":
        try:
            with _GPU_LOCK:
                state = _OPENCL_STATE
                cl = state["cl"]
                ctx = state["context"]
                queue = state["queue"]
                kernel = state["kernels"]["sliding_window_modulus"]
                mf = cl.mem_flags

                bx = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=x_arr)
                by = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=y_arr)
                mod = np.empty(n_win, dtype=np.float64)
                r2 = np.empty(n_win, dtype=np.float64)
                bm = cl.Buffer(ctx, mf.WRITE_ONLY, mod.nbytes)
                br = cl.Buffer(ctx, mf.WRITE_ONLY, r2.nbytes)

                kernel.set_args(bx, by, np.int32(n_win), np.int32(window_size), bm, br)
                cl.enqueue_nd_range_kernel(queue, kernel, (n_win,), None)
                cl.enqueue_copy(queue, mod, bm)
                cl.enqueue_copy(queue, r2, br)
                queue.finish()
                return mod, r2
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_sliding_window_modulus(x_arr, y_arr, window_size)

    return _cpu_sliding_window_modulus(x_arr, y_arr, window_size)


def savgol_coefficients(
    window_length: int, polyorder: int = 2, deriv: int = 0, delta: float = 1.0
) -> np.ndarray:
    """Compute exact 1D Savitzky-Golay FIR weights in float64."""
    wl = _validate_int_scalar(window_length, "window_length")
    po = _validate_int_scalar(polyorder, "polyorder")
    dv = _validate_int_scalar(deriv, "deriv")
    dl = _validate_real_scalar(delta, "delta")
    if wl < 1 or wl % 2 == 0:
        raise ValueError("window_length must be an odd positive integer.")
    if po < 0 or po >= wl:
        raise ValueError("polyorder must satisfy 0 <= polyorder < window_length.")
    if dv < 0:
        raise ValueError("deriv must be non-negative.")
    if dl <= 0.0:
        raise ValueError("delta must be finite and positive.")
    if dv > po:
        return np.zeros(wl, dtype=np.float64)

    half = wl // 2
    pos = np.arange(-half, half + 1, dtype=np.float64)
    # Vandermonde columns: 1, x, x^2, ..., x^polyorder
    vand = np.vander(pos, N=po + 1, increasing=True)
    rhs = np.zeros(po + 1, dtype=np.float64)
    rhs[dv] = math.factorial(dv) / (dl ** dv)
    # Solve (V^T V) c = rhs via lstsq on V^T for minimum-norm FIR filter weights
    coeffs, _, _, _ = np.linalg.lstsq(vand.T, rhs, rcond=None)
    return _ensure_f64_c(coeffs)


def _cpu_savgol(y: np.ndarray, coeffs: np.ndarray) -> np.ndarray:
    n = int(y.size)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    half = int(coeffs.size) // 2
    padded = np.pad(y, (half, half), mode="edge")
    # Correlate padded signal with coeffs (out[i] = sum_k coeffs[k] * padded[i + k])
    return np.correlate(padded, coeffs, mode="valid").astype(np.float64, copy=False)


def savgol_smooth_derivative_gpu(
    y: np.ndarray,
    window_length: int,
    polyorder: int = 2,
    deriv: int = 0,
    delta: float = 1.0,
    *,
    device: str | None = None,
) -> np.ndarray:
    """Apply Savitzky-Golay smoothing or derivative FIR filter (edge-clamped) in float64."""
    y_arr = _ensure_f64_c(np.asarray(y, dtype=np.float64))
    if y_arr.ndim != 1:
        raise ValueError("y must be a 1D array.")
    coeffs = savgol_coefficients(window_length, polyorder=polyorder, deriv=deriv, delta=delta)
    n = int(y_arr.size)
    if n == 0:
        return np.empty(0, dtype=np.float64)

    info = resolve_device(device)
    force_gpu = _force_gpu_requested(device)
    if info.backend == "cpu" or (not force_gpu and n * window_length < 65_536):
        return _cpu_savgol(y_arr, coeffs)

    if info.backend == "cupy":
        try:
            with _GPU_LOCK:
                cp = _CUPY_MODULE
                half = window_length // 2
                yd = cp.pad(cp.asarray(y_arr), (half, half), mode="edge")
                cd = cp.asarray(coeffs)
                return cp.asnumpy(cp.correlate(yd, cd, mode="valid"))
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_savgol(y_arr, coeffs)

    if info.backend == "opencl":
        try:
            with _GPU_LOCK:
                state = _OPENCL_STATE
                cl = state["cl"]
                ctx = state["context"]
                queue = state["queue"]
                kernel = state["kernels"]["savgol_fir_1d"]
                mf = cl.mem_flags

                by = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=y_arr)
                bc = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=coeffs)
                out = np.empty(n, dtype=np.float64)
                bo = cl.Buffer(ctx, mf.WRITE_ONLY, out.nbytes)

                kernel.set_args(by, bc, np.int32(n), np.int32(window_length), bo)
                cl.enqueue_nd_range_kernel(queue, kernel, (n,), None)
                cl.enqueue_copy(queue, out, bo)
                queue.finish()
                return out
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_savgol(y_arr, coeffs)

    return _cpu_savgol(y_arr, coeffs)


def _cpu_batch_resample(
    x_curves: np.ndarray, y_curves: np.ndarray, x_grid: np.ndarray
) -> np.ndarray:
    n_curves, curve_len = x_curves.shape
    grid_len = int(x_grid.size)
    out = np.full((n_curves, grid_len), np.nan, dtype=np.float64)
    if n_curves == 0 or grid_len == 0 or curve_len < 2:
        return out
    for c in range(n_curves):
        xc = x_curves[c]
        yc = y_curves[c]
        if not (np.isfinite(xc[0]) and np.isfinite(xc[-1])):
            continue
        in_range = np.isfinite(x_grid) & (x_grid >= xc[0]) & (x_grid <= xc[-1])
        if not np.any(in_range):
            continue
        targets = x_grid[in_range]
        hi = np.searchsorted(xc, targets, side="right")
        hi = np.clip(hi, 1, curve_len - 1)
        lo = hi - 1
        xa, xb = xc[lo], xc[hi]
        ya, yb = yc[lo], yc[hi]
        valid = np.isfinite(xa) & np.isfinite(xb) & np.isfinite(ya) & np.isfinite(yb)
        vals = np.full(targets.size, np.nan, dtype=np.float64)
        same = valid & (xb == xa)
        diff = valid & (xb != xa)
        vals[same] = ya[same]
        vals[diff] = ya[diff] + (targets[diff] - xa[diff]) / (xb[diff] - xa[diff]) * (
            yb[diff] - ya[diff]
        )
        out[c, in_range] = vals
    return out


def batch_resample_curves_gpu(
    x_curves: np.ndarray,
    y_curves: np.ndarray,
    x_grid: np.ndarray,
    *,
    device: str | None = None,
) -> np.ndarray:
    """Resample a batch of monotonic curves ``(N, L)`` onto ``x_grid`` ``(G,)`` without extrapolation."""
    xc = _ensure_f64_c(np.asarray(x_curves, dtype=np.float64))
    yc = _ensure_f64_c(np.asarray(y_curves, dtype=np.float64))
    xg = _ensure_f64_c(np.asarray(x_grid, dtype=np.float64))
    if xc.ndim != 2 or yc.shape != xc.shape:
        raise ValueError("x_curves and y_curves must be 2D arrays with identical shapes.")
    if xg.ndim != 1:
        raise ValueError("x_grid must be a 1D array.")
    n_curves, curve_len = xc.shape
    grid_len = int(xg.size)
    if n_curves == 0 or grid_len == 0 or curve_len < 2:
        return np.full((n_curves, grid_len), np.nan, dtype=np.float64)

    info = resolve_device(device)
    force_gpu = _force_gpu_requested(device)
    if info.backend == "cpu" or (not force_gpu and n_curves * grid_len < 16_384):
        return _cpu_batch_resample(xc, yc, xg)

    if info.backend == "cupy":
        try:
            with _GPU_LOCK:
                global _CUPY_RESAMPLE_KERNEL
                cp = _CUPY_MODULE
                if _CUPY_RESAMPLE_KERNEL is None:
                    _CUPY_RESAMPLE_KERNEL = cp.RawKernel(
                        _CUDA_BATCH_RESAMPLE_SOURCE, "batch_resample_curves_cuda"
                    )
                xd = cp.asarray(xc)
                yd = cp.asarray(yc)
                gd = cp.asarray(xg)
                out = cp.empty((n_curves, grid_len), dtype=cp.float64)
                block = (32, 8)
                grid = (
                    (grid_len + block[0] - 1) // block[0],
                    (n_curves + block[1] - 1) // block[1],
                )
                _CUPY_RESAMPLE_KERNEL(
                    grid,
                    block,
                    (
                        xd,
                        yd,
                        gd,
                        np.int32(n_curves),
                        np.int32(curve_len),
                        np.int32(grid_len),
                        out,
                    ),
                )
                return cp.asnumpy(out)
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_batch_resample(xc, yc, xg)

    if info.backend == "opencl":
        try:
            with _GPU_LOCK:
                state = _OPENCL_STATE
                cl = state["cl"]
                ctx = state["context"]
                queue = state["queue"]
                kernel = state["kernels"]["batch_resample_curves"]
                mf = cl.mem_flags

                bx = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=xc)
                by = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=yc)
                bg = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=xg)
                out = np.empty((n_curves, grid_len), dtype=np.float64)
                bo = cl.Buffer(ctx, mf.WRITE_ONLY, out.nbytes)

                kernel.set_args(
                    bx, by, bg, np.int32(n_curves), np.int32(curve_len), np.int32(grid_len), bo
                )
                cl.enqueue_nd_range_kernel(queue, kernel, (grid_len, n_curves), None)
                cl.enqueue_copy(queue, out, bo)
                queue.finish()
                return out
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_batch_resample(xc, yc, xg)

    return _cpu_batch_resample(xc, yc, xg)


def _cpu_batch_cycle_hysteresis(
    strain_pct: np.ndarray,
    stress_MPa: np.ndarray,
    starts: np.ndarray,
    turns: np.ndarray,
    ends: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n_cycles = int(starts.size)
    loading = np.full(n_cycles, np.nan, dtype=np.float64)
    returned = np.full(n_cycles, np.nan, dtype=np.float64)
    net = np.full(n_cycles, np.nan, dtype=np.float64)
    for idx in range(n_cycles):
        s, t, e = int(starts[idx]), int(turns[idx]), int(ends[idx])
        up_x, up_y = strain_pct[s : t + 1], stress_MPa[s : t + 1]
        dn_x, dn_y = strain_pct[t : e + 1], stress_MPa[t : e + 1]
        if not (
            np.isfinite(up_x).all()
            and np.isfinite(up_y).all()
            and np.isfinite(dn_x).all()
            and np.isfinite(dn_y).all()
        ):
            continue
        up = _cpu_trapezoidal_work(up_x, up_y, 0.005)
        down = _cpu_trapezoidal_work(dn_x, dn_y, 0.005)
        loading[idx] = up
        returned[idx] = -down
        net[idx] = up + down
    return loading, returned, net


def batch_cycle_hysteresis_gpu(
    strain_pct: np.ndarray,
    stress_MPa: np.ndarray,
    starts: np.ndarray,
    turns: np.ndarray,
    ends: np.ndarray,
    *,
    device: str | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute loading, returned, and net hysteresis work (MJ/m³) for batched cycles in float64."""
    x_arr = _ensure_f64_c(np.asarray(strain_pct, dtype=np.float64))
    y_arr = _ensure_f64_c(np.asarray(stress_MPa, dtype=np.float64))
    if x_arr.ndim != 1 or y_arr.ndim != 1 or x_arr.shape != y_arr.shape:
        raise ValueError("strain_pct and stress_MPa must be 1D arrays of equal length.")
    s_raw = np.asarray(starts)
    t_raw = np.asarray(turns)
    e_raw = np.asarray(ends)
    if s_raw.ndim != 1 or t_raw.ndim != 1 or e_raw.ndim != 1:
        raise ValueError("starts, turns, and ends must be 1D integer arrays.")
    if not (s_raw.shape == t_raw.shape == e_raw.shape):
        raise ValueError("starts, turns, and ends must have identical lengths.")
    if s_raw.size > 0 and not (
        np.issubdtype(s_raw.dtype, np.integer)
        and np.issubdtype(t_raw.dtype, np.integer)
        and np.issubdtype(e_raw.dtype, np.integer)
    ):
        raise TypeError("starts, turns, and ends must contain integer indices.")
    s_arr = np.ascontiguousarray(s_raw, dtype=np.int32)
    t_arr = np.ascontiguousarray(t_raw, dtype=np.int32)
    e_arr = np.ascontiguousarray(e_raw, dtype=np.int32)
    n_cycles = int(s_arr.size)
    if n_cycles == 0:
        empty = np.empty(0, dtype=np.float64)
        return empty, empty.copy(), empty.copy()
    n_pts = int(x_arr.size)
    if (
        int(s_arr.min()) < 0
        or int(e_arr.max()) >= n_pts
        or bool(np.any(s_arr >= t_arr))
        or bool(np.any(t_arr >= e_arr))
    ):
        raise IndexError("Cycle indices must satisfy 0 <= start < turn < end < len(strain_pct).")

    info = resolve_device(device)
    force_gpu = _force_gpu_requested(device)
    total_steps = int(np.sum(e_arr - s_arr))
    if info.backend == "cpu" or (not force_gpu and total_steps < 16_384):
        return _cpu_batch_cycle_hysteresis(x_arr, y_arr, s_arr, t_arr, e_arr)

    if info.backend == "cupy":
        try:
            with _GPU_LOCK:
                cp = _CUPY_MODULE
                xd = cp.asarray(x_arr)
                yd = cp.asarray(y_arr)
                valid_pt = cp.isfinite(xd) & cp.isfinite(yd)
                seg_valid = valid_pt[:-1] & valid_pt[1:]
                seg_work = cp.where(
                    seg_valid, 0.005 * (yd[:-1] + yd[1:]) * (xd[1:] - xd[:-1]), 0.0
                )
                prefix_work = cp.concatenate([cp.zeros(1, dtype=cp.float64), cp.cumsum(seg_work)])
                prefix_bad = cp.concatenate(
                    [cp.zeros(1, dtype=cp.int64), cp.cumsum((~seg_valid).astype(cp.int64))]
                )
                sd = cp.asarray(s_arr, dtype=cp.int64)
                td = cp.asarray(t_arr, dtype=cp.int64)
                ed = cp.asarray(e_arr, dtype=cp.int64)
                up = prefix_work[td] - prefix_work[sd]
                down = prefix_work[ed] - prefix_work[td]
                bad = (prefix_bad[ed] - prefix_bad[sd]) > 0
                up = cp.where(bad, np.nan, up)
                ret = cp.where(bad, np.nan, -down)
                net = cp.where(bad, np.nan, up + down)
                return cp.asnumpy(up), cp.asnumpy(ret), cp.asnumpy(net)
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_batch_cycle_hysteresis(x_arr, y_arr, s_arr, t_arr, e_arr)

    if info.backend == "opencl":
        try:
            with _GPU_LOCK:
                state = _OPENCL_STATE
                cl = state["cl"]
                ctx = state["context"]
                queue = state["queue"]
                kernel = state["kernels"]["batch_cycle_hysteresis"]
                mf = cl.mem_flags

                bx = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=x_arr)
                by = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=y_arr)
                bs = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=s_arr)
                bt = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=t_arr)
                be = cl.Buffer(ctx, mf.READ_ONLY | mf.COPY_HOST_PTR, hostbuf=e_arr)
                loading = np.empty(n_cycles, dtype=np.float64)
                returned = np.empty(n_cycles, dtype=np.float64)
                net = np.empty(n_cycles, dtype=np.float64)
                bl = cl.Buffer(ctx, mf.WRITE_ONLY, loading.nbytes)
                br = cl.Buffer(ctx, mf.WRITE_ONLY, returned.nbytes)
                bn = cl.Buffer(ctx, mf.WRITE_ONLY, net.nbytes)

                kernel.set_args(
                    bx, by, bs, bt, be, np.int32(n_cycles), bl, br, bn
                )
                cl.enqueue_nd_range_kernel(queue, kernel, (n_cycles,), None)
                cl.enqueue_copy(queue, loading, bl)
                cl.enqueue_copy(queue, returned, br)
                cl.enqueue_copy(queue, net, bn)
                queue.finish()
                return loading, returned, net
        except _USER_ERRORS:
            raise
        except Exception:
            return _cpu_batch_cycle_hysteresis(x_arr, y_arr, s_arr, t_arr, e_arr)

    return _cpu_batch_cycle_hysteresis(x_arr, y_arr, s_arr, t_arr, e_arr)
