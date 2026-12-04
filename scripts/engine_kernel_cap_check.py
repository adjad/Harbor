#!/usr/bin/env python3
"""Check the bundled engine's Metal threadgroup handling on this Mac's GPU.

Run with the engine's own Python against an engine tree that carries the Harbor
overlay (a built Harbor.app's Contents/Resources/engine):

    Harbor.app/Contents/Resources/engine/py/bin/python3 \\
        scripts/engine_kernel_cap_check.py \\
        --engine-root Harbor.app/Contents/Resources/engine

It loads no model and talks to no server. It needs a Metal device, so it
cannot run inside a sandbox that hides the GPU.

What it does:

1. Reports the GPU (MLX's architecture string, the host chip and memory) and
   the real threadgroup limit of the fused Gemma 4 head-dim-512 verify
   kernel's two pipelines, as Metal states it. That kernel serves only Gemma 4
   backbones without KV sharing (26B/31B); Harbor's own Gemma-Wisp (E4B,
   num_kv_shared_layers 18) never reaches it.
2. Runs that fused verify attention against a plain reference at this GPU's
   own limits, then as if every pipeline allowed only `--simulate-cap`
   threads (default 448, the limit an M1 Pro reported): no dispatch may
   exceed the cap, a refused size must shrink and retry, and an impossible
   geometry must take the stock attention.
3. Runs the kernels Gemma-Wisp's MTP verify does dispatch: every
   qwen35_verify_qmm route (m1, m1_mma, sg8, skinny, mma, vk) on its real
   projection shapes (K 2560 -> N 2048/2560/10240, K 10240 -> N 2560; 4, 5,
   6 and 8 bits; group 64; bf16 and fp16; 2-10 rows) against the stock
   quantized matmul; once on this GPU as it is, then with MLX's architecture
   forced to applegpu_g13s/g14s/g15s/g16s (M1, M2, M3, M4) so the chip-gated
   M1 kernels and the sdpa256 row split run, at this GPU's limits and under
   the simulated cap. A pass at a 128-thread cap proves a refused route
   falls back to stock with identical output.
4. Runs the sampler's top-k kernels on a 262144-token row (Gemma's vocabulary)
   and checks that a failing MTP step, including one during activation right
   after the first token, falls back to the standard step with every token
   sent once.
5. Measures, without judging, MLX's own scaled_dot_product_attention at
   head-dim 256 for 2-9 query rows (bf16 and fp16, masks none/causal/array)
   and records any error text, since the guard cannot see MLX's built-in
   kernels.

The JSON report holds the architecture, the route every projection took on
every forced architecture, the threadgroup sizes that reached Metal, and the
SDPA measurements.

Exit status 0 when every check passes, 1 when one fails, 3 when this process
has no Metal device (a sandbox or a headless host). `--report-only` stops
after step 1.

Without a built app, `--from-upstream <oMLX.app/Contents/Resources>` copies
that pinned oMLX's `omlx` package to a temporary directory, applies the Harbor
overlay from build-support/engine_guard, and runs the checks with that app's
Python. `--fetch` does the same with the release pinned in
build-support/engine-source.json, downloading and verifying it first.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

# Gemma-Wisp (Gemma 4 E4B): hidden 2560, intermediate 10240, 8 query heads of
# 256 over 2 KV heads, 262144-token vocabulary. Projections as (K, N).
GEMMA_WISP_PROJECTIONS = ((2560, 2048), (2560, 2560), (2560, 10240), (10240, 2560))
VERIFY_BITS = (4, 5, 6, 8)
VERIFY_ROWS = tuple(range(2, 11))
VERIFY_GROUP = 64
GEMMA_VOCAB = 262144
# M1, M2, M3, M4 as MLX names them. oMLX gates its M1 kernels on 13 and its
# sdpa256 row split on 13 and 14.
FORCED_ARCHITECTURES = ("applegpu_g13s", "applegpu_g14s", "applegpu_g15s", "applegpu_g16s")
# Low enough that verify routes are refused, to prove the stock fallback.
REFUSAL_CAP = 128


def _paths(engine_root: Path, site_packages: Path | None) -> None:
    if site_packages is None:
        site_packages = engine_root / "sp"
    for path in (site_packages, engine_root):
        sys.path.insert(0, str(path))


class Checks:
    def __init__(self):
        self.results = []

    def run(self, name, fn):
        try:
            detail = fn()
            self.results.append({"check": name, "ok": True, "detail": detail})
            print(f"PASS  {name}" + (f"  ({detail})" if detail else ""))
        except Exception as exc:  # noqa: BLE001 - every failure is reported
            import traceback

            traceback.print_exc()
            self.results.append({"check": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"})
            print(f"FAIL  {name}: {type(exc).__name__}: {exc}")

    @property
    def failed(self):
        return [r for r in self.results if not r["ok"]]


def reference(mx, q, k, v, n_keys, scale):
    """Row j attends keys [0 .. n_keys - L + j]; fp32 throughout."""
    hq, L = q.shape[1], q.shape[2]
    gqa = hq // k.shape[1]
    kk = mx.repeat(k[:, :, :n_keys].astype(mx.float32), gqa, axis=1)
    vv = mx.repeat(v[:, :, :n_keys].astype(mx.float32), gqa, axis=1)
    scores = (q.astype(mx.float32) * scale) @ kk.swapaxes(-1, -2)
    keys = mx.arange(n_keys)[None, :]
    horizon = (n_keys - L + mx.arange(L))[:, None]
    scores = mx.where(keys <= horizon, scores, -mx.inf)
    return mx.softmax(scores, axis=-1) @ vv


def inputs(mx, hq, hkv, L, n_keys, dtype, cap=None, seed=0):
    mx.random.seed(seed)
    cap = cap or n_keys + 5
    q = (mx.random.normal((1, hq, L, 512)) * 0.2).astype(dtype)
    k = (mx.random.normal((1, hkv, cap, 512)) * 0.2).astype(dtype)
    v = mx.random.normal((1, hkv, cap, 512)).astype(dtype)
    mx.eval(q, k, v)
    return q, k, v


def close(mx, got, want, tol=3e-2):
    err = float(mx.max(mx.abs(got.astype(mx.float32) - want)).item())
    if not err <= tol:
        raise AssertionError(f"max |difference| {err:.4f} exceeds {tol}")
    return err


def fresh_kernel(mx):
    """The Gemma 4 verify kernel module with every cache cleared."""
    from omlx import harbor_kernel_guard as guard
    from omlx.patches import gemma4_verify_kernel as kernel

    kernel._kernels.clear()
    kernel._tg_thread_cap.clear()
    kernel._pass2_in_ops.clear()
    kernel._availability = None
    kernel._fallback_logged = False
    if not guard.install():
        raise RuntimeError("the kernel guard did not install")
    return guard, kernel


def record(kernel_pair):
    """Count the threads of every dispatch that reaches the real kernels."""
    seen = {"p1": [], "p2": []}
    for label, guarded in zip(("p1", "p2"), kernel_pair):
        inner = guarded._kernel

        def call(*args, _inner=inner, _label=label, **kwargs):
            total = 1
            for part in kwargs["threadgroup"]:
                total *= part
            seen[_label].append(total)
            return _inner(*args, **kwargs)

        guarded._kernel = call
    return seen


def host_identity():
    """The host chip, model and memory as sysctl reports them (a CI runner's
    hardware can change under the same label)."""
    host = {}
    for key in ("machdep.cpu.brand_string", "hw.model", "hw.memsize"):
        try:
            host[key] = subprocess.run(["/usr/sbin/sysctl", "-n", key], capture_output=True, text=True,
                                       timeout=10).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            host[key] = None
    return host


def report_native(mx, out):
    """The real limits of both pipelines on this GPU."""
    guard, kernel = fresh_kernel(mx)
    info = dict(mx.device_info())
    out["gpu"] = {k: info.get(k) for k in ("device_name", "architecture")}
    out["mlx"] = mx.__version__
    out["host"] = host_identity()
    try:
        from omlx.utils.hardware import get_apple_gpu_generation

        out["gpu"]["omlx_generation"] = get_apple_gpu_generation()
    except Exception as exc:  # noqa: BLE001 - a report, not a check
        out["gpu"]["omlx_generation"] = f"{type(exc).__name__}: {exc}"
    print(f"GPU: {out['gpu']['device_name']} ({out['gpu']['architecture']}, oMLX generation "
          f"{out['gpu']['omlx_generation']}), MLX {mx.__version__}")
    print(f"Host: {out['host']}")
    limits = {}
    for dtype in (mx.float16, mx.bfloat16):
        p1, p2 = kernel._get_kernels(512)
        row = {}
        for label, call in (
            # 1024 threads: more than any pipeline is known to refuse below.
            ("pass1", lambda: kernel._dispatch(*inputs(mx, 8, 1, 8, 8, dtype, cap=8)[:3], 8)),
        ):
            try:
                mx.eval(call())
                row[label] = "1024 or more"
            except ValueError as exc:
                limit = guard.limit_of(exc)
                if limit is None:
                    raise
                row[label] = limit[1]
        row["pass2"] = p2.cap([("T", dtype)]) or ("folded in ops" if kernel._pass2_in_ops.get(dtype) else "1024 or more")
        row["pass1"] = p1.cap([("T", dtype), ("R", kernel._RPS)]) or row["pass1"]
        limits[str(dtype)] = row
        print(f"  {dtype}: pass 1 limit {row['pass1']}, pass 2 limit {row['pass2']}")
        kernel._pass2_in_ops.clear()
    out["gemma4_verify_kernel_limits"] = limits
    out["refused"] = [list(item) for item in guard.failures()]


def report_unguarded(mx, json_path):
    """GPU and Gemma 4 verify-kernel limits on an engine without the guard."""
    import re

    from omlx.patches import gemma4_verify_kernel as kernel

    info = dict(mx.device_info())
    out = {"gpu": {k: info.get(k) for k in ("device_name", "architecture")}, "mlx": mx.__version__,
           "guard": "absent", "gemma4_verify_kernel": {}}
    print(f"GPU: {out['gpu']['device_name']} ({out['gpu']['architecture']}), MLX {mx.__version__}")
    print("This engine has no Harbor kernel guard (Harbor 0.5.0 or earlier).")
    for dtype in (mx.float16, mx.bfloat16):
        row = {}
        # Pass 1 at 1024, 512 and 256 threads (gqa 8 x 4, 2, 1 row groups); pass 2 is always 1024.
        for groups in (4, 2, 1):
            q, k, v = inputs(mx, 8, 1, 2 * groups, 8, dtype, cap=8)
            try:
                mx.eval(kernel._dispatch(q, k, v, 8))
                row[str(256 * groups)] = "ran"
            except ValueError as exc:
                match = re.search(r"Thread group size \((\d+)\).*?threads per threadgroup \((\d+)\)", str(exc), re.S)
                row[str(256 * groups)] = f"refused {match.group(1)} threads, limit {match.group(2)}" if match else str(exc)
        out["gemma4_verify_kernel"][str(dtype)] = row
        print(f"  {dtype}: " + "; ".join(f"pass 1 at {size}: {result}" for size, result in row.items()))
    try:
        out["cap_probe"] = {str(d): kernel._probe_tg_cap(d) for d in (mx.float16, mx.bfloat16)}
        print(f"  the engine's own probe reports: {out['cap_probe']}")
    except Exception as exc:  # noqa: BLE001
        out["cap_probe"] = f"{type(exc).__name__}: {exc}"
    if json_path:
        json_path.write_text(json.dumps(out, indent=2, default=str) + "\n")


def check_parity(mx):
    _, kernel = fresh_kernel(mx)
    worst = 0.0
    for dtype in (mx.float16, mx.bfloat16):
        for hq, hkv in ((8, 2), (32, 4), (16, 8)):
            for L in (2, 3, 4, 7, 8, 12):
                q, k, v = inputs(mx, hq, hkv, L, 37 + L, dtype)
                got = kernel.fused_verify_sdpa(q, k, v, 37 + L, 0.5)
                worst = max(worst, close(mx, got, reference(mx, q, k, v, 37 + L, 0.5)))
    return f"worst difference {worst:.4f}"


def check_capped(mx, cap):
    """Both passes under the cap, with results unchanged."""
    _, kernel = fresh_kernel(mx)
    seen = record(kernel._get_kernels(512))
    worst = 0.0
    for dtype in (mx.float16, mx.bfloat16):
        for hq, hkv in ((8, 2), (32, 4)):
            for L in (2, 4, 8, 12):
                q, k, v = inputs(mx, hq, hkv, L, 41 + L, dtype)
                got = kernel.fused_verify_sdpa(q, k, v, 41 + L, 1.0)
                worst = max(worst, close(mx, got, reference(mx, q, k, v, 41 + L, 1.0)))
    over = [t for t in seen["p1"] + seen["p2"] if t > cap]
    if over:
        raise AssertionError(f"dispatches above the cap reached Metal: {over}")
    if not seen["p1"]:
        raise AssertionError("pass 1 never ran")
    if 32 * kernel._BLOCKS > cap and seen["p2"]:
        raise AssertionError("pass 2 ran although its threadgroup exceeds the cap")
    return f"pass 1 sizes {sorted(set(seen['p1']))}, pass 2 kernel runs {len(seen['p2'])}, worst difference {worst:.4f}"


def check_retry(mx, cap):
    """A probe that guessed too high is corrected by the real dispatch."""
    guard, kernel = fresh_kernel(mx)
    seen = record(kernel._get_kernels(512))
    dtype = mx.bfloat16
    kernel._tg_thread_cap[dtype] = 1024  # what a passing probe would have left
    q, k, v = inputs(mx, 8, 2, 8, 64, dtype)  # gqa 4: 8 rows ask for 512 threads
    got = kernel.fused_verify_sdpa(q, k, v, 64, 1.0)
    close(mx, got, reference(mx, q, k, v, 64, 1.0))
    if kernel._tg_thread_cap[dtype] != cap:
        raise AssertionError(f"budget is {kernel._tg_thread_cap[dtype]}, expected the reported cap {cap}")
    if any(t > cap for t in seen["p1"]):
        raise AssertionError(f"a refused size reached Metal: {seen['p1']}")
    if not any(name.startswith("omlx_g4_verify_sdpa_p1") and threads == 512 for name, threads, _ in guard.failures()):
        raise AssertionError("the 512-thread dispatch was not refused")
    return f"512 threads refused, retried at {sorted(set(seen['p1']))}"


def check_stock_fallback(mx, cap):
    """A geometry that cannot fit one row group takes the stock attention."""
    import mlx.nn as nn
    from mlx_lm.models.cache import KVCache
    from mlx_vlm.models.gemma4 import language as g4
    from mlx_vlm.models.gemma4.config import TextConfig

    _, kernel = fresh_kernel(mx)
    stock_call = g4.Attention.__call__
    from omlx.patches import gemma4_verify_attention as attention

    if not attention.apply():
        raise RuntimeError("the verify attention patch did not apply")
    # 32 query heads over 1 kv head: one row group needs 1024 threads. The fused
    # kernel serves only KV-unshared Gemma 4 (26B/31B), hence
    # num_kv_shared_layers=0; Gemma-Wisp shares KV and never takes this path.
    config = TextConfig(
        hidden_size=64, num_hidden_layers=1, num_attention_heads=32, num_key_value_heads=1,
        head_dim=256, global_head_dim=512, num_kv_shared_layers=0, layer_types=["full_attention"],
    )
    layer = g4.Attention(config, 0)
    layer.set_dtype(mx.bfloat16)
    mx.eval(layer.parameters())
    if 32 * 32 <= cap:
        raise AssertionError("the simulated cap is too high for this check")
    if not kernel.is_available():
        raise AssertionError("the kernel is not available under the cap")
    # What a probe that passed at another geometry would have left behind.
    kernel._tg_thread_cap[mx.bfloat16] = 1024
    mx.random.seed(3)
    prompt = mx.random.normal((1, 9, 64)).astype(mx.bfloat16)
    block = mx.random.normal((1, 4, 64)).astype(mx.bfloat16)

    def run(call):
        cache = KVCache()
        call(layer, prompt[:, :1], None, cache)
        for i in range(1, 9):
            call(layer, prompt[:, i:i + 1], None, cache)
        mask = nn.MultiHeadAttention.create_additive_causal_mask(4 + 9).astype(mx.bfloat16)[-4:]
        out, _, _ = call(layer, block, mask, cache)
        mx.eval(out)
        return out, cache.offset

    want, want_offset = run(stock_call)
    got, got_offset = run(g4.Attention.__call__)
    if got_offset != want_offset:
        raise AssertionError(f"cache offset {got_offset} differs from stock {want_offset}")
    err = close(mx, got, want.astype(mx.float32), tol=1e-3)
    if not kernel._fallback_logged:
        raise AssertionError("the fused route did not fall back")
    return f"stock attention used, difference from stock {err:.5f}"


def check_mtp_fallback(mx):
    """A verify-path error must not fail the request."""
    from collections import deque
    from types import SimpleNamespace

    import contextlib
    import importlib

    from omlx import harbor_kernel_guard as guard

    lm_generate = importlib.import_module("mlx_lm.generate")

    calls = []
    lm_generate.GenerationBatch.next = lambda self, *a, **k: calls.append("standard") or "standard-step"
    from omlx.patches.mlx_lm_mtp import batch_generator as bg

    if not bg.apply():
        raise RuntimeError("the MTP patch did not apply")
    patched_next = lm_generate.GenerationBatch.next
    state = SimpleNamespace(queue=deque(), uid=7, reentry_probe=False, stats=None)
    originals = {name: getattr(bg, name) for name in (
        "_is_mtp_batch_eligible", "_mtp_common_eligible", "_allows_new_mtp_activation",
        "_singleton_mtp_handoff_ready", "_prepare_mtp_state_for_next", "_mtp_next",
        "_reconcile_mtp_to_standard", "_mtp_park_state_for_batch")}
    # Helpers only some oMLX releases have: 0.8.3 wrapped the verify step in
    # _spec_command_buffers (gone in 0.8.4); 0.8.4 emits the first token itself before
    # MTP starts, which needs a real batch. Stub whichever this release has.
    optional = {
        "_spec_command_buffers": lambda model=None: contextlib.nullcontext(),
        "_emit_first_token": lambda b: None,
    }
    optional = {name: stub for name, stub in optional.items() if hasattr(bg, name)}
    originals.update({name: getattr(bg, name) for name in optional})
    common = originals["_mtp_common_eligible"]

    def scenario(error, *, activated, first_sent=False, activate_then_fail=None):
        batch = lm_generate.GenerationBatch.__new__(lm_generate.GenerationBatch)
        batch.model = SimpleNamespace()
        batch.uids = [7]
        steps = []
        if first_sent:
            # The first token (41) already went out: it is in tokens but not
            # yet in the cache.
            batch.tokens = [[1, 2, 3, 41]]
            batch._omlx_first_token_sent = 7
            batch._step = lambda: steps.append("step") or batch.tokens[0].append(99)
        if activated:
            batch._omlx_mtp_state = state
        rebuilt = []
        bg._is_mtp_batch_eligible = lambda b: False
        # The real check, minus the parts that need a loaded model.
        bg._mtp_common_eligible = lambda b: not guard.mtp_blocked(b)
        bg._allows_new_mtp_activation = lambda b, attr: True
        bg._singleton_mtp_handoff_ready = lambda b: False
        bg._mtp_park_state_for_batch = lambda b: None
        for name, stub in optional.items():
            setattr(bg, name, stub)
        if activated:
            bg._prepare_mtp_state_for_next = lambda b: state
            bg._mtp_next = lambda b, s: (_ for _ in ()).throw(error)
        elif activate_then_fail is not None:
            # MTP finished activating (its queue holds the sent first token
            # and the next one), then failed in the same call.
            def activate(b):
                b._omlx_mtp_state = activate_then_fail
                raise error

            bg._prepare_mtp_state_for_next = activate
        else:
            bg._prepare_mtp_state_for_next = lambda b: (_ for _ in ()).throw(error)

        def reconcile(b, s):
            rebuilt.append((s, [item[0] for item in s.queue]))
            return True

        bg._reconcile_mtp_to_standard = reconcile
        return batch, rebuilt, steps

    try:
        limit = ValueError("Thread group size (512) is greater than  the maximum allowed threads per threadgroup (448)")
        batch, rebuilt, _ = scenario(limit, activated=True)
        calls.clear()
        if patched_next(batch) != "standard-step" or calls != ["standard"]:
            raise AssertionError("a threadgroup error in the verify cycle did not fall back to the standard step")
        if [s for s, _ in rebuilt] != [state] or hasattr(batch, "_omlx_mtp_state"):
            raise AssertionError("the committed cache was not rebuilt, or MTP state was kept")
        if not guard.mtp_blocked(batch) or not guard.model_mtp_off(batch.model):
            raise AssertionError("MTP was not turned off for the model after a threadgroup error")
        again = lm_generate.GenerationBatch.__new__(lm_generate.GenerationBatch)
        again.model, again.uids = batch.model, [8]
        bg._prepare_mtp_state_for_next = lambda b: (_ for _ in ()).throw(AssertionError("MTP re-entered"))
        if patched_next(again) != "standard-step":
            raise AssertionError("the next request of the same model did not decode normally")

        batch, rebuilt, _ = scenario(RuntimeError("anything else"), activated=False)
        if patched_next(batch) != "standard-step" or len(rebuilt) != 1 or rebuilt[0][1]:
            raise AssertionError("a failure during MTP activation did not rebuild and fall back")
        if not guard.mtp_blocked(batch) or guard.model_mtp_off(batch.model):
            raise AssertionError("one unrelated failure should stop MTP for the reply only")

        # Activation right after the first token went out, failing before MTP
        # state exists: the rebuild already feeds that token, so the step that
        # would feed it must not run (it would drop the next token).
        batch, rebuilt, steps = scenario(RuntimeError("activation"), activated=False, first_sent=True)
        calls.clear()
        if patched_next(batch) != "standard-step" or calls != ["standard"] or len(rebuilt) != 1:
            raise AssertionError("a failure during activation after the first token did not fall back")
        if steps or batch.tokens[0] != [1, 2, 3, 41]:
            raise AssertionError(f"an extra step ran after the rebuild ({steps}, tokens {batch.tokens[0]})")

        # The same with MTP state set before the failure: its queue starts with
        # the sent first token, which the rebuild must not send again.
        activated = SimpleNamespace(queue=deque([(41, None, "init"), (42, None, "init")]), uid=7,
                                    reentry_probe=False, stats=None)
        batch, rebuilt, steps = scenario(RuntimeError("activation"), activated=False, first_sent=True,
                                         activate_then_fail=activated)
        calls.clear()
        if patched_next(batch) != "standard-step" or calls != ["standard"]:
            raise AssertionError("a failure right after activation did not fall back")
        if [queue for _, queue in rebuilt] != [[42]] or steps:
            raise AssertionError(f"the sent first token was queued again or an extra step ran "
                                 f"(queue {rebuilt}, steps {steps})")

        fatal = RuntimeError("[METAL] Command buffer execution failed: Insufficient Memory")
        batch, rebuilt, _ = scenario(fatal, activated=True)
        try:
            patched_next(batch)
        except RuntimeError as exc:
            if exc is not fatal:
                raise
        else:
            raise AssertionError("a failed command buffer was swallowed")
        if rebuilt:
            raise AssertionError("a failed command buffer must not be reconciled")
    finally:
        for name, value in originals.items():
            setattr(bg, name, value)
    del common
    return ("threadgroup error, activation errors (also right after the first token) and "
            "command-buffer error handled")


# --- Gemma-Wisp's own verify path --------------------------------------------


def _threads(threadgroup) -> int:
    total = 1
    for part in threadgroup or ():
        total *= int(part)
    return total


@contextlib.contextmanager
def recorded_kernels(mx, guard):
    """Every custom kernel built inside stays guarded and records each
    dispatch that reaches Metal as ``(kernel name, threads)``."""
    current = mx.fast.metal_kernel
    original = getattr(current, "_harbor_original", None)
    if original is None:
        raise RuntimeError("the kernel guard is not installed")
    seen = []

    def metal_kernel(*args, **kwargs):
        inner = original(*args, **kwargs)
        name = str(kwargs["name"] if kwargs.get("name") is not None else args[0])

        def call(*a, **k):
            threadgroup = k.get("threadgroup")
            if threadgroup is None and len(a) > 3:
                threadgroup = a[3]
            seen.append((name, _threads(threadgroup)))
            return inner(*a, **k)

        return guard.GuardedKernel(call, name)

    metal_kernel._harbor_guarded = True
    metal_kernel._harbor_original = original
    mx.fast.metal_kernel = metal_kernel
    try:
        yield seen
    finally:
        mx.fast.metal_kernel = current


@contextlib.contextmanager
def simulated_cap(guard, cap):
    previous = os.environ.get(guard.SIMULATED_CAP_ENV)
    if cap is None:
        os.environ.pop(guard.SIMULATED_CAP_ENV, None)
    else:
        os.environ[guard.SIMULATED_CAP_ENV] = str(cap)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(guard.SIMULATED_CAP_ENV, None)
        else:
            os.environ[guard.SIMULATED_CAP_ENV] = previous


_FORCED_NAX = None  # False while an M1-M4 architecture is forced
_LAYERS = None


def reset_chip_gates():
    """Forget every cached kernel and chip decision on the verify path, so the
    next call rebuilds kernels (under the current guard) and re-reads the
    architecture."""
    from omlx.custom_kernels import nax_skinny_qmm
    from omlx.custom_kernels.quant_matmul import fast as quant_fast
    from omlx.patches import m1_verify_mma, m1_verify_qmv, sdpa256_attention
    from omlx.patches import qwen35_verify_qmm as verify_qmm
    from omlx.utils import hardware, sampling

    hardware._GPU_GENERATION = None
    # nax_skinny_qmm._kernel is cached too; qwen35_verify_qmm uses it for
    # 9..48-row projections on NAX chips, so a stale one would skip the
    # current pass's guard, simulated cap and recorder.
    for module in (verify_qmm, nax_skinny_qmm, m1_verify_mma, m1_verify_qmv,
                   sdpa256_attention):
        for value in list(vars(module).values()):
            clear = getattr(value, "cache_clear", None)
            if callable(clear) and getattr(value, "__module__", None) == module.__name__:
                clear()
    verify_qmm._KERNEL_CACHE.clear()
    sampling._TOPK_STAGE1_KERNEL = sampling._TOPK_STAGE2_KERNEL = None
    sampling._FUSED_TOPK_KERNEL = None
    quant_fast._nax_available_cache = _FORCED_NAX


@contextlib.contextmanager
def forced_architecture(mx, architecture):
    """MLX reports ``architecture``; everything else is this GPU. M1-M4 have
    no tensor unit (NAX), so its kernels stay off too."""
    global _FORCED_NAX
    real = mx.device_info

    def device_info():
        info = dict(real())
        info["architecture"] = architecture
        return info

    mx.device_info = device_info
    _FORCED_NAX = False
    reset_chip_gates()
    try:
        yield
    finally:
        mx.device_info = real
        _FORCED_NAX = None
        reset_chip_gates()


def gemma_wisp_layers(mx):
    """Random quantized projections at Gemma-Wisp's shapes, keyed
    ``(K, N, bits, dtype)``; built once per run."""
    global _LAYERS
    if _LAYERS is not None:
        return _LAYERS
    import mlx.nn as nn

    layers = {}
    for K, N in GEMMA_WISP_PROJECTIONS:
        mx.random.seed(K + N)
        weight = mx.random.uniform(-1.0, 1.0, (N, K)) * (K ** -0.5)
        for dtype in (mx.bfloat16, mx.float16):
            linear = nn.Linear(K, N, bias=False)
            linear.weight = weight.astype(dtype)
            for bits in VERIFY_BITS:
                layer = nn.QuantizedLinear.from_linear(linear, group_size=VERIFY_GROUP, bits=bits)
                mx.eval(layer.parameters())
                layers[(K, N, bits, dtype)] = layer
    _LAYERS = layers
    return layers


def _relative(mx, got, want):
    want32 = want.astype(mx.float32)
    scale = max(float(mx.max(mx.abs(want32)).item()), 1e-3)
    return float(mx.max(mx.abs(got.astype(mx.float32) - want32)).item()) / scale


def run_verify_routes(mx, guard, layers, *, cap=None, tol=2e-2):
    """Every verify route on every Gemma-Wisp projection against stock.

    Returns ``(table, summary)``. Raises AssertionError on a wrong result, an
    unexpected error, or (under ``cap``) a dispatch above the cap reaching
    Metal or an armed call whose fallback differs from stock.
    """
    from omlx.patches import qwen35_verify_qmm as verify_qmm

    if not verify_qmm.apply_verify_qmm_patch():
        raise RuntimeError("the verify qmm patch did not apply")
    reset_chip_gates()
    table = {}
    problems = []
    counts = {"routed": 0, "stock": 0, "refused": 0}
    worst = 0.0
    with simulated_cap(guard, cap), recorded_kernels(mx, guard) as seen:
        for (K, N, bits, dtype), layer in layers.items():
            row = table.setdefault(f"{K}->{N} q{bits} {str(dtype).split('.')[-1]}", {})
            for rows in VERIFY_ROWS:
                route = verify_qmm._verify_route(rows, K, N, bits, VERIFY_GROUP, dtype)
                if route is None:
                    row[rows] = "stock"
                    counts["stock"] += 1
                    continue
                mx.random.seed(rows * 7 + bits)
                x = (mx.random.normal((1, rows, K)) * 0.5).astype(dtype)
                want = layer(x)  # unarmed: the stock quantized matmul
                mx.eval(want)
                before = len(seen)
                refused = None
                try:
                    got = verify_qmm.run_route(layer, x.reshape(rows, K), route)
                    if got is None:
                        raise AssertionError("the route could not read the layer's scales")
                    mx.eval(got)
                except Exception as exc:  # noqa: BLE001 - classified below
                    limit = guard.limit_of(exc)
                    if cap is None or limit is None:
                        problems.append(f"{K}->{N} q{bits} {dtype} rows {rows} {route}: "
                                        f"{type(exc).__name__}: {exc}")
                        row[rows] = f"{route} ERROR"
                        continue
                    refused = limit
                threads = sorted({t for _, t in seen[before:]})
                verify_qmm.set_verify_qmm_armed(True)
                try:
                    armed = layer(x)
                    mx.eval(armed)
                finally:
                    verify_qmm.set_verify_qmm_armed(False)
                if refused is not None:
                    counts["refused"] += 1
                    row[rows] = f"{route} refused {refused[0]}>{refused[1]}"
                    if not mx.array_equal(armed, want).item():
                        problems.append(f"{K}->{N} q{bits} {dtype} rows {rows}: the refused {route} "
                                        "route did not fall back to stock output")
                    continue
                counts["routed"] += 1
                err = _relative(mx, got, want)
                armed_err = _relative(mx, armed, want)
                worst = max(worst, err, armed_err)
                row[rows] = f"{route} {'/'.join(map(str, threads)) or '-'}"
                if not (err <= tol and armed_err <= tol):
                    problems.append(f"{K}->{N} q{bits} {dtype} rows {rows} {route}: relative difference "
                                    f"{max(err, armed_err):.4f} exceeds {tol}")
        over = sorted({(name, t) for name, t in seen if cap is not None and t > cap})
    if over:
        problems.append(f"dispatches above the {cap}-thread cap reached Metal: {over}")
    if problems:
        raise AssertionError("; ".join(problems[:12]) + (f" (+{len(problems) - 12} more)" if len(problems) > 12 else ""))
    kernels = sorted({name for name, _ in seen})
    summary = {"counts": counts, "worst_relative_difference": round(worst, 5), "kernels": kernels,
               "max_threads": max((t for _, t in seen), default=0)}
    return table, summary


def check_verify_routes(mx, report, *, cap=None):
    """Gemma-Wisp's verify projections on this GPU as it is."""
    from omlx import harbor_kernel_guard as guard

    layers = gemma_wisp_layers(mx)
    label = "native" if cap is None else f"cap {cap}"
    table, summary = run_verify_routes(mx, guard, layers, cap=cap)
    arch = str(mx.device_info().get("architecture", ""))
    report.setdefault("verify_routes", {})[f"{arch} ({label})"] = {"summary": summary, "routes": table}
    if not summary["counts"]["routed"] and not summary["counts"]["refused"]:
        raise AssertionError("no projection took a verify route")
    return (f"{summary['counts']}, kernels {', '.join(summary['kernels'])}, worst relative difference "
            f"{summary['worst_relative_difference']}")


