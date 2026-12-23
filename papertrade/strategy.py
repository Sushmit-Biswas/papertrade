"""AST-gated isolated subprocess adapter for graduated QuantCheck Python strategies."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from papertrade.feed import L2Tick

ALLOWED_MODULES: frozenset[str] = frozenset(
    {
        "__future__",
        "math",
        "statistics",
        "numpy",
        "pandas",
        "typing",
        "dataclasses",
        "functools",
        "itertools",
        "collections",
        "datetime",
        "copy",
        "numbers",
    }
)

FORBIDDEN_BUILTINS: frozenset[str] = frozenset(
    {"eval", "exec", "compile", "open", "__import__", "input", "breakpoint", "globals", "locals"}
)


class StrategySecurityError(PermissionError):
    """Raised when graduated strategy code violates static or runtime sandbox policy."""


class StrategyExecutionError(RuntimeError):
    """Raised when sandboxed strategy execution fails or times out."""


def validate_strategy_ast(code: str) -> None:
    """Reject syntax errors, forbidden imports, and dangerous builtin calls before execution."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise StrategySecurityError(f"Strategy syntax error: {exc}") from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_MODULES:
                    raise StrategySecurityError(
                        f"Forbidden import '{alias.name}' at line {node.lineno}."
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                raise StrategySecurityError(
                    f"Relative imports are forbidden at line {node.lineno}."
                )
            root = node.module.split(".")[0]
            if root not in ALLOWED_MODULES:
                raise StrategySecurityError(
                    f"Forbidden import from '{node.module}' at line {node.lineno}."
                )
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_BUILTINS:
            raise StrategySecurityError(
                f"Forbidden builtin call '{node.func.id}()' at line {node.lineno}."
            )


def build_causal_ohlcv_from_feed(feed: list[L2Tick]) -> pd.DataFrame:
    """Convert an L2Tick stream into an OHLCV DataFrame matching QuantCheck's contract."""
    if not feed:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    rows: list[dict[str, Any]] = []
    prev_mid = feed[0].mid_price
    for tick in feed:
        mid = float(tick.mid_price)
        open_px = prev_mid
        close_px = mid
        high_px = max(open_px, close_px, tick.snapshot.asks[0].price if tick.snapshot.asks else mid)
        low_px = min(open_px, close_px, tick.snapshot.bids[0].price if tick.snapshot.bids else mid)
        vol = float(tick.snapshot.traded_buy_volume + tick.snapshot.traded_sell_volume)
        rows.append(
            {
                "timestamp": tick.snapshot.timestamp,
                "open": open_px,
                "high": max(high_px, open_px, close_px),
                "low": max(1e-9, min(low_px, open_px, close_px)),
                "close": close_px,
                "volume": vol,
            }
        )
        prev_mid = mid
    df = pd.DataFrame(rows).set_index("timestamp")
    df.index = pd.to_datetime(df.index, utc=True)
    return df


_WORKER_CODE = r'''
import builtins
import inspect
import json
import os
import sys
from pathlib import Path

bootstrap = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for p in reversed(bootstrap.get("sys_path", [])):
    if p and p not in sys.path:
        sys.path.insert(0, p)

if os.name == "posix":
    try:
        import resource
        mem_bytes = int(bootstrap.get("memory_limit_mb", 1024)) * 1024 * 1024
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard == resource.RLIM_INFINITY or mem_bytes <= hard:
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, hard))
    except Exception:
        pass

import numpy as np
import pandas as pd

ALLOWED = set(bootstrap["allowed_modules"])
FORBIDDEN = set(bootstrap["forbidden_builtins"])
real_import = builtins.__import__

def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = name.split(".")[0]
    if level != 0 or root not in ALLOWED:
        raise ImportError(f"Module '{name}' is not allowed in PaperTrade sandbox.")
    return real_import(name, globals, locals, fromlist, level)

safe_builtins = {k: v for k, v in builtins.__dict__.items() if k not in FORBIDDEN}
safe_builtins["__import__"] = safe_import

code_str = Path(bootstrap["strategy_path"]).read_text(encoding="utf-8")
ns = {"__builtins__": safe_builtins, "__name__": "__papertrade_strategy__"}
exec(compile(code_str, "<strategy>", "exec"), ns, ns)

fn = ns.get("generate_signals")
if not callable(fn):
    raise RuntimeError("Strategy must define callable generate_signals(df, params).")

sig = inspect.signature(fn)
takes_params = len(sig.parameters) >= 2 or any(
    p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
)

df = pd.read_csv(bootstrap["ohlcv_path"])
df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
df = df.set_index("timestamp")
params = bootstrap.get("params") or {}

# Evaluate strictly causally on prefixes? For speed, batch prefix invariance check on last
# tick vs full run is optional; strategies passing QuantCheck have already passed AST + prefix.
raw = fn(df, params) if takes_params else fn(df)
if isinstance(raw, pd.DataFrame):
    arr = raw.iloc[:, 0].reindex(df.index).fillna(0.0).to_numpy(dtype=np.float64)
elif isinstance(raw, pd.Series):
    arr = raw.reindex(df.index).fillna(0.0).to_numpy(dtype=np.float64)
else:
    arr = np.asarray(raw, dtype=np.float64)

if len(arr) != len(df):
    raise ValueError(f"Signal length {len(arr)} != bars {len(df)}.")
arr = np.where(np.isfinite(arr), arr, 0.0)
arr = np.clip(arr, -1.0, 1.0)

# Guard causality via future-bar perturbation + truncation invariance at 25%/50%/75% cutpoints.
def _eval_arr(frame):
    res = fn(frame, params) if takes_params else fn(frame)
    if isinstance(res, pd.DataFrame):
        out = res.iloc[:, 0].reindex(frame.index).fillna(0.0).to_numpy(dtype=np.float64)
    elif isinstance(res, pd.Series):
        out = res.reindex(frame.index).fillna(0.0).to_numpy(dtype=np.float64)
    else:
        out = np.asarray(res, dtype=np.float64)
    return np.clip(np.where(np.isfinite(out), out, 0.0), -1.0, 1.0)

if len(df) >= 20:
    for frac in (0.25, 0.50, 0.75):
        cut = max(5, min(len(df) - 2, int(len(df) * frac)))
        # 1. Truncation invariance
        pref_arr = _eval_arr(df.iloc[:cut])
        if len(pref_arr) != cut or not np.allclose(arr[:cut], pref_arr, atol=1e-9):
            raise ValueError("Causal prefix violation detected in PaperTrade strategy sandbox.")
        # 2. Future perturbation invariance (catches shift(-k), bfill, center=True, global stats)
        df_pert = df.copy()
        for col in ("open", "high", "low", "close"):
            if col in df_pert.columns:
                df_pert.iloc[cut:, df_pert.columns.get_loc(col)] = (
                    df_pert.iloc[cut:, df_pert.columns.get_loc(col)] * 2.5
                )
        pert_arr = _eval_arr(df_pert)
        if len(pert_arr) != len(df) or not np.allclose(arr[:cut], pert_arr[:cut], atol=1e-9):
            raise ValueError("Causal prefix violation detected in PaperTrade strategy sandbox.")

Path(bootstrap["output_path"]).write_text(json.dumps(arr.tolist()), encoding="utf-8")
'''


def _scrubbed_env() -> dict[str, str]:
    # Cap native BLAS/OMP/Arrow thread pools so virtual address space stays under RLIMIT_AS.
    env = {
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "ARROW_NUM_THREADS": "1",
        "ARROW_IO_THREADS": "1",
    }
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    if os.environ.get("TMPDIR"):
        env["TMPDIR"] = os.environ["TMPDIR"]
    return env


def run_strategy_signals_sandboxed(
    code: str,
    feed: list[L2Tick],
    *,
    params: dict[str, Any] | None = None,
    timeout_s: float = 20.0,
    memory_limit_mb: int = 1024,
) -> list[float]:
    """Validate and execute a graduated QuantCheck strategy in an isolated ``python -I`` process."""
    validate_strategy_ast(code)
    if not feed:
        return []
    ohlcv = build_causal_ohlcv_from_feed(feed)

    with tempfile.TemporaryDirectory(prefix="pt_sandbox_") as tmpdir:
        tmp = Path(tmpdir)
        strat_p = tmp / "strategy.py"
        worker_p = tmp / "worker.py"
        ohlcv_p = tmp / "ohlcv.csv"
        out_p = tmp / "signals.json"
        boot_p = tmp / "bootstrap.json"

        strat_p.write_text(code, encoding="utf-8")
        worker_p.write_text(_WORKER_CODE, encoding="utf-8")
        ohlcv.reset_index().to_csv(ohlcv_p, index=False)
        boot_p.write_text(
            json.dumps(
                {
                    "sys_path": [p for p in sys.path if p],
                    "allowed_modules": sorted(ALLOWED_MODULES),
                    "forbidden_builtins": sorted(FORBIDDEN_BUILTINS),
                    "memory_limit_mb": int(memory_limit_mb),
                    "strategy_path": str(strat_p),
                    "ohlcv_path": str(ohlcv_p),
                    "output_path": str(out_p),
                    "params": params or {},
                }
            ),
            encoding="utf-8",
        )

        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(worker_p), str(boot_p)],
                cwd=str(tmp),
                env=_scrubbed_env(),
                capture_output=True,
                text=True,
                timeout=float(timeout_s),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise StrategyExecutionError(
                f"Strategy exceeded sandbox timeout ({timeout_s:.1f}s)."
            ) from exc

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            if "not allowed in PaperTrade sandbox" in err:
                raise StrategySecurityError(err)
            raise StrategyExecutionError(f"Sandbox execution failed (exit {proc.returncode}): {err}")

        values = json.loads(out_p.read_text(encoding="utf-8"))
        return [float(np.clip(float(v), -1.0, 1.0)) if np.isfinite(float(v)) else 0.0 for v in values]
