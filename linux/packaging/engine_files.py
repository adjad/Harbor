"""Which files of llama.cpp's release archive Harbor ships: its server and what that loads.

The archive also holds some twenty other programs. Two of them open this computer to others:
llama-connect (a llama-server reached from outside, over WebRTC) and ggml-rpc-server; libggml-rpc.so
lets an engine use such a server. Harbor starts none of them, so none is in a package.

Every name in the archive is on one of the two lists. A name that is on neither, or a needed one that
is absent, stops the build, so a new engine tag is looked at before it ships. What llama-server loads
is in each file's NEEDED entries (`readelf -d`); it picks one libggml-cpu-*.so for the processor, and
the graphics library, from its own folder as it starts.

The server's own files and the x86_64 processor libraries are the ones the NVIDIA engine keeps, so
they are read from that one list, `_NEEDED` in service/engine/linux/cuda.py, less libggml-cuda.so.
It is read, not imported: importing it brings in the service's packages, which the build host lacks.
cuda.py has no list for aarch64 (there is no NVIDIA engine for it), so that one is here."""
from __future__ import annotations

import ast
import os
from pathlib import Path

CUDA = Path(__file__).resolve().parents[2] / "service" / "engine" / "linux" / "cuda.py"
CUDA_ONLY = {"libggml-cuda.so"}


def _cuda_needed(path: Path = CUDA) -> set[str]:
    """The value of `_NEEDED` in cuda.py: string literals, an f-string and a loop over names, no calls."""
    for node in ast.parse(path.read_text(encoding="utf-8"), str(path)).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["_NEEDED"]:
            if any(isinstance(part, (ast.Call, ast.Attribute, ast.Subscript, ast.Lambda)) for part in ast.walk(node.value)):
                raise ValueError(f"{path}: _NEEDED is no longer a plain set of names")
            names = eval(compile(ast.Expression(node.value), str(path), "eval"), {"__builtins__": {}})  # noqa: S307
            if not (isinstance(names, set) and all(isinstance(name, str) for name in names)):
                raise ValueError(f"{path}: _NEEDED is not a set of names")
            return names
    raise ValueError(f"{path} has no _NEEDED")


_FROM_CUDA = _cuda_needed() - CUDA_ONLY
NEEDED = {name for name in _FROM_CUDA if not name.startswith("libggml-cpu-")}
PROCESSORS = {
    "x86_64": _FROM_CUDA - NEEDED,
    "aarch64": {f"libggml-cpu-{name}.so" for name in (
        "armv8.0_1", "armv8.2_1", "armv8.2_2", "armv8.2_3", "armv8.6_1", "armv8.6_2", "armv9.2_1", "armv9.2_2")},
}
# What each x86-64 variant needs of the processor, as the pinned build declares it
# (ggml/src/CMakeLists.txt, ggml_add_cpu_backend_variant). As it starts, the engine loads the one
# with the most of these that this processor has, so every processor from plain x86-64 up has one,
# and none is ever given code with an instruction it lacks (it would stop with SIGILL).
X86_NEEDS = {
    "x64": set(), "sse42": {"SSE42"}, "sandybridge": {"SSE42", "AVX"},
    "ivybridge": {"SSE42", "AVX", "F16C"}, "piledriver": {"SSE42", "AVX", "F16C", "FMA"},
    "haswell": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2"},
    "alderlake": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX_VNNI"},
    "skylakex": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512"},
    "cannonlake": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VBMI"},
    "cascadelake": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VNNI"},
    "icelake": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VBMI", "AVX512_VNNI"},
    "cooperlake": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VNNI", "AVX512_BF16"},
    "zen4": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VBMI", "AVX512_VNNI", "AVX512_BF16"},
    "sapphirerapids": {"SSE42", "AVX", "F16C", "FMA", "AVX2", "BMI2", "AVX512", "AVX512_VBMI", "AVX512_VNNI",
                       "AVX512_BF16", "AMX_TILE", "AMX_INT8"},
}


def x86_variant(features: set[str]) -> str:
    """The variant the engine loads on a processor with `features`: of those it can run, the one
    that uses the most."""
    return max((name for name, needs in X86_NEEDS.items() if needs <= features), key=lambda name: len(X86_NEEDS[name]))


GRAPHICS = {"libggml-vulkan.so"}        # in the archives built for Vulkan
LEFT_OUT = {"llama-connect", "ggml-rpc-server", "libggml-rpc.so", "llama",
            *(f"llama-{name}" for name in (
                "batched-bench", "bench", "cli", "completion", "fit-params", "gemma3-cli", "gguf-split", "imatrix",
                "llava-cli", "minicpmv-cli", "mtmd-cli", "mtmd-debug", "perplexity", "quantize", "qwen2vl-cli",
                "results", "tokenize", "tts")),
            *(f"libllama-{name}-impl.so" for name in (
                "batched-bench", "bench", "cli", "completion", "fit-params", "perplexity", "quantize")),
            # links for compiling against the libraries
            "libggml.so", "libggml-base.so", "libllama.so", "libllama-common.so", "libmtmd.so"}


def problems(names: set[str], arch: str) -> list[str]:
    needed = NEEDED | PROCESSORS[arch]
    return ([f"lacks {name}" for name in sorted(needed - names)]
            + [f"has {name}, which engine_files.py does not know" for name in sorted(names - needed - GRAPHICS - LEFT_OUT)])


def keep_only_needed(engine: Path, arch: str) -> list[str]:
    """Deletes what is left out from an unpacked archive; what is wrong with it, else []."""
    wrong = problems(set(os.listdir(engine)), arch)
    if not wrong:
        for name in LEFT_OUT:
            (engine / name).unlink(missing_ok=True)
    return wrong