def run_sdpa_split(mx, architecture):
    """oMLX's sdpa256 row split for M1/M2 against an fp32 reference: where the
    split engages and that its rows equal the unsplit attention."""
    from mlx_lm.models.base import scaled_dot_product_attention as stock
    from omlx.patches import sdpa256_attention as s256

    engaged = []
    worst = 0.0
    for dtype in (mx.float16, mx.bfloat16):
        for hq, hkv in ((8, 2), (16, 2)):
            for L in range(2, 9):
                for masked in (False, True):
                    mx.random.seed(L * 31 + hq)
                    n_keys = 300 + L
                    q = (mx.random.normal((1, hq, L, 256)) * 0.2).astype(dtype)
                    k = (mx.random.normal((1, hkv, n_keys, 256)) * 0.2).astype(dtype)
                    v = mx.random.normal((1, hkv, n_keys, 256)).astype(dtype)
                    keys = mx.arange(n_keys)[None, :]
                    horizon = (n_keys - L + mx.arange(L))[:, None]
                    mask = (keys <= horizon) if masked else None
                    if not s256._over_vector_thread_limit(q, k, mask):
                        continue
                    engaged.append(f"{str(dtype).split('.')[-1]} gqa{hq // hkv} L{L}{' mask' if masked else ''}")
                    got = s256._split_query_rows(stock, q, k, v, None, 256 ** -0.5, mask, None)
                    want = sdpa_reference(mx, q, k, v, 256 ** -0.5, mask)
                    worst = max(worst, close(mx, got, want))
    expected = architecture.startswith(("applegpu_g13", "applegpu_g14"))
    if expected and not engaged:
        raise AssertionError(f"the sdpa256 row split never engaged on {architecture}")
    if not expected and engaged:
        raise AssertionError(f"the sdpa256 row split engaged on {architecture}: {engaged}")
    return {"engaged": engaged, "worst_difference": round(worst, 5)}


