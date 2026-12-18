"""One source-based playback gain; model inputs and user volume stay unchanged."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

ALGORITHM_VERSION = "source-ebur128-static-gain-v1"
TARGET_LUFS = -18.0
TRUE_PEAK_MARGIN_DB = -1.0
MAX_GAIN_DB = 12.0
ANALYSIS_TIMEOUT_SECONDS = 30
POLICY = {"target_lufs": TARGET_LUFS, "true_peak_margin_db": TRUE_PEAK_MARGIN_DB,
          "max_gain_db": MAX_GAIN_DB}
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def normalization_gain(integrated_lufs: float, true_peak_dbfs: float) -> float:
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
               for value in (integrated_lufs, true_peak_dbfs)):
        return 0.0
    if integrated_lufs <= -70:
        return 0.0
    requested = max(-MAX_GAIN_DB, min(MAX_GAIN_DB, TARGET_LUFS - integrated_lufs))
    return round(max(-MAX_GAIN_DB, min(requested, TRUE_PEAK_MARGIN_DB - true_peak_dbfs)), 6)


def audio_filter(gain_db: float, scale: float = 1.0) -> str:
    """One identical gain for both tracks, times a linear `scale` (a learn step's volume), with a non-amplifying
    peak safety net."""
    if isinstance(gain_db, bool) or not isinstance(gain_db, (int, float)) or not math.isfinite(gain_db) or abs(gain_db) > MAX_GAIN_DB:
        raise ValueError("Normalization gain must be finite and between -12 and 12 dB")
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(scale) or scale < 0:
        raise ValueError("Volume scale must be finite and not negative")
    limit = 10 ** (TRUE_PEAK_MARGIN_DB / 20)
    volume = f"volume={scale:.6f}:precision=float," if scale != 1 else ""
    return (f"lavfi=[volume={gain_db:.6f}dB:precision=float,{volume}"
            f"alimiter=limit={limit:.9f}:level=false:latency=true]")


def _identity(source: Path) -> dict:
    info = source.stat()
    if not source.is_file():
        raise ValueError("Loudness source must be a completed media file")
    return {"path": str(source), "size": info.st_size, "mtime_ns": info.st_mtime_ns}


def _measure(source: Path) -> tuple[float, float]:
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-v", "info", "-i", str(source),
         "-map", "0:a:0", "-vn", "-sn", "-dn", "-af", "ebur128=peak=true:framelog=quiet", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace", check=True, timeout=ANALYSIS_TIMEOUT_SECONDS,
    )
    summary = result.stderr.rsplit("Summary:", 1)[-1]
    integrated = re.search(r"Integrated loudness:\s*I:\s*(\S+)\s+LUFS", summary)
    peak = re.search(r"True peak:\s*Peak:\s*(\S+)\s+dBFS", summary)
    if not integrated or not peak:
        raise ValueError("Source loudness summary is unavailable")
    return float(integrated[1]), float(peak[1])


def prepare_loudness(source: str | Path) -> dict:
    """Measure the complete original once, cached beside its immutable media."""
    try:
        source = Path(source).resolve()
    except (OSError, TypeError, ValueError) as error:
        return {"algorithm_version": ALGORITHM_VERSION, "status": "unavailable", "gain_db": 0.0,
                "integrated_lufs": None, "true_peak_dbfs": None, "cache_path": None, "cache_hit": False,
                "reason": type(error).__name__}
    sidecar = source.with_name(source.name + ".loudness.json")
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(str(source), threading.Lock())
    with lock:
        fallback = {"algorithm_version": ALGORITHM_VERSION, "status": "unavailable", "gain_db": 0.0,
                    "integrated_lufs": None, "true_peak_dbfs": None, "cache_path": str(sidecar), "cache_hit": False}
        started = time.perf_counter()
        try:
            identity = _identity(source)
            if not sidecar.is_symlink():
                try:
                    cached = json.loads(sidecar.read_text())
                    valid_measurement = (cached.get("status") == "silent" and cached.get("gain_db") == 0 or
                        cached.get("status") == "measured" and all(isinstance(cached.get(name), (int, float))
                            and not isinstance(cached[name], bool) and math.isfinite(cached[name])
                            for name in ("integrated_lufs", "true_peak_dbfs")))
                    if (valid_measurement and cached.get("algorithm_version") == ALGORITHM_VERSION and cached.get("policy") == POLICY
                            and cached.get("source") == identity and cached.get("status") in ("measured", "silent")
                            and cached.get("gain_db") == normalization_gain(cached.get("integrated_lufs"), cached.get("true_peak_dbfs"))):
                        return cached | {"cache_path": str(sidecar), "cache_hit": True}
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
            integrated, peak = _measure(source)
            if _identity(source) != identity:
                raise ValueError("Source changed during loudness analysis")
            measured = math.isfinite(integrated) and integrated > -70 and math.isfinite(peak)
            if not measured and not (math.isfinite(integrated) and integrated <= -70 or peak == -math.inf):
                raise ValueError("Source loudness measurement is invalid")
            report = {"algorithm_version": ALGORITHM_VERSION, "policy": POLICY, "source": identity,
                      "status": "measured" if measured else "silent", "gain_db": normalization_gain(integrated, peak),
                      "integrated_lufs": integrated if math.isfinite(integrated) else None,
                      "true_peak_dbfs": peak if math.isfinite(peak) else None,
                      "elapsed_seconds": round(time.perf_counter() - started, 4)}
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=sidecar.parent, prefix=".loudness-", suffix=".json", delete=False) as output:
                    temporary = Path(output.name)
                    if os.name != "nt":
                        os.fchmod(output.fileno(), 0o600)
                    json.dump(report, output, indent=2, allow_nan=False)
                    output.write("\n")
                temporary.replace(sidecar)
            except OSError:
                report["cache_warning"] = "Source loudness cache could not be saved"
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
            return report | {"cache_path": str(sidecar), "cache_hit": False}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return fallback | {"reason": type(error).__name__, "elapsed_seconds": round(time.perf_counter() - started, 4)}