def check_forced_architectures(mx, report, cap=None):
    """The chip-gated kernels of M1, M2, M3 and M4 on this GPU."""
    from omlx import harbor_kernel_guard as guard
    from omlx.utils.hardware import get_apple_gpu_generation

    layers = gemma_wisp_layers(mx)
    label = "native" if cap is None else f"cap {cap}"
    lines = []
    for architecture in FORCED_ARCHITECTURES:
        with forced_architecture(mx, architecture):
            generation = get_apple_gpu_generation()
            if f"applegpu_g{generation}" not in architecture:
                raise AssertionError(f"oMLX read generation {generation} for {architecture}")
            table, summary = run_verify_routes(mx, guard, layers, cap=cap)
            entry = {"generation": generation, "summary": summary, "routes": table}
            if cap is None:
                entry["sdpa256_split"] = run_sdpa_split(mx, architecture)
            report.setdefault("verify_routes", {})[f"{architecture} ({label})"] = entry
        m1_kernels = [k for k in summary["kernels"] if k.startswith("omlx_m1_verify")]
        if (generation == 13) != bool(m1_kernels) and summary["counts"]["routed"]:
            raise AssertionError(f"{architecture}: M1 kernels {m1_kernels or 'none'} on generation {generation}")
        lines.append(f"{architecture}: {summary['counts']['routed']} routed, {summary['counts']['refused']} refused, "
                     f"max {summary['max_threads']} threads")
    return "; ".join(lines)


def check_refused_routes_fall_back(mx, report):
    """Under a cap no verify kernel fits, every armed projection still returns
    exactly the stock result (M1 kernels included)."""
    from omlx import harbor_kernel_guard as guard

    layers = gemma_wisp_layers(mx)
    refused = 0
    for architecture in ("applegpu_g13s", None):
        with (forced_architecture(mx, architecture) if architecture else contextlib.nullcontext()):
            _, summary = run_verify_routes(mx, guard, layers, cap=REFUSAL_CAP)
            refused += summary["counts"]["refused"]
    if not refused:
        raise AssertionError(f"no verify route was refused at a {REFUSAL_CAP}-thread cap")
    return f"{refused} refused routes fell back to identical stock output"


def check_sampler(mx, report):
    """The sampler's top-k kernels on one Gemma-sized row."""
    from omlx import harbor_kernel_guard as guard
    from omlx.utils import sampling

    reset_chip_gates()
    with simulated_cap(guard, None), recorded_kernels(mx, guard) as seen:
        mx.random.seed(11)
        logits = mx.random.normal((1, GEMMA_VOCAB)) * 4.0
        logprobs = (logits - mx.logsumexp(logits, axis=-1, keepdims=True)).astype(mx.bfloat16)
        mx.eval(logprobs)
        ids, vals = sampling.fused_topk_logprobs(logprobs, 64, normalize=False)
        mx.eval(ids, vals)
        want = mx.argsort(-logprobs.astype(mx.float32), axis=-1)[:, :64]
        got_set = set(ids.reshape(-1).tolist())
        want_vals = mx.take_along_axis(logprobs.astype(mx.float32), want, axis=-1)
        # Ties at the 64th value may swap equal tokens: compare the values.
        if not mx.allclose(mx.sort(vals.astype(mx.float32), axis=-1), mx.sort(want_vals, axis=-1),
                           atol=1e-3).item():
            raise AssertionError("the top-k kernel returned different values from a full sort")
        sampler = sampling.make_sampler(temp=0.8, top_p=0.95, top_k=64)
        tokens = [int(sampler(logprobs).item()) for _ in range(8)]
        token, density = sampler.sample_with_logprobs(logprobs)
        mx.eval(token, density)
    allowed = set(want.reshape(-1).tolist()) | got_set
    if any(t not in allowed for t in tokens + [int(token.item())]):
        raise AssertionError(f"the sampler picked a token outside the top 64: {tokens}")
    names = sorted({name for name, _ in seen})
    for needed in ("omlx_topk_block_max_lse", "omlx_topk_merge_sorted", "omlx_fused_topk_sample"):
        if needed not in names:
            raise AssertionError(f"{needed} never ran (ran: {names})")
    report["sampler"] = {"kernels": {name: sorted({t for n, t in seen if n == name}) for name in names}}
    return f"kernels {report['sampler']['kernels']}"


def sdpa_reference(mx, q, k, v, scale, mask):
    """fp32 attention; ``mask`` None, 'causal' (aligned to the last key) or a
    boolean (L, keys) array."""
    hq, L, n_keys = q.shape[1], q.shape[2], k.shape[2]
    gqa = hq // k.shape[1]
    kk = mx.repeat(k.astype(mx.float32), gqa, axis=1)
    vv = mx.repeat(v.astype(mx.float32), gqa, axis=1)
    scores = (q.astype(mx.float32) * scale) @ kk.swapaxes(-1, -2)
    if isinstance(mask, str):
        keys = mx.arange(n_keys)[None, :]
        mask = keys <= (n_keys - L + mx.arange(L))[:, None]
    if mask is not None:
        scores = mx.where(mask, scores, -mx.inf)
    return mx.softmax(scores, axis=-1) @ vv


def measure_stock_sdpa(mx, guard):
    """MLX's own attention at Gemma-Wisp's sliding-layer shape (8 query heads
    over 2 KV heads, head dim 256) for 2-9 query rows. Measurement only: it
    records what this GPU does, including any error text and the cap MLX
    names in it; nothing here fails the run."""
    cases = []
    for dtype in (mx.bfloat16, mx.float16):
        for L in range(2, 10):
            for n_keys in (64, 1100, 4096):
                for mask_kind in ("none", "causal", "array"):
                    mx.random.seed(L + n_keys)
                    q = (mx.random.normal((1, 8, L, 256)) * 0.2).astype(dtype)
                    k = (mx.random.normal((1, 2, n_keys, 256)) * 0.2).astype(dtype)
                    v = mx.random.normal((1, 2, n_keys, 256)).astype(dtype)
                    if mask_kind == "none":
                        mask = None
                    elif mask_kind == "causal":
                        mask = "causal"
                    else:
                        keys = mx.arange(n_keys)[None, :]
                        mask = keys <= (n_keys - L + mx.arange(L))[:, None]
                    case = {"dtype": str(dtype).split(".")[-1], "q_len": L, "k_len": n_keys, "mask": mask_kind,
                            "simdgroups": 4 * L}
                    try:
                        out = mx.fast.scaled_dot_product_attention(q, k, v, scale=256 ** -0.5, mask=mask)
                        mx.eval(out)
                        want = sdpa_reference(mx, q, k, v, 256 ** -0.5, mask)
                        case["max_difference"] = round(
                            float(mx.max(mx.abs(out.astype(mx.float32) - want)).item()), 5)
                    except Exception as exc:  # noqa: BLE001 - recorded, never raised
                        case["error"] = f"{type(exc).__name__}: {exc}"[:400]
                        limit = guard.limit_of(exc)
                        if limit is not None:
                            case["threads"], case["cap"] = limit
                    cases.append(case)
    errors = [c for c in cases if "error" in c]
    worst = max((c.get("max_difference", 0.0) for c in cases), default=0.0)
    print(f"MEASURE  stock SDPA head-dim 256, 2-9 rows: {len(cases)} cases, {len(errors)} errors, "
          f"worst difference {worst}")
    for case in errors[:8]:
        print(f"         {case['dtype']} L{case['q_len']} keys {case['k_len']} {case['mask']}: {case['error']}")
    return {"cases": cases, "errors": len(errors), "worst_difference": worst}


NO_METAL = 3
BUILD_SUPPORT = Path(__file__).resolve().parents[1] / "build-support"


def run_from_upstream(resources: Path, passthrough: list[str]) -> int:
    """Overlay a copy of a pinned oMLX's `omlx` package and check it with its Python."""
    import shutil
    import subprocess
    import tempfile

    sys.path.insert(0, str(BUILD_SUPPORT))
    import engine_guard_overlay as overlay

    python = resources / "Python" / "cpython-3.11" / "bin" / "python3.11"
    site = resources / "Python" / "framework-mlx-base" / "lib" / "python3.11" / "site-packages"
    if not (python.is_file() and site.is_dir() and (resources / "omlx").is_dir()):
        print(f"{resources} is not an oMLX.app Resources directory", file=sys.stderr)
        return 2
    manifest = json.loads((BUILD_SUPPORT / "engine_guard" / "manifest.json").read_text())
    with tempfile.TemporaryDirectory(prefix="harbor-engine-check-") as temp:
        engine = Path(temp) / "engine"
        shutil.copytree(resources / "omlx", engine / "omlx", symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        # Each patched file's input hash is checked; a different oMLX is refused.
        overlay.apply(engine, manifest["upstream_tree_sha256"])
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        command = [str(python), "-B", str(Path(__file__).resolve()), "--engine-root", str(engine),
                   "--site-packages", str(site), *passthrough]
        try:
            return subprocess.run(command, env=env).returncode
        except OSError as exc:
            print(f"SKIP  this process may not run the engine's Python: {exc}")
            return NO_METAL


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--engine-root", type=Path, help="directory holding the overlaid omlx package")
    where.add_argument("--from-upstream", type=Path, metavar="RESOURCES",
                       help="a pinned oMLX.app/Contents/Resources to overlay and check")
    where.add_argument("--fetch", action="store_true", help="download the pinned oMLX release and check it")
    parser.add_argument("--cache", type=Path, default=Path(".harbor-build/engine-cache"),
                        help="where --fetch keeps the verified download")
    parser.add_argument("--site-packages", type=Path, help="MLX site-packages (default: <engine-root>/sp)")
    parser.add_argument("--simulate-cap", type=int, default=448)
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--json", type=Path, help="write the report here")
    args = parser.parse_args()
    if args.engine_root is None:
        passthrough = ["--simulate-cap", str(args.simulate_cap)]
        if args.report_only:
            passthrough.append("--report-only")
        if args.json:
            passthrough += ["--json", str(args.json.resolve())]
        if args.from_upstream is not None:
            return run_from_upstream(args.from_upstream.resolve(), passthrough)
        sys.path.insert(0, str(BUILD_SUPPORT))
        import engine as engine_build

        with engine_build.fetched_app(args.cache.resolve()) as app:
            engine_build.verify_source_identity(app)
            return run_from_upstream(app / "Contents" / "Resources", passthrough)
    _paths(args.engine_root.resolve(), args.site_packages.resolve() if args.site_packages else None)
    os.environ.pop("HARBOR_ENGINE_SIMULATED_THREAD_CAP", None)

    import omlx  # noqa: F401 - installs the guard hook before MLX loads
    try:
        import mlx.core as mx
    except ImportError as exc:
        if "No Metal device" in str(exc):
            print(f"SKIP  no Metal device in this process: {exc}")
            if args.json:
                args.json.write_text(json.dumps({"skipped": "no Metal device"}) + "\n")
            return NO_METAL
        raise
    try:
        from omlx import harbor_kernel_guard as guard
    except ImportError:
        # An engine without the Harbor guard (0.5.0 and earlier): the real limits
        # can still be read from MLX's own error, which is all a report needs.
        report_unguarded(mx, args.json)
        if args.report_only:
            return 0
        print("FAIL  this engine has no Harbor kernel guard; only --report-only works on it")
        return 1

    report: dict = {}
    checks = Checks()
    if not getattr(mx.fast.metal_kernel, "_harbor_guarded", False):
        print("FAIL  importing omlx did not guard mx.fast.metal_kernel")
        return 1
    report_native(mx, report)
    if not args.report_only:
        cap = args.simulate_cap
        # The fused head-dim-512 Gemma 4 kernel (KV-unshared 26B/31B only).
        checks.run("fused verify attention matches the reference at this GPU's limits", lambda: check_parity(mx))
        os.environ[guard.SIMULATED_CAP_ENV] = str(cap)
        checks.run(f"both passes stay within a {cap}-thread cap", lambda: check_capped(mx, cap))
        checks.run("a refused dispatch shrinks its row groups and retries", lambda: check_retry(mx, cap))
        checks.run("an impossible geometry takes the stock attention", lambda: check_stock_fallback(mx, cap))
        os.environ.pop(guard.SIMULATED_CAP_ENV, None)
        checks.run("an MTP verify failure falls back to the standard step", lambda: check_mtp_fallback(mx))
        # Gemma-Wisp's own verify path and sampler.
        checks.run("Gemma-Wisp's verify projections match stock at this GPU's limits",
                   lambda: check_verify_routes(mx, report))
        checks.run("forced M1-M4 architectures: chip-gated verify kernels and the sdpa256 split match stock",
                   lambda: check_forced_architectures(mx, report))
        checks.run(f"forced M1-M4 architectures: nothing above a {cap}-thread cap reaches Metal",
                   lambda: check_forced_architectures(mx, report, cap=cap))
        checks.run(f"a verify route refused at a {REFUSAL_CAP}-thread cap falls back to identical stock output",
                   lambda: check_refused_routes_fall_back(mx, report))
        checks.run("the sampler's top-k kernels run on a 262144-token row", lambda: check_sampler(mx, report))
        try:
            report["stock_sdpa"] = measure_stock_sdpa(mx, guard)
        except Exception as exc:  # noqa: BLE001 - a measurement never fails the run
            report["stock_sdpa"] = {"failed": f"{type(exc).__name__}: {exc}"}
    report["refused"] = [list(item) for item in guard.failures()]
    report["unavailable"] = [list(item) for item in getattr(guard, "unavailable", list)()]
    report["checks"] = checks.results
    if args.json:
        args.json.write_text(json.dumps(report, indent=2, default=str) + "\n")
    return 1 if checks.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
