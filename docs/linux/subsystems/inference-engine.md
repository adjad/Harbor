# Engine, models, hardware

This page covers how Harbor on Linux talks to a language model: the local engine that replaces
oMLX, the model files and how they are downloaded, how the machine's memory and GPU are measured,
and the cloud providers that stand in where no local model is practical. Outcome: `llama-server`
from llama.cpp runs one model per process on a Unix socket, on any GPU through Vulkan or on CPU,
and a cloud-only mode with no engine at all ships first and stays as the fallback.

Cross-cutting decisions (processes, transport, secrets, packaging, milestones) are in
[../DESIGN.md](../DESIGN.md). This page does not repeat them. Where a sentence here says
"unproven", the claim is listed under [Not yet proven](#not-yet-proven).

## Today on macOS

Harbor does no inference in its own process. `service/inference/omlx_client.py` (`OMLXClient`)
sends OpenAI-style HTTP to an engine. Which engine is decided once at import by
`service/engine/mode.py`:

- **Bundled oMLX 0.8.6rc1**, started as a child by `service/engine/manager.py` on `127.0.0.1:8791`.
  It is built from the signed oMLX disk image by `build-support/engine.py`, pruned, hash-locked
  (`engine-source.json`, `engine.lock.json`, `engine-prune.json`), patched by
  `build-support/engine_guard_overlay.py`, and re-signed. The overlay includes a kernel guard
  (`build-support/engine_guard/kernel_guard.py`): a Metal pipeline the GPU cannot build or load is
  remembered and fails at once, which is what keeps M1 to M4 Macs off kernels they cannot run.
- **The user's own oMLX app** on `:8000`, started through `omlx-cli` (`service/main.py`,
  `service/inference/local_peer.py`).
- **Another loopback OpenAI-compatible app** (Ollama, LM Studio, llama.cpp), called
  `local_provider`, limited to the `reasoning`, `agent` and `coding` roles
  (`service/config/endpoints.py`, `service/inference/qualify.py`).
- **A cloud provider** (OpenRouter, Gemini API, any HTTPS OpenAI-compatible endpoint), described by
  `service/inference/providers.py`. "Cloud handles everything" (`remote_only` plus `remote_parity`,
  `service/inference/remote_policy.py`) is also how the Intel Mac build runs.

Roles (`fast`, `router`, `general`, `agent`, `coding`, `reasoning`, `embedding`, `reranker`)
resolve through `role_target()` in `service/config/endpoints.py`, using
`service/config/models.yaml` and the `~/.moe/config.yaml` overlay. One model is resident for all
text roles: the base Gemma 4 E4B (oQ4e, 4-bit MLX), or the tuned `Gemma-Wisp` when setup applies
it. The embedder is Qwen3-Embedding-0.6B (4-bit MLX); the reranker exists but is off by default.

Every connection to the managed engine is attested first. `attributed_transport.py` and
`bundled_peer.py` use `libproc`, `lsof`, `csops` and `codesign` to prove the listener on `:8791` is
the exact child Harbor started. Only then is the API key sent. oMLX also does Harbor's model
downloads (its admin API), model loading and unloading, the memory guard, and per-model sampling
settings (`service/engine/profiles.py`). Hardware detection is `sysctl` only
(`service/setup/hardware.py`); the tiers are 32 GB and up roomy, 24 to 31 comfortable, 16 to 23
standard, under 16 tight, and nothing local is offered below 16 GB.

The wire client and the cloud paths are plain HTTPS and carry over. Everything that touches
processes, sockets, memory, power or credentials is Darwin-specific.

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Local engine | Bundled oMLX (MLX, Metal) | `llama-server`, one pinned upstream tag, built by Harbor CI | works |
| Engine process and residency | oMLX load and unload routes, `/health`, `/api/status` | One process per model: load is spawn, unload is terminate. `EngineAdapter` hides the difference. | works |
| Engine identity check | `libproc`, `lsof`, `csops`, `codesign` | Unix socket in a 0700 runtime directory, `SO_PEERCRED`, `/proc` checks, hashed install tree. Needs a Unix-socket path in `CheckedBackend`; today's seam is TCP only. | works with a limit |
| Engine build and packaging | oMLX disk image, Mach-O, `codesign` | `build-support/engine-linux.py` (new): source tarball, old-glibc container, `ENGINE.json` schema 2, own lock and notice step | works |
| GPU: Vulkan | Metal | Vulkan in the core pack for NVIDIA, AMD and Intel | works |
| GPU: CUDA | none | Optional NVIDIA pack for native packages and the release archive (not Flatpak), downloaded on demand because of its size, built on CUDA 12.8 (covers Maxwell and newer; Kepler has none) | works with a limit |
| GPU: ROCm, SYCL, OpenVINO | none | Not shipped | dropped |
| GPU in Flatpak | none | Vulkan and CPU only, in the reduced Flatpak edition that comes after v1 | later |
| Device choice | none | Self-test per device, fastest correct device wins, stored with driver versions | works |
| Hardware detection and tiers | `sysctl`, RAM only | `/proc/meminfo`, cgroup limit, engine device list, sysfs; budget is free VRAM or free RAM | works |
| Model roster | MLX safetensors, `gemma-4-E4B-it-oQ4e-mtp` and `Gemma-Wisp` | Same tuned Gemma 4 E4B as GGUF (Q4_K_M, Q6_K, Q8_0) plus projector; Linux roster override file | works with a limit |
| Other model families (Ling, Mellum, LFM2.5) | MLX | Not on Linux v1 | dropped |
| Catalogue and downloads | oMLX admin downloader | Harbor downloader: HTTPS, Range resume, SHA-256 and size pins, GGUF verification | works |
| Chat, streaming, tool calls | OpenAI-style over the attested transport | Same wire over the Unix socket | works |
| Thinking switch and sampling | `chat_template_kwargs`, per-model oMLX settings (`enable_thinking: True`, temperature 0.8, top_p 0.95, top_k 64) | `chat_template_kwargs` per request; thinking default and sampling as launch flags (`--reasoning on`, `--temp`, `--top-p`, `--top-k`) | works with a limit |
| oMLX-only request keys | `gpu_power_limit_w`, `X-oMLX-Cache-Store`, guard headers | Stripped by the adapter | dropped |
| Speculative decoding (MTP) | `mtp_enabled` in oMLX profile | No multi-token-prediction head on Linux at first | later |
| Embeddings | oMLX, Qwen3-Embedding 4-bit | Second `llama-server`, Qwen3-Embedding-0.6B Q8_0, CPU | works |
| Tool-retrieval reranker | Qwen3-Reranker MLX, off by default | Not shipped; retrieval stays lexical | dropped |
| Vision input | oMLX VLM engine, safetensors check | `--mmproj` projector; capability read from the engine | works with a limit |
| Audio input to the Ask model | Gemma audio tower in oMLX | Not used. Speech goes through the speech-to-text backend in the voice subsystem. | dropped |
| Save memory, idle unloader | `sysctl` pressure level, oMLX guard | `/proc/pressure/memory`, Harbor-side admission check, terminate to unload | works with a limit |
| Time budgets for local calls | `service/inference/throughput.py`: a speed class from the chip name, refined from finished calls | Starting speed from the onboarding self-test on the chosen device; learning from `llama-server` usage fields | works with a limit |
| Kernel guard for unsupported GPU kernels | Patched oMLX remembers a Metal kernel that fails and refuses it at once | The device self-test plays this role: a device that fails it is not used | dropped |
| Rosetta detection | `sysctl.proc_translated`: the Intel build on Apple silicon gets its own setup message | Not applicable | dropped |
| Save power (GPU caps) | `pmset`, `ioreg`, `gpu_power_limit_w` | Inert. Optional battery hint to lower context or threads. | dropped |
| Prompt-cache housekeeping | `service/omlx_cache.py` | Removed | dropped |
| User's own oMLX app | `omlx-cli`, LaunchAgent | Not applicable | dropped |
| Other local apps | `local_provider` on loopback | Same path, Linux hints, 9931 added | works with a limit |
| Cloud providers | OpenRouter, Gemini, OpenAI-compatible | Unchanged; keys in the Secret Service | works |
| API-key store | Keychain via `/usr/bin/security` | Secret Service in the service; passphrase-encrypted file where no usable keyring exists, never a plain file | works with a limit |
| Cloud-only mode | Intel Mac build, "Gemini handles everything" | Same code, first milestone (M0), default below the local floor | works |
| Privacy classifier for Super Model | Core ML (`laya-coreml`) | ONNX Runtime CPU port; cloud path stays off until calibrated | hidden when unavailable |
| Setup guide and engine mode | `external-omlx`, macOS version gates | `bundled`, `external`, `remote-only`; glibc and backend checks | works |
| Single-process router mode | none | Not used in v1: one `llama-server` process per loaded model | later |
| Ideate | Creative chat on the General model Ask already has loaded; no second model | Same code on whatever serves the General role (`llama-server`, `local_provider` or a cloud model) | works |

## How

### The engine: `llama-server`

- Pin one upstream build tag (tags are `bNNNN`). The design was checked against `b12774`
  (published 2026-11-26); by 2026-12-03 the newest tag was `b12974`. The pin is chosen and
  qualified when M5 starts, not taken from this page. Never resolve "latest": the GitHub "Latest"
  release is `v1.1.0` and carries one file, `nightly-tag.txt`.
- Harbor CI builds from the source tarball (SHA-256 recorded), not from the upstream release
  binaries. In the upstream release workflow the CPU and Vulkan Linux jobs run on `ubuntu-22.04`
  (glibc 2.35) and the CUDA jobs build in an Ubuntu 24.04 container (glibc 2.39). A glibc 2.35
  binary may refuse to start on RHEL 9 family (glibc 2.34), and the CUDA build is linked against
  a newer glibc still. None of this was tested. Harbor CI builds from a pinned tag in a `manylinux_2_28` container with static
  libstdc++. Upstream sets no static-libstdc++ flag, so that part is Harbor's own addition and
  is untested.
- Build flags, copied from the upstream release workflow: `-DGGML_BACKEND_DL=ON
  -DGGML_NATIVE=OFF -DGGML_CPU_ALL_VARIANTS=ON -DGGML_VULKAN=ON`, plus
  `-DCMAKE_INSTALL_RPATH='$ORIGIN' -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON` so the executable finds
  `libggml.so` and `libllama.so` beside itself. The CUDA pack adds `-DGGML_CUDA=ON`. Vulkan needs
  `libvulkan`, `glslc` and the SPIR-V headers at build time (the build documentation warns the
  loader's dev package does not always pull the headers in).
- Output layout in the tree from DESIGN section 9. The backend plugins sit next to the
  executable, because `ggml_backend_load_all()` searches only the executable's directory and the
  current directory. A sibling `lib/` directory is not searched. (Another route is to set
  `GGML_BACKEND_DIR` at build time; this design does not.)

```
engine/bin/llama-server
engine/bin/libggml*.so, libllama.so    shared libraries
engine/bin/libggml-cpu-*.so            CPU variants, picked at run time (GGML_BACKEND_DL)
engine/bin/libggml-vulkan.so           Vulkan plugin
engine/ENGINE.json                     {schema: 2, platform: "linux", arch, glibc_min,
                                        build: "bNNNN", backends: [...],
                                        source_sha256, tree_sha256}
```

  The CUDA pack unpacks `libggml-cuda.so` into the same directory. Whether the two packs can
  share it is listed under Not yet proven.
- A missing `libvulkan.so.1` makes the Vulkan plugin fail to load. Upstream skips a plugin that
  fails to load, and in release builds it does so without printing anything. So the engine should
  start on a CPU plugin, but the device list simply omits Vulkan, with no log line saying why.
  Harbor's self-test has to report "no Vulkan device found" as its own state. This is a test, not
  an assumption (see Tests).
- `engine.lock.json` keeps `source_tree_sha256` (schema 1 today, with `minimum_macos`); the prune
  list is the separate `engine-prune.json`. Linux needs its own lock and its own schema 2
  `ENGINE.json`. `build-support/engine_licenses.py` reads Python package metadata from the staged
  oMLX site-packages, so it cannot inventory a C++ engine. Linux needs a separate notice step
  listing MIT (llama.cpp, ggml), the model licences (Gemma 4 is Apache-2.0 per its card; the
  Qwen3-Embedding licence was not checked) and, for the CUDA pack, NVIDIA's redistribution terms.
  `scripts/engine_smoke.py` is not reusable as it is: it builds an `EngineLayout` from the oMLX
  tree (`py/`, `sp/`, `omlx/`, `omlx_web/`), starts `EngineManager` on a TCP port and also checks
  `/v1/rerank`. It is ported (see Tests).
- Security: the engine binds to a Unix socket only. `--host 0.0.0.0` is never passed. Harbor owns
  the patch cadence of llama.cpp's HTTP server code.

Launch command shape for the chat model, one process:

```
<engine>/bin/llama-server \
  -m <gguf> --mmproj <mmproj-gguf> --alias Gemma-Wisp \
  --host $XDG_RUNTIME_DIR/harbor/engine/chat.sock \
  --api-key-file <0600 file> \
  --jinja -c 16384 -np 2 --kv-unified --reasoning on --reasoning-format deepseek \
  --fit on --metrics --temp <t> --top-p <p> --top-k <k>
```

- `--alias` equals the role id in `models.yaml`, so `role_target()` and the roster keep working.
- The API key goes in a 0600 file passed with `--api-key-file`, never on the command line.
- `-c` is the total context. With an explicit `-np 2` and no `--kv-unified`, upstream gives each
  slot `-c` divided by the slot count, so 16384 would be 8192 per request. `--kv-unified` makes
  the two slots share one 16384 pool; the upstream default turns it on only when the slot count
  is left on auto. The qualification run measures the real window per request.
- Thinking is on by default today. Harbor's catalogue profile sets `enable_thinking: True`, and
  `models.yaml` treats an omitted kwarg as "on". Whether llama-server runs Gemma 4 with thinking
  on when a request says nothing is unverified, so the launch sets it: `--reasoning on` (upstream
  default is `auto`, "detect from template"). `--chat-template-kwargs
  '{"enable_thinking":true}'` is the alternative. Requests that turn thinking off still send
  `enable_thinking: false` per request.
- `--reasoning-format deepseek` delivers thoughts as `reasoning_content`; the client already also
  splits inline `<think>`.
- KV cache stays at f16. Upstream's function-calling notes warn that extreme KV quantisation
  (their example is `-ctk q4_0`) can substantially degrade tool calling.
- The socket file is created by llama-server with the process umask. The service starts the child
  with umask 0077 so the file is 0600, and deletes a stale socket file first (binding to an
  existing path fails). A Unix socket path is limited to 107 bytes on Linux, which the
  `$XDG_STATE_HOME/harbor/run` fallback can exceed under a long home path; the launcher checks the
  length and refuses with a clear message.
- The upstream command line is moving (the default port is now 9931, not 8080; `--fit` and
  `--reasoning` are recent). Every flag above is re-checked against the pinned binary's own
  `--help` when the pin is bumped, and CI runs that check.

### Process model, residency and activity

`service/engine/llamacpp.py` is a new process manager, not a `launcher=` argument to
`EngineManager`. Today `EngineManager.launcher` is only an argv prefix that replaces
`python -m omlx.cli serve`; `command()` still appends `--host 127.0.0.1 --port N --base-path`,
`prepare()` writes oMLX's `settings.json` and `model_settings.json`, `_port_in_use()` probes TCP,
`wait_ready()` polls a TCP port, and the manager holds one child. `service/engine/runtime.py`
keeps one `manager()` singleton. `llama-server` rejects `--base-path`, and the design needs two
children (chat and embeddings, more later), so the Linux class is a sibling that keeps a table of
children by socket name and reuses the helpers (`_write_private`, `_rotate_log`, `reap_orphan`'s
SIGTERM then SIGKILL, the pid record). `runtime.manager()` returns it on Linux. Tests can still
substitute a stub server, as they do now. Loading a model is spawning its process; unloading is
`SIGTERM`, then `SIGKILL`.

`EngineAdapter` has six methods: `health`, `list`, `status`, `load`, `unload`, `activity`.
`OmlxAdapter` is the current code, moved. `LlamaServerAdapter` maps them:

| Method | Linux implementation |
|---|---|
| `health` | `GET /health` on the socket: 200 `{status: ok}` when ready, 503 while loading, no key needed |
| `status` | Process alive, `/health` ok, and `GET /props` (`model_path`, `modalities`, `total_slots`, `is_sleeping`, `build_info`) |
| `activity` | `GET /metrics` (needs `--metrics`): `llamacpp:requests_processing`, `llamacpp:requests_deferred` |
| `load` | Spawn, poll `/health`, report the existing "Loading model... (Ns)" status |
| `unload` | Terminate the process |
| `list` | The files the catalogue says are installed, plus what `/props` reports |

- Admission refusal. oMLX returns 507 when a load is refused. On Linux Harbor checks memory first
  (below) and returns the same 507 and message itself, so callers do not change.
- Health and props requests must not count as activity for the idle unloader.
- `--sleep-idle-seconds` is not used to free memory. Router-mode sleep is reported to keep the
  process and some GPU memory; rely on process exit.
- `idle_unloader.py` and `memory_saver.py` call `OMLXClient.unload(model)` (and its load and
  status calls) today; those calls are routed through the adapter. `memory_saver` and the idle
  unloader also read oMLX's per-model status rows and `/api/status` counters before they unload,
  and refuse to unload blind when a row is missing, so `LlamaServerAdapter.status` and `activity`
  must return rows in the same shape or Save memory never acts.
- If an adapter cannot unload, the degraded mode is "always loaded", with Save memory shown as
  unavailable.

### Engine identity: `service/platform/linux/peers.py` and `service/inference/linux_peer.py`

The existing seam is narrower than a module swap. `authority_for(port)` in
`service/inference/attributed_transport.py` is keyed on a TCP port: port 8791 lazily imports
`bundled_peer.BundledAuthority` (or `_UnavailableAuthority` when that module is missing, which
refuses every load), and any other port gets the desktop-oMLX authority. The object it returns has
`load()`, `binding()`, `uid` and `connected_peer(sock, pid, incarnation)`, and `CheckedBackend`
calls it only from `connect_tcp`, only for host `127.0.0.1` and that port. It has no Unix-socket
path at all. `bundled_transport(base_url, key)` returns the checked transport only when the URL
port is 8791. So a Unix-socket engine needs three changes, not one new module:

- `CheckedBackend` gains `connect_unix_socket`, which connects, reads `SO_PEERCRED` and runs the
  checks below before any byte is written. Using a plain `httpx.AsyncHTTPTransport(uds=...)`
  (which exists, and takes `uds` in its constructor) would skip the identity check entirely, so
  it is only the base for the checked one.
- `authority_for` and `bundled_transport` select on the endpoint's socket, not on a port.
- The three callers that build their own client with `bundled_transport` (`service/search/
  embedder.py`, `service/router/reranker.py`, `service/engine/downloads.py`) take the socket
  endpoint too. They build `base_url + "/v1/embeddings"` today, so the `Endpoint.socket` field
  needs a stable placeholder host in `base_url` for URL building.

The module `service/inference/linux_peer.py` then provides the authority object with the checks
below.

At launch:

1. Create `$XDG_RUNTIME_DIR/harbor/engine/` (mode 0700, owned by the user, on tmpfs). If
   `XDG_RUNTIME_DIR` is unset (minimal sessions without logind), use `$XDG_STATE_HOME/harbor/run`
   with the same mode checks. Never `/tmp`.
2. Start the engine with `--host <dir>/chat.sock`. Record the pid, `/proc/<pid>/stat` field 22
   (start time, in clock ticks since boot) and `/proc/sys/kernel/random/boot_id` in `engine.pid`.
   The stat line has the command name in parentheses, which can contain spaces, so parse from
   the last `)`. The boot id matters when the file lives under `$XDG_STATE_HOME`, which survives
   a reboot, unlike the runtime directory.

Before any byte is sent, including the key:

3. Connect. Read `getsockopt(SO_PEERCRED)`: pid and uid must equal the recorded child pid and the
   service's uid. For a listening socket the kernel records the credentials of the process that
   called `listen()` (unix(7): "at the time of the call to connect, listen, or socketpair"), and
   llama-server calls `listen()` itself, so the pid is the engine's.
4. `readlink /proc/<pid>/exe` must equal the pinned engine path and inode. The start time must match
   `engine.pid`. The parent pid must equal the service's pid.
5. The socket file must be owned by the uid, mode 0600, in the 0700 directory.
6. The install tree must be root-owned (deb, rpm) or user-owned and not group- or world-writable,
   and every file is hashed against the lock manifest once per version (cache by inode and mtime).

`SO_PEERCRED` is set by the kernel when the connection is made, so a process squatting on the path
cannot forge it. A pathname socket is used, not an abstract one: abstract sockets ignore file
permissions, and a Flatpak with `--share=network` can reach them from the host.

If `/proc` is restricted (a `hidepid` mount), the check degrades to the pinned-binary hash with a
visible warning. If a pinned build lacks Unix socket support, the fallback is loopback TCP on a
random port with a `/proc/net/tcp` inode to `/proc/<pid>/fd` match and the same exe and start-time
checks. The pinned README documents `--host` accepting a `.sock` path, so the fallback is expected
to stay unused.

The residual risk is the same as on macOS: a process running as the same user can still `ptrace`
the engine or replace files the user owns. Root-owned install paths for the native packages reduce
it. This code is security-relevant and gets its own review (DESIGN section 3).

### Endpoints and roles

`service/config/endpoints.py` treats an endpoint as managed only when `name == "local"`, the URL is
loopback, the profile is `omlx` and the credential reference is `local_omlx`. Roles `fast`,
`router`, `embedding` and `reranker` refuse any unmanaged endpoint. A Unix-socket engine has no
loopback URL, so the rule is extended, not removed:

- `Endpoint` gains a `socket` field. A managed Linux endpoint has `profile == "llamacpp"`, a socket
  path under the runtime directory, and is launched by Harbor.
- `providers.py` gets a `llamacpp` wire profile beside `omlx`. Only the oMLX-only routes move behind
  the adapter; the chat, stream, tools and embeddings code in `OMLXClient` is unchanged.
- The managed rule for `embedding` becomes "managed, or launched by Harbor on its own socket".
- `httpx.AsyncHTTPTransport(uds=...)` exists (checked in httpx's source; its documentation page
  shows only the synchronous class). Harbor does not use it bare: the checked transport above
  wraps the same mechanism. Long SSE streams over it are soak-tested.
- `is_local_provider_origin` also refuses 8791 (`BUNDLED_PORT`). On Linux nothing listens there,
  so that refusal is harmless and stays; it only means a user cannot attach their own server to
  8791.

### Request translation

`LlamaServerAdapter.payload_filter` removes keys that only oMLX understands before sending:
`gpu_power_limit_w`, the `X-oMLX-Cache-Store` header, the guard headers. Cloud requests are
untouched; the remote-only validator already refuses unknown keys.

- Thinking off: `chat_template_kwargs: {"enable_thinking": false}` per request. The per-model lists
  in `models.yaml` (`no_thinking_capable`, `thinking_required_after_tool`, `explicit_thinking`) are
  keyed by model id, so they apply as they are to the `Gemma-Wisp` alias.
- Sampling: Harbor omits sampling from requests and lets the engine's per-model settings decide.
  `llama-server` has no such file, so the catalogue's engine profile (`temperature`, `top_p`,
  `top_k`, context size) becomes launch flags, and the user's Advanced settings (`temperature`, `top_p`,
  `top_k`, `service/advanced_settings.py`) stay as request body fields, which llama-server accepts
  per request. The effective values are logged and shown in `/setup/status`. Which temperature to
  ship (the Mac profile uses 0.8; the base model's published recommendation is 1.0) is decided on
  bench results, not by default.
- Guard refusals become plain HTTP 503 or 507 with the existing user message.

### Hardware detection and memory budget

`service/setup/hardware.py` gains a Linux branch behind `sys.platform`. A failed probe must never
reach the UI as "couldn't read memory"; it falls back to cloud-first setup.

- RAM: `/proc/meminfo` (`MemTotal` for tiers, `MemAvailable` for load decisions), clamped by the
  cgroup v2 `memory.max` of Harbor's own cgroup (path from `/proc/self/cgroup`). The root cgroup
  has no `memory.max`, so on a normal desktop there is usually nothing to clamp; in a container the
  file is at `/sys/fs/cgroup/memory.max`.
- CPU name: `/proc/cpuinfo` or `lscpu`.
- GPUs: the bundled `llama-server --list-devices` is the primary source (backend, name, total and
  free MiB; the line format is known only from user reports, not upstream documentation, so the
  parser is tested against recorded output from several builds). It needs no extra package.
  Cross-checks: `nvidia-smi --query-gpu=memory.total,memory.free --format=csv` where the
  proprietary driver is installed, and, for AMD only, sysfs
  (`/sys/class/drm/card*/device/mem_info_vram_total`; Intel and NVIDIA do not expose it). Vendor
  ids from sysfs identify the card on every driver. `llvmpipe` and other software rasterisers are
  discarded, and one can be listed as `Vulkan0`, so the first Vulkan device is never assumed to
  be a GPU.
- The `Hardware` dataclass grows `gpus[]`, `vram_mb`, `unified` (APU, memory from system RAM) and
  `backend`. `detect_hardware(run=...)` keeps its injectable runner for tests.

Budget and fit:

- `budget` = free VRAM for a discrete GPU; `MemAvailable` minus 3 GiB for CPU or APU.
- A model fits when `weights * 1.05 + KV(context) + projector + 1.5 GiB <= budget`.
- The local floor changes from "16 GB RAM" to "discrete GPU with 8 GB free, or 16 GB RAM".
- Free VRAM is re-read just before every load. Browsers and compositors move it.

Tiers (DESIGN section 7 is the authority, with one difference noted below):

| Machine | Quant | Context | Notes |
|---|---|---|---|
| CPU only, 8 GB RAM | Cloud. No local model is offered. | None | Tool context needs 8,192 tokens, which `qualify.py` checks and this machine cannot hold |
| CPU only or iGPU, 16 GB RAM | Q4_K_M | 8k | Embedder on CPU. Browser plus tools at once is tight. |
| 6 GB VRAM | Q4_K_M, partial offload (`--fit`) | 8k | Embedder and vision on CPU. Full offload does not fit: by the formula above, weights (4.98 GB is 4.64 GiB, times 1.05) plus the 1.5 GiB margin already come to about 6.4 GiB before any KV cache. DESIGN lists "6 to 8 GB VRAM" as full offload; that row needs this split. |
| 8 GB VRAM | Q4_K_M, full offload | 16k | Projector offload off (`--no-mmproj-offload`), embedder on CPU. Tight at 16k: needs the measured KV figure. |
| 12 to 16 GB VRAM, or 24 GB RAM | Q6_K | 16k | Projector and embedder may use the GPU |
| 24 GB VRAM or more, or 32 GB RAM | Q8_0 | 16k and up | |

The GB figures for KV cache, projector and CPU speed are estimates. Published figures for E4B at
Q4_K_M range from 2.5 to 10 GB total depending on context. A measured table from real machines
replaces them before users see tiers (see Not yet proven).

#### Tiers as built

The table above was the plan. What `service/engine/linux/choose.py` does is below. It is driven by
measurements only: total and free system memory, each device's memory, kind (separate card,
built-in, processor) and backend, its measured speed from the first-start test, and each model's
size and shape from `linux/engine.lock.json` (layers, longest context, attention memory per
1,024 tokens and the per-layer embedding table, all read from the GGUF headers). No rule names a
model, a card or a vendor; `tests/test_linux_engine_hardware.py` checks that the same memory
gives the same answer on AMD, Intel Arc, NVIDIA (own driver, NVK, CUDA) alike.

The rules, in order:

1. **Device.** The fastest device that passed its test. Unmeasured, a separate card is trusted and
   a built-in graphics processor is not (many are slower than the processor). With both NVIDIA
   engines, CUDA. A device the person chose wins unless it failed.
2. **Room.** A separate card: its memory less 500 MB for the desktop. Anything else shares system
   memory and is budgeted from that alone: total less 3.5 GB (a desktop with a browser open) less
   the live reserve. A built-in graphics processor's reported memory is never used: the engine
   reports every heap the driver lists, or only the BIOS carve-out.
3. **Model.** The largest model that fits whole on the device, and
   - on shared memory, unless it is the smallest: measured, and its whole file, attention memory
     and scratch within 30% of system memory (`SHARED_SHARE`);
   - where measured: a typical turn within 15 s at its speed (the smallest model's measured speed
     scaled by the ratio of their weights).
   The smallest model only has to fit: it is what keeps a small computer local.
4. **Split.** If no model fits whole on a separate card, the smallest goes partly on it: as many
   layers as its memory holds (`--gpu-layers N`), if that is at least a quarter of them, and the
   rest on the processor, counted in what the processor's side needs. Otherwise the processor.
5. **Context.** At least 16,384 tokens. It doubles (32k, 64k, 128k, up to the model's longest)
   while the extra attention memory takes at most half of what is left once the model is loaded,
   and the device reads a whole context in 60 s at its measured speed (an unmeasured card is
   trusted; an unmeasured processor or built-in graphics stays at 16k).
6. **Picture reader.** On a card it comes after the context: it goes on the card where it still
   fits beside the model and that context, so a larger card never gets less context for the same
   model (a larger model may start at less: that is the model growing, not the room shrinking).
   Otherwise, and on shared memory, it stays loaded only where what Harbor then holds in system
   memory is within the 30% share; otherwise it loads when a picture comes.
7. **Floor.** The least memory at which the smallest model fits on the processor beside the
   reserves (about 7 GB today, `floor_mb`). Below it nothing local is offered, and `harbor doctor`
   and Settings say how much the computer has and how much is needed.

What that comes to with today's two models (every cell is a case in the test grid):

| Computer | Device | Model | Context | Picture reader |
|---|---|---|---|---|
| Under about 7 GB, no card | none | cloud provider offered | | |
| 8 to 16 GB, processor or built-in graphics | processor, or the built-in graphics once measured faster | E2B | 16k (64k on fast built-in graphics) | loaded when needed |
| 24 GB and up, shared memory, measured fast | the faster, measured | E4B if a turn takes 15 s or less, else E2B | 16k to 32k | kept loaded |
| 2 GB card | the card and the processor, 14 of 35 layers on the card | E2B | 16k | loaded when needed |
| 4 GB card | the card, all layers | E2B | 64k | in system memory where there is room |
| 6 GB card | the card, all layers | E4B | 32k | in system memory where there is room |
| 8 GB card | the card, all layers | E4B | 64k | on the card |
| 12 GB card and up (RX 7900 XT: 20 GB) | the card, all layers | E4B | 128k | on the card |

Overrides. Settings, and a file the person can edit, `~/.config/harbor/engine.json`
(`$XDG_CONFIG_HOME/harbor/engine.json`), choose the model, the device, the layers on the graphics
device (`"all"` or a number) and the context; the file wins. A value Harbor can't use is ignored
and `harbor doctor` names it; the others still count. The file is read only when it is a regular
file of 64 KB or less, and again only when it changes. On a separate card, a chosen split or
context is held to the card's free memory (less context first, then fewer layers, and the
processor if not even one layer fits), because what overflows a card can spill into system memory
that nothing budgets. The memory guard below checks every start, so a choice can fail to load but
never takes the desktop's memory.

The memory guard, at every start:

- The live reserve stays free beside every load: a sixteenth of the memory, 512 MB to 2 GB
  (about 1 GB on 16 GB). Counted when a model is offered and again right before each chat or
  search start.
- A load is refused while the kernel's memory pressure (PSI) is critical, however much is free.
- With less free than planned, a start first takes less context, then leaves the picture reader
  out, then moves to the next way down the ladder; if none fits it says how much must be free.
- One chat engine at a time. The search model is stopped before the chat model when memory is
  short. An engine about to start promises its memory first, so two starting at once never count
  the same free memory.

Processors: the package ships every x86-64 variant of the ggml CPU library that the pinned build
makes, from plain x86-64 (`x64`) through `sse42`, AVX (`sandybridge`, `ivybridge`, `piledriver`),
AVX2 (`haswell`, `alderlake`) to AVX-512 (`skylakex` to `sapphirerapids`). The engine loads the one
with the most instructions this processor has (`linux/packaging/engine_files.py`, `X86_NEEDS`), and
the NVIDIA engine keeps the same set (`cuda.py`). The test checks every feature set a real x86-64
processor can have. An engine that still stops with SIGILL says that the processor lacks an
instruction it used.

### Device self-test

Defined in DESIGN section 7. Implementation points: `llama-server --list-devices` enumerates;
`--device` selects one (and `CUDA_VISIBLE_DEVICES` where the CUDA pack is in use); on a laptop with two GPUs Harbor picks explicitly and shows which in Settings, because
Vulkan device order ignores the compositor's GPU choice. Result and driver and Mesa versions are
stored and the test reruns when either changes. Policy after the test: NVIDIA with the CUDA pack
installed and a driver at or above the pack's minimum uses CUDA; everything else uses Vulkan; no
device or no Vulkan loader uses a CPU plugin. The self-test runs a small pinned GGUF shipped in
the engine tree, so it needs no download. nouveau with Mesa NVK is a Vulkan device and the
self-test decides whether it is used. Intel before Skylake has Vulkan only through `hasvk`, where
a distro builds it; otherwise it runs on CPU. The minimum depends on which CUDA toolkit the pack
is built with. The pack is CUDA 12.8 (Maxwell and newer; Kepler has none). NVIDIA's release notes give 570.26 for CUDA 12.8 and name only the R580 branch for
13.0, R590 for 13.1 and R620 for 13.5. Upstream builds both a 12.8 and a 13.5 CUDA package, so
12.8 is the choice: it keeps the 570 floor and covers Maxwell and newer, where 13.5 would raise
the floor to R620.

### Time budgets and speed learning

Since 0.1.9 every local call's deadline is sized by `service/inference/throughput.py`. Today it keys
on the chip name: it runs `/usr/sbin/sysctl -n machdep.cpu.brand_string` and maps "Apple M2 Pro"
and the like to a class with fixed prompt-read and output speeds (tuned with `Gemma-Wisp` on oMLX).
An unknown name gets the cautious `unknown` class (280 prompt tokens and 22 output tokens a second),
and `HARBOR_PERF_CLASS` forces a class. After each finished call on the managed engine,
`omlx_client._observe_local_call` reads `usage.prompt_tokens`, `usage.completion_tokens` and
`usage.prompt_tokens_details.cached_tokens` and moves a slowdown factor, bounded to 0.6 to 3.0.
`local_timeout()` never returns less than the caller's fixed budget.

On Linux `sysctl` is missing, so every machine would get the `unknown` class: safe, but on a fast
GPU the budgets stay several times too long, because the learned factor cannot go below 0.6. Linux
needs a key that is not a chip name: the self-test result for the chosen device. The onboarding
self-test (DESIGN section 7) already measures prompt and output tokens per second with the pinned
test model; the class is built from those figures, scaled to the real model by its size, and stored
with the self-test result (so it is re-measured when the driver or Mesa version changes).
Learning then continues from the usage fields `llama-server` returns, through the same
`observe()`, once the managed `llamacpp` endpoint counts as the managed engine.
`HARBOR_PERF_CLASS` keeps working. If `llama-server` does not report `cached_tokens` while its
prompt cache is on, a call without the field is not observed, so a cache hit cannot shorten later
budgets. Cloud calls need nothing: `local_timeout()` already defers to
`remote_policy.cloud_call_timeout`.

### Memory pressure, admission and unloading

- `memory_saver.pressure_level()` reads `/proc/pressure/memory` (`some avg10`, `full avg10`) and
  maps it to NORMAL, WARN and CRITICAL. If pressure stall information is disabled, it falls back to
  the `MemAvailable` fraction. Unknown still means "never park", as today. Thresholds start
  conservative and are tuned on real machines against the batch-window rule in `memory_saver.py`:
  below 24 GB of RAM (read through `os.sysconf`, which works on Linux) a WARN level does not close
  a model-load window until it has run `BATCH_MIN_S` (6 minutes), CRITICAL closes it at once, and
  two windows in a row closed early double the wait. On a cgroup-limited host `sysconf` reads the
  host's RAM, so the budget figure from hardware detection is used there instead.
- `EngineManager.admit()` compares the required bytes with the budget above before spawning and
  refuses with the 507-style message. There is no equivalent of oMLX's process memory enforcer, so
  a runaway KV cache can still reach the kernel's out-of-memory killer. Fixed `-c`, `--fit` and the
  pre-load check lower that risk; they do not remove it.
- The engine child gets `oom_score_adj` +200 (written to `/proc/<pid>/oom_score_adj`) so the kernel
  prefers it over the user's desktop.
- `power_tier.py` stays inert: `capping_engine()` is false off the bundled oMLX. Optionally the
  service reads UPower `OnBattery` (`org.freedesktop.UPower`) or power-profiles-daemon and picks a
  smaller context or fewer threads. No GPU watt cap exists for consumer GPUs without root.

### Models and the tuned GGUF

- Build pipeline, run on the packaging machine or the existing training box, starting from the
  merged bf16 multimodal folder that `docs/training/r1/brev/README.md` already produces:
  1. `convert_hf_to_gguf.py` to F16 or BF16 (text).
  2. `convert_hf_to_gguf.py --mmproj` for the projector.
  3. `llama-quantize` to Q4_K_M, Q6_K and Q8_0, optionally with an importance matrix computed on
     Harbor's tool-call transcripts.
  4. Publish to a new repository with a SHA-256 and byte size per file, recorded in
     `service/setup/catalog.py`.
- The MLX oQ4e files are not reverse-converted. The merged full-precision checkpoint (about 16 GB)
  of the tuned model is not published and not recorded in the repository: `docs/training/r1/brev/README.md`
  describes how it is produced, but nothing records where it is kept or its hash. Recording it
  (location, size, SHA-256) is the first M5 task; no GGUF can be built before it.
- Approximate sizes from the published E4B GGUF cards: Q4_K_M 4.98 GB, Q6_K 7.07 GB, Q8_0 8.19 GB,
  BF16 15.1 GB. Embedding model Q8_0: 639 MB.
- The projector may be regenerated from the merged weights or taken from the stock base GGUF. The
  tuning only targets language layers, so the stock one may work; test both.
- The base model GGUF from the upstream conversion repository stays as the untuned fallback.
- Roster: ship a Linux default file (merged under `~/.moe/config.yaml`, like the existing overlay)
  that points every text role at `Gemma-Wisp` and the embedder at `Qwen3-Embedding-0.6B`. This also
  avoids today's mismatch where `models.yaml` names the base model `gemma-4-E4B-it-oQ4e-mtp` for
  every text role and `Qwen3-Embedding-0.6B-4bit-DWQ` for embedding, so a fresh install does not
  rely on `_stranded_roles`. The three capability lists in `models.yaml` already contain
  `Gemma-Wisp` (`no_thinking_capable` and `thinking_required_after_tool`), so the Linux file
  needs them only if the `--alias` differs per quant. `explicit_thinking` lists only Ling ids.
- Models are never inside a package. Location: see "Changes to existing code" (`engine/` under the
  data root, with a setting to move it to another disk).

### Catalogue and downloader

`service/engine/downloads.py` is rewritten on Linux; the `/engine/downloads` response schema is
unchanged so the UI is unchanged.

- `CatalogModel` gains `platform` (`darwin` or `linux`), `format` (`mlx` or `gguf`), `quant`,
  `files` (`[{name, url, bytes, sha256}]`) and an `mmproj` entry. Linux entries: the tuned GGUF at
  three quants plus projector, the base GGUF, `Qwen3-Embedding-0.6B` Q8_0.
- Plain HTTPS GET with `Range` resume against `huggingface.co/.../resolve/...` URLs through `httpx`.
  No `huggingface_hub`, no `llama-server -hf` (unpinned, unhashed, bypasses the "catalogue repos
  only" rule).
- Partial files are `*.part`. Only known-bad files are deleted, never a directory tree.
- Before starting: `statvfs` free-space check. After: size, SHA-256, GGUF magic bytes, and no files
  outside the pinned set. `weights_complete` and `verify_download` gain a GGUF branch.
- Tasks keep oMLX's semantics: retry, cancel, delete task, resume after restart. Failure strings
  for offline, gated and no-space are reused. "Remove it in Finder" becomes "Remove it from
  `<path>`".
- A Harbor-hosted mirror option is kept for the tuned files in case the upstream repository is
  removed or gated.

### Embeddings

A second `llama-server` on `embed.sock`:

```
llama-server -m Qwen3-Embedding-0.6B-Q8_0.gguf --embedding --pooling last -ub 8192 \
  --alias Qwen3-Embedding-0.6B -ngl 0 --host <dir>/embed.sock --api-key-file <file>
```

The upstream README lists `--embedding, --embeddings` as one option and the model card uses
`--embedding`; both spellings are accepted. `service/search/embedder.py` keeps `POST
/v1/embeddings`, batch 32 (up to 4 batches in flight), the query-side `Instruct: ...\nQuery: ...`
prefix, 1024 dimensions. It already L2-normalises every vector on the client (`_normalize`), so no
change is needed there. `embedder.cache_key` already keys vectors by `target.identity`, so old MLX
vectors are discarded and recomputed once. The embedder builds its own `httpx` client and takes
the checked transport only through `bundled_transport` (see Engine identity), so it must be moved
to the socket transport. `warm()` calls `/v1/embeddings` with the text "warm" to preload; with a
process per model that call also starts the process. The process uses about 0.7 GB of RAM and no
VRAM. It is off in cloud-only mode. The `-ub 8192` flag comes from the model card; whether the
batch size must be raised with it is checked against the pinned build.

### Vision

Pass `--mmproj` at launch. The capability gate in `service/vision.py`, `service/voice.py` and
`service/encoders.py` currently reads oMLX status rows and (in `vision.py` and `voice.py`) the
checkpoint's `config.json` and safetensors tensor names, so a GGUF would be refused. Replace it with a question to the engine:
`GET /props` (`modalities`) and `GET /v1/models` (`architecture.input_modalities`). Content parts
stay `image_url` with a base64 data URL. Encoder prewarm and release routes return 404, and the
client already treats one 404 as "unsupported for this run". The projector costs roughly 0.5 to
1 GB; on 8 GB cards it stays on CPU. If the engine reports no image modality, `vision.py` raises
`VisionUnavailable` (today's text is "Harbor reads pictures only with a model on this Mac.",
reworded by the platform wording layer) and cloud is offered. `encoders.py` does not read
checkpoints; it asks `/v1/harbor/encoders` and the prewarm route, which is the part that returns
404 on llama-server.

Audio: Harbor on Linux does not send recordings to the Ask model. `voice.py` calls the
speech-to-text backend (DESIGN section 6) and sends text. The `input_audio` part stays in the code
for cloud models that accept it under `remote_parity`.

### Other local apps (`local_provider`)

The existing path works on Linux unchanged: loopback HTTP, anonymous, server-side qualification
bound to URL, prefix and model. Changes: probe llama-server's current default port 9931 as well as
8080; ports 8000, 8765 and 8791 stay refused by `is_local_provider_origin` (8791 is unused on Linux);
hints read "`systemctl --user
start ollama`", "`flatpak run ...`" and "`llama-server -m model.gguf --port 8080`" in place of
"open the oMLX menu-bar app"; offer manual port entry. It still cannot hold `fast`, `router`,
`embedding` or `reranker`. Anything on loopback can answer, so the existing guards (loopback only,
port range, no credentials sent, qualification record) stay mandatory. A Flatpak needs
`--share=network` to reach host loopback.

### Cloud providers and cloud-only mode

Registry, HTTPS-only rule, origin pins, redirect and size limits, Gemini and OpenRouter reasoning
replay and the masking of emails, phone numbers and card numbers are plain Python and unchanged.
Cloud-only mode (`HARBOR_REMOTE_ONLY=1` with an `inference.remote_only` profile, or Settings
writing the profile plus `remote_parity: true` and restarting) is the first Linux deliverable (M0).
It needs no engine, no identity check, no download and no GPU.

- First run chooses it automatically when hardware says "tight" (no local floor met) and offers it
  as an alternative at every tier. It is also the recovery path when the local engine fails
  qualification.
- Embeddings and rerank stay off (keyword Smart Search) and the Super Model cloud path is off.
  Ideate stays on: it is a chat on the General role, so in cloud-only mode it runs on the cloud
  model.
- The provider model list in `service/inference/remote_policy.py` (named Gemini and OpenRouter
  models with 1,000,000-token windows; `providers.py` holds only the wire profiles and origins)
  and the profile format in `docs/REMOTE_INFERENCE.md` are time-sensitive and is re-checked at release.
- The consent copy for the data-limit lift under `remote_parity` (up to 9 images of 5 MB, one
  recording of 10 MB, 16 MB total) is reworded for Linux.

Key store. `resolve_keychain(name, base_url)` in `service/config/provider_credentials.py` is the
only secret-store call on the Python side. On Linux it reads the Secret Service over D-Bus through
the service's client (SecretStorage: jeepney plus the compiled `cryptography` wheel; DESIGN section 8), with these attributes: `xdg:schema` `com.harbor.Inference`,
`account` `<name>:<sha256(base_url)>` (the existing origin-bound name), `service`
`com.harbor.inference`. The writer (the shell or `POST /inference/cloud`) must use identical
attributes or keys vanish, so connecting a provider ends with a read-back check. Where no
`org.freedesktop.secrets` owner exists, the passphrase-encrypted-file route from DESIGN section 8 applies (never a plain file),
with a visible notice. The 5-minute key-reuse cache turns on for any slow store, not only
`x86_64`. Remote-only credential references generalise from `keychain:<name>` to `store:<name>`.

### Privacy classifier for Super Model

`laya-coreml` is a direct runtime dependency (`requirements-runtime.txt`, the lock file) and is
Core ML only. On Linux the import fails, `_load_failed` is set, and
`cloud_super_model_eligible` returns false: nothing ever goes to the cloud under Super Model. That
is safe (uncertainty means local) and is the Linux default until the port exists.

Port: `service/inference/laya_onnx.py` with the same interface that `super_model.py` calls today:
`laya.load(model_id, revision=..., compute_units=...)` and `predict(prompt, questions)`, which
returns `answers[name]["noul"]` for the three questions `private`, `computer` and `context`
(1024-token capacity, 1.0 s timeout, risk ceiling 0.05). The Mac load asks for `cpu_gpu`; the
ONNX port runs on CPU. Export from the original PyTorch checkpoint, not from the `.mlpackage`
(no supported Core ML to ONNX converter is known): `optimum-cli export onnx`, then int8
quantisation, then re-calibrate the three heads on the existing fixtures. The architecture of the
Laya model is not recorded anywhere in this repository (the published id is
`aac6fef/laya-multilingual-coreml`), so the export settings are not known yet. One
lazily loaded `InferenceSession`, two intra-op threads. `requirements-runtime.txt` gets
`laya-coreml; sys_platform == "darwin"` and `onnxruntime` plus `tokenizers` for Linux; the Linux
lock is generated separately (DESIGN section 9). The hand-written regex gates in `super_model.py`
are unchanged. Any load error stays fail-local. The port is blocked if only the Core ML artefact
exists.

### Qualification before any local role is on

A local role is enabled only after one acceptance run per pinned engine build and per quant:
a ported `scripts/engine_smoke.py`, `service/inference/qualify.py` and the model bench. The bench
(98 scenarios) is not in the tree at `afe1e35` or `1b8499a`: `scripts/modelbench` does not exist there, and the
nearest harness in `scripts/` is `scripts/toolbench` with `run_toolbench.py`. The bench has to be
merged before M5, or the qualification falls back to the toolbench alone. The checklist:

1. Chat, streaming, `usage.prompt_tokens`, `usage.completion_tokens` and
   `usage.prompt_tokens_details.cached_tokens` as plain integers (the speed learning reads them),
   and a measured 16384-token window.
2. Structured tool call, tool-result follow-up, streamed fragmented call, `finish_reason:
   tool_calls`, no tool run from a partial stream.
3. Thinking after a tool message: on oMLX, `enable_thinking: false` right after a `role: tool`
   message returned zero tokens, which is why `thinking_required_after_tool` makes Harbor send
   "on" there. Check whether llama-server shows the same zero-token result, and that the launch
   default (`--reasoning on`) and per-request `enable_thinking` both behave as on oMLX.
4. `reasoning_content` versus inline `<think>`.
5. The 98-scenario bench (Ask, Day, Brief) and the unsafe-proposal slice for each quant against the
   Mac baseline.
6. Embedding retrieval parity against the MLX vectors on the Smart Search fixtures.
7. Vision accuracy on Harbor's fixtures.
8. 24-hour idle, unload and reload soak: sockets, zombie processes, leaked GPU memory.
9. Identity-check negative tests (squatter socket, wrong uid, replaced binary, wrong start time).
10. Laya calibration, when the port exists.

Results are stored beside the lock file and referenced by the catalogue. If Q4_K_M fails the unsafe
slice it does not ship as the default, and the 8 GB VRAM and 16 GB RAM tiers move up a quant,
which raises the hardware floor.

## By desktop

The engine is a headless child process with no display, portal or compositor dependency. Only the
GPU driver differs by machine, not by desktop. Rows that differ by desktop are about the key store
and battery state.

| Feature | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri, labwc) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Engine on a socket, identity check | works | works | works | works | works |
| Vulkan on NVIDIA, AMD, Intel | works | works | works | works | works |
| CUDA pack (native packages and release archive) | works | works | works | works | works |
| Hardware detection (`/proc`, sysfs, device list) | works | works | works | works | works |
| Downloader, catalogue, GGUF check | works | works | works | works | works |
| Embeddings (CPU) | works | works | works | works | works |
| Vision | works | works | works | works | works |
| Cloud providers, cloud-only mode | works | works | works | works | works |
| Pressure-aware Save memory | works | works | works | works | works |
| Battery hint (UPower) | works | works | works | needs `upower`; otherwise inert | works with a panel or `upower` running; otherwise inert |
| API-key store | GNOME Keyring: works | works when KWallet's Secret Service interface is enabled | needs a provider installed (unverified which) | usually no keyring daemon; encrypted file | Xfce, MATE, Cinnamon often have GNOME Keyring; bare X11 uses the file |
| Laya ONNX classifier | works after export and calibration | same | same | same | same |

On hybrid-graphics laptops, Harbor picks the iGPU or dGPU itself and shows the choice; the
compositor's choice is not consulted.

### By distro

| Family | Vulkan drivers | NVIDIA | Keyring | Caveat |
|---|---|---|---|---|
| Ubuntu, Debian, Mint, Pop!_OS | `mesa-vulkan-drivers` (Recommends of the Harbor package) | `nvidia-driver-5xx`. Pop!_OS has a separate NVIDIA ISO with the driver (the standard ISO adds it with `system76-driver-nvidia`); Mint installs it from Driver Manager, not by default | `gnome-keyring` with GNOME-based sessions | Engine installs under `/usr/lib/harbor/engine`, root-owned |
| Fedora, RHEL 10 family | `mesa-vulkan-drivers` | RPM Fusion or NVIDIA's repository | `gnome-keyring` or KDE's | Harbor builds its own engine in a `manylinux_2_28` container rather than using upstream binaries (untested). RHEL 9, Ubuntu 22.04 and Debian 12 get the service, CLI and cloud mode only in v1, with no local engine. |
| Arch, Manjaro | `vulkan-radeon`, `vulkan-intel` | `nvidia-utils` | user installs a provider | PKGBUILD builds the engine from the same pinned tag |
| openSUSE | `libvulkan_radeon`, `libvulkan_intel` (openSUSE package search lists `libvulkan_radeon` for Tumbleweed; `libvulkan_intel` is confirmed only by a forum post) | NVIDIA G06 repository (unverified) | user installs a provider | Same RPM as Fedora |

Distro-packaged `llama.cpp` (Arch `llama-cpp-vulkan` in `extra`, Debian testing and unstable,
openSUSE) lags upstream by months. The versions seen on 2026-12-03 (Arch b9727, Debian 9721) are
newer than Gemma 4 support (merged April 2026), but they miss the template and tool-call changes
since. Harbor does not depend on it. A "use system llama-server" advanced
option is allowed, and runs through the qualification gate.

Packaging notes that affect the engine:

- **Native deb and rpm:** full GPU access; CUDA pack possible.
- **Release archive:** the engine unpacks under the user's data directory, manifest-verified.
- **Flatpak (after v1, a reduced edition, never the primary format):** the engine is a manifest module built from the pinned source against the
  freedesktop SDK. Mesa Vulkan comes from the runtime's GL extension; NVIDIA needs the
  `org.freedesktop.Platform.GL.nvidia-<driver>` extension matching the host driver. AMD compute
  needs `--device=dri` on Flatpak 1.18 or newer. CUDA inside Flatpak is unproven, so a Flatpak
  ships Vulkan and CPU only and says so: "GPU: Vulkan; faster NVIDIA CUDA is in the .deb and .rpm
  builds". Socket directory: `$XDG_RUNTIME_DIR/app/<app-id>/`. Key store: Secret Service through
  `--talk-name=org.freedesktop.secrets` (the full store), or the Secret portal, which only hands the
  app one secret of its own to encrypt a file with and is not an item store. UPower needs
  `--system-talk-name=org.freedesktop.UPower`.
- **Snap:** unsupported (DESIGN section 9).

## Dropped

| Feature | Why | What the user gets instead |
|---|---|---|
| The user's own oMLX app as the engine | oMLX is MLX and Metal only | Harbor's bundled engine, or any loopback app through `local_provider` |
| Ling, Mellum and LFM2.5 model families | MLX only; no GGUF or llama.cpp qualification exists | The tuned Gemma 4 E4B, or a cloud model |
| Audio input to the Ask model | Not established on llama.cpp for this model, and the design uses a dedicated speech-to-text model | Voice goes through the speech-to-text backend; text reaches the model |
| GPU power caps and the lift route | Apple firmware feature; no unprivileged equivalent on consumer GPUs | Inert; optional smaller context on battery |
| oMLX cache housekeeping (`omlx_cache.py`) | Specific to oMLX's SSD cache layout | llama.cpp's cache is in memory; nothing to clean |
| Harbor-patched oMLX routes and headers, including the kernel guard | They patch oMLX files that do not exist here | HTTP 503 or 507 with the message; encoder routes return 404; Harbor-side admission check; the device self-test stands in for the kernel guard |
| oMLX admin downloader and settings API | Lives in oMLX's admin UI | Harbor's own downloader; profile values become launch flags |
| Code-signing and `libproc` attestation | Darwin APIs | Unix socket, `SO_PEERCRED`, `/proc` checks, hashed install tree |
| macOS version gates | `platform.mac_ver()` is empty on Linux | glibc and backend checks |
| ROCm, SYCL, OpenVINO packs | Vulkan covers AMD and Intel; each needs a vendor runtime and a narrow hardware list | Vulkan |
| Local reranker | Not on the default path; some GGUF conversions of the reranker return near-zero scores | Lexical tool retrieval |
| Rosetta detection (`setup/hardware.py` `translated()`) | Only an Intel Mac build on Apple silicon can be translated | Nothing; Linux hardware detection does not call it |
| Ollama, vLLM, LM Studio, LocalAI, KoboldCpp as the bundled engine | Cannot be pinned and checked by Harbor; some are heavy or not open source | Ollama, LM Studio and others still work as user-run `local_provider` |

## Changes to existing code

These are wrong or unsafe on Linux today. Items already in DESIGN section 10 are marked; the fix
here is the detail.

| File | What happens on Linux today | Fix |
|---|---|---|
| `service/setup/hardware.py` (section 10) | Runs `/usr/sbin/sysctl`; failure is swallowed; RAM reads 0; every model "doesn't fit"; setup looks broken | Linux branch as in How; a failed probe leads to cloud-first, not an error |
| `service/setup/guide.py:169` and `:178`, `service/config/__init__.py:1194`, `service/config/provider_credentials.py:43` (section 10) | `platform.machine() == "x86_64"` means "Intel Mac": says "This Mac can't run Harbor's built-in engine", turns on the cloud-profile upgrade and key-reuse cache. The Rosetta branch at `:169` also tests `x86_64` and calls `hardware.translated()`, which reads `sysctl`, fails and returns False, so Linux falls through to the Intel-Mac branch | Test `sys.platform == "darwin"` first, or use `service/platform/info.py` |
| `service/setup/guide.py` | `OMLX_MIN_MACOS`, `unsupported_macos`, "this Mac" text, oMLX admin URLs | New actions `no_gpu_backend` and `glibc_too_old`; platform wording layer; same JSON schema |
| `service/engine/mode.py` (section 10) | `_compatibility` compares `minimum_macos` with an empty string; any Linux bundle is "unsupported"; mode falls back to `external-omlx`, which means nothing on Linux | Values `bundled`, `external`, `remote-only`. `engine_present()` checks `<engine>/bin/llama-server` and `ENGINE.json` schema 2. `unsupported_reason()` checks `os.confstr("CS_GNU_LIBC_VERSION")` and backends. |
| `service/engine/api.py` (`persist_default`) | Writes `external-omlx` into `~/.moe/config.yaml` on first launch | Skip on Linux |
| `service/config/endpoints.py` | Managed means profile `omlx` on loopback with credential `local_omlx`; `fast`, `router`, `embedding`, `reranker` refuse anything else | Add the Unix-socket `llamacpp` managed endpoint as in How. Keep the refusal for unmanaged endpoints. |
| `service/inference/attributed_transport.py`, `bundled_peer.py`, `local_peer.py` (section 10) | With no authority, `authority_for()` fails closed and every request is refused as "couldn't verify the local AI engine" | `service/inference/linux_peer.py` as in How |
| `service/engine/manager.py` | `libproc` start time, `/bin/ps`, oMLX CLI, oMLX `settings.json` (memory guard, key), `PATH=/usr/bin:/bin:/usr/sbin:/sbin`, scan of `OMLX_Model_Files` folders | `llamacpp.py` launcher; start time from `/proc/<pid>/stat`; key in a 0600 file; opt-in scan of `~/.cache/huggingface`, `~/.ollama/models` and LM Studio's folder, symlinks still refused |
| `service/inference/omlx_client.py`, `providers.py` | oMLX-only routes called from the client (`/v1/models/status`, load, unload, `/api/status`, `/v1/harbor/*`) | Move behind `EngineAdapter`; add the `llamacpp` profile; strip oMLX-only keys |
| `service/engine/downloads.py`, `service/setup/catalog.py`, `service/setup/local_models.py` | Downloads and verification are oMLX admin calls and safetensors-shaped | Downloader and GGUF branch as in How; per-platform catalogue |
| `service/engine/profiles.py` | Seeds oMLX `model_settings.json` and pushes through the admin API | On Linux, emit launch flags from the same catalogue data |
| `service/config/models.yaml` | Role ids are MLX directory names; roles name a base model that setup no longer offers | Linux default roster file with `Gemma-Wisp` and `Qwen3-Embedding-0.6B` ids and the three capability lists. Changed tool descriptions are re-benchmarked (DESIGN section 10, last row). |
| `service/voice.py`, `service/vision.py`, `service/encoders.py` | Capability gate reads oMLX status and checkpoint tensors; sends `X-oMLX-Cache-Store` | Ask the engine for modalities; drop the header; audio goes through speech-to-text |
| `service/memory_saver.py` | `sysctlbyname` pressure call fails and returns UNKNOWN: safe, but Save memory never acts | PSI reader as in How |
| `service/search/embedder.py` | Assumes the oMLX route and its normalisation | Normalise on the client; target identity already versions the cache |
| `service/router/reranker.py` | Unloads the embedder first through an oMLX route | Gate by endpoint capability; off in v1 |
| `service/omlx_cache.py` and its startup and periodic callers | Rewrites oMLX settings; harmless but wrong | Guard with `sys.platform`; do not call on Linux |
| `service/inference/power_tier.py`, `service/mail_memory/runner.py` | `pmset` and `ioreg` | Stay inert on Linux (`capping_engine()` is false); no new calls |
| `service/inference/super_model.py`, `requirements-runtime.txt`, `build-support/requirements-runtime.lock` | `laya-coreml` may not install; if it does not import, Super Model cloud routing never fires | Platform marker, ONNX port, separate Linux lock |
| `service/setup/engines.py` | macOS hints, ports `11434`, `1234`, `8080`, `8767` | Add 9931; Linux hints; manual port entry |
| `service/paths.py`, `service/vault.py` (`engine_dir`), `service/engine/mode.py` (`engine_data_dir`) | Engine state is `~/.moe/engine`, and with the vault on it moves outside the vault (`vault.engine_dir`) because models are large and are not personal data | Keep that rule. With the gocryptfs vault on, models, the engine log and the models-folder setting live under `$XDG_DATA_HOME/harbor/engine`, not in the mount: turning the vault on would otherwise copy 5 to 8 GB of model files into it, and llama.cpp memory-maps the model file, which has not been tried through FUSE. The security page puts engine files in `$XDG_DATA_HOME/harbor` too. With the vault off, `~/.moe/engine/models` stays. Engine sockets, pid file and key file go to `$XDG_RUNTIME_DIR/harbor`; the log to `$XDG_STATE_HOME/harbor`. A models-folder setting can point to another disk. The setting is an explicit path, not a symlink. |
| `service/inference/engine_hold.py` | Left over from the old Ideate engine; nothing sets a hold, so the `check()` calls in `omlx_client.py` never refuse | No Linux work; may be deleted in a shared cleanup. `service/ideate/*` needs no Linux change: it runs on the General role |
| `service/inference/throughput.py` | `_brand()` runs `/usr/sbin/sysctl`, fails, and every machine gets the cautious `unknown` class | Class from the stored self-test result for the chosen device, as in How |
| `service/main.py` | `ensure_omlx`, `_ensure_bundled_engine` and the quit path assume oMLX | Platform dispatch to the Linux launcher; stop all engine processes on quit |
| User-facing strings in setup and engine errors | "Finder", "this Mac", "oMLX menu-bar app" | Wording layer keyed by platform |

## Tests

Layers are the ones in DESIGN section 12.

| Layer | What proves it |
|---|---|
| 1. Shared logic vectors | Not applicable to the engine: the logic here is Python only. The catalogue and fit rules (`fits_memory`, `recommend`, tier selection) are pure functions and get a table-driven test with fixture hardware (the machines in the tier table, plus RAM 0). |
| 2. Service suite on Linux | Each oMLX-specific test is classified once in the manifest as run, skip (Darwin-only, with reason) or port. New tests: `detect_hardware` against recorded `/proc/meminfo`, cgroup and `--list-devices` outputs; mode selection with and without `ENGINE.json`; `x86_64` Linux does not take the Intel Mac branches; payload filter strips every oMLX-only key; catalogue verify rejects a missing, short, extra or wrong-hash file; Range resume after a killed download; download never deletes outside its own files. |
| 3. Fakes for the desktop | `python-dbusmock` for the Secret Service: write and read-back with the origin-bound attributes, locked keyring, no provider (file route). A stub `llama-server` (a small program that serves the same routes on a Unix socket) started by the new Linux process manager, for health, 503 while loading, 507 admission, unload on idle. |
| 4. Shell under compositors | Not applicable. |
| 5. Distro matrix | Install each package in each distro container; `harbor doctor` must print the engine devices; a cloud-mode Ask answers. The engine starts on the CPU plugin where no GPU exists, and falls back from a missing `libvulkan.so.1` without aborting. A glibc proof build covers RHEL 9 family and Debian 12. |
| 6. Engine | CPU run in CI with a tiny model: chat, streamed tool call, thinking off, embeddings with normalisation, `/props` modalities, unload frees the process. Vulkan on the software rasteriser only proves the plugin loads. Identity-check negative tests: squatter socket, wrong uid, replaced binary, wrong start time, wrong mode on the directory. Long SSE stream through `httpx` over the socket. Flag check: the launch command parses against the pinned `--help`. Port of `scripts/engine_smoke.py`. |
| 7. Real hardware | Qualification run (How, last section) on one NVIDIA, one AMD and one Intel iGPU machine, one CPU-only x86-64 machine and one aarch64 machine, per quant; measured tier table; hybrid-graphics laptop selection; CUDA pack next to Vulkan pack; 24-hour soak. Result files are kept next to the lock. |

## Known limits

- An automatic all-layers plan on a separate card is sized from the card's total memory less a
  500 MB reserve, not from what is free when it starts, as before the scaling work. If another
  program has filled the card, that start can fail (the engine's own fitting is off for a planned
  start); Harbor then tries the next step, the split planned beside it, and then the processor.
  Only a plan set in Settings or engine.json is held to the card's free memory.
- The card's free memory is read when its devices are listed. Listed while Harbor's own model is
  on the card, that model's memory counts as taken, so a split or context chosen then can come out
  smaller than the card could hold once that model is unloaded.

## Not yet proven

Open questions that need a real machine:

- Does Gemma 4 tool calling stream cleanly through the pinned `llama-server` with the tuned
  weights? Upstream's function-calling notes do not list Gemma 4. (Upstream issue 22786, "Gemma 4
  tool call returned as content", was closed as the reporter's own mistake: the agent did not send
  a `tools` field. It is not evidence either way.) The same notes show a few Gemma templates only
  through the generic handler; whether a Gemma 4 specific parser exists in the pinned build is not
  established.
- Does llama-server run Gemma 4 with thinking on when a request carries no `enable_thinking`?
  Harbor relies on "omitted means on" (the oMLX profile sets `enable_thinking: True`). The launch
  command sets `--reasoning on` to avoid depending on the template default, and the setting is
  checked against the pinned build's `--help`. Google's model card says thinking is switched on
  with a `<|think|>` token at the start of the system prompt, and gives no default.
- Does the "zero tokens with thinking off right after a tool message" quirk reproduce under
  llama.cpp's template path, and does `enable_thinking: false` behave as on oMLX?
- Does `-c 16384 -np 2 --kv-unified` give each request the full 16384 tokens? The upstream help
  says unified KV is shared across sequences; the per-request limit under it was not found in
  upstream documentation.
- Whether `--list-devices` prints the same free-memory figure on every backend. Only user reports
  of the line format were found.
- Does the tuned model at Q4_K_M pass the unsafe-proposal slice? Under the Mac 4-bit quant it
  already had two to three times more unsafe proposals than the base. If not, the 8 GB VRAM and
  16 GB RAM tiers move to Q5_K_M or Q6_K.
- Real memory numbers for E4B on llama.cpp at 16k and 32k context, projector size and
  per-layer-embedding placement on 6, 8, 12, 16 and 24 GB cards.
- CPU and iGPU decode speed at 16 GB RAM (DDR4, DDR5, aarch64): usable for Brief and Day, or
  cloud-first?
- Which sampling values to ship (0.8 temperature on the Mac, 1.0 published for the base model).
- MTP speculative decoding for E4B with the tuned target on CUDA, Vulkan and CPU. MTP support for
  the E2B and E4B assistants merged on 2026-06-08 (PR 24282). The CUDA crash at slot start
  (issue 24376, build 9584) was closed as fixed by PR 25148, which predates the `b12774` tag, so
  it should not reproduce; that is unchecked on a real machine. Linux ships no multi-token-prediction head at first. Early builds
  also reported zero acceptance with a q8_0 KV cache (unverified).
- The glibc and libstdc++ floor. Inferred from the upstream release runners, not tested. A proof
  build in an old-glibc container is needed.
- CUDA inside Flatpak with the NVIDIA GL extension (only anecdotal failures found).
- Whether the projector from the stock base conversion works with the tuned weights, or one must
  be generated from the merged checkpoint.
- Audio input through the engine: not used by this design. If it is ever reconsidered, word error
  rate, 30-second clips and latency are unmeasured, and one source calls it "highly experimental".
- Reranker GGUFs: near-zero scores reported on some conversions; mainline support is described
  inconsistently. Only matters if the reranker is revived.
- Router mode: the reported race that lets `--models-max` be exceeded under concurrent requests
  (issue 20137, build b8189) was closed on 2026-05-15 by the stale-issue bot, not by a fix, so
  it should be treated as open. If it is fixed, one process could replace three.
- The CUDA pack and the Vulkan pack in one directory: both plugins load from the executable's
  directory, and whether a CUDA plugin that fails to load (old driver) leaves Vulkan working is
  untested.
- Mapping a 5 to 8 GB GGUF through a gocryptfs mount (only relevant if the models folder is put
  inside the vault, which this page avoids).
- Whether the `$XDG_STATE_HOME/harbor/run` fallback path stays under the 107-byte Unix socket limit
  on real home directories.
- Whether the original Laya PyTorch weights and head code are available, what architecture they
  have, whether it exports cleanly to ONNX, and the int8 calibration of the 0.05 risk ceiling.
- Hosting, publish workflow and licence file for the tuned GGUF repository.
- Which Secret Service provider, if any, COSMIC and tiling sessions have by default, and whether
  the Secret portal is a better single mechanism for a Flatpak.
- Whether Snap strict confinement can work at all (treated as unsupported).
- Intel integrated graphics correctness and speed against CPU for the real model, per generation
  (DESIGN section 14; the figures in DESIGN's hardware table were not part of this page's sources).

Claims in this page whose evidence was a search result snippet or memory, not a fetched source.
They are stated plainly above and are unverified:

- That `httpx.AsyncHTTPTransport(uds=...)` handles long streams (the parameter exists; stream
  behaviour is untested).
- RHEL 9 glibc 2.34 and Debian 12's older libstdc++ keep the upstream binaries from loading
  (memory; the runner versions themselves were fetched).
- Default availability of `/proc/pressure/memory` on current distro kernels (the file format is in
  the kernel documentation; whether it is compiled in and enabled is not); XDG default paths
  (memory, freedesktop documentation not fetched).
- CUDA driver minimums for 13.x: the release notes name only branches (R580, R590, R620).
- Vulkan ahead of ROCm for llama.cpp token generation (search snippet of a 2026 benchmark).
- NVIDIA Flatpak GL extensions being built per driver version, and CUDA `cuInit` failures inside
  Flatpak (search snippet).
- The `--mmproj` conversion command (`convert_hf_to_gguf.py --mmproj`) was not run or fetched.
- Gemma 4 context size: 128K for E2B and E4B (snippet).
- llama-server not supporting `--embd-normalize`, hence client-side normalisation (snippet).
- Sleep mode freeing the model and KV cache but router sleep keeping some GPU memory (PR 18228,
  "server: add auto-sleep after N seconds of idle", is merged; the memory behaviour is from a
  snippet).
- Qwen3-Reranker near-zero score reports (snippet).
- KWallet's Secret Service interface needing a user activation file; KDE's move to Secret Service;
  `SecretStorage` as the Python binding (snippets).
- `onnxruntime` manylinux wheels for x86-64 and aarch64; no Core ML to ONNX converter (snippets).
- vLLM platform support, LocalAI and KoboldCpp licences, LM Studio's headless daemon (snippets;
  these only support the "not chosen" reasons).
- Distro package names for Vulkan drivers, NVIDIA and keyrings (memory). Arch `llama-cpp-vulkan`
  in `extra` and openSUSE `libvulkan_radeon` were seen in package search results; the rest were
  not looked up.
- Harbor's own Mac bench figures quoted in the qualification section come from the project's
  records, not from a file cited here.

## Sources

Fetched and confirmed:

- llama.cpp release `b12774` assets: https://github.com/ggml-org/llama.cpp/releases/tag/b12774
- llama.cpp "latest" release carries only `nightly-tag.txt`: https://api.github.com/repos/ggml-org/llama.cpp/releases/latest
- llama-server README (flags, endpoints, default port, `.sock` host, router mode):
  https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/tools/server/README.md
- Function calling notes (Gemma 4 not listed, KV quantisation warning):
  https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/docs/function-calling.md
- Release workflow (runners, build flags):
  https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/.github/workflows/release.yml
- Build documentation (`GGML_BACKEND_DL`, `--list-devices`):
  https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/docs/build.md
- Multimodal documentation (`--mmproj`, `--no-mmproj-offload`):
  https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/docs/multimodal.md
- Issue 22786, closed as a reporter error (no `tools` field sent): https://github.com/ggml-org/llama.cpp/issues/22786
- Issue 24376 (MTP drafter crash), closed as fixed by PR 25148: https://github.com/ggml-org/llama.cpp/issues/24376
- Issue 20137 (router `--models-max` race), closed as stale: https://github.com/ggml-org/llama.cpp/issues/20137
- PR 21309, Gemma 4 support (vision, no audio), merged 2026-04-02: https://github.com/ggml-org/llama.cpp/pull/21309
- Backend plugin search paths (executable directory and current directory only):
  https://raw.githubusercontent.com/ggml-org/llama.cpp/HEAD/ggml/src/ggml-backend-reg.cpp
- Newest tags on 2026-12-03 (b12974): https://api.github.com/repos/ggml-org/llama.cpp/releases
- CUDA minimum drivers: https://docs.nvidia.com/cuda/cuda-toolkit-release-notes/index.html
- httpx `uds` parameter: https://raw.githubusercontent.com/encode/httpx/master/httpx/_transports/default.py
- Pressure stall information format: https://docs.kernel.org/accounting/psi.html
- Secret portal (one per-app secret, not a store): https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Secret.html
- Flatpak 1.18 and `/dev/kfd` through `--device=dri`: reported by several news sites in June 2026; the release page itself was not found.
- Gemma 4 MTP assistants and flags: https://github.com/ggml-org/llama.cpp/pull/24282
- E4B GGUF sizes and sampling: https://huggingface.co/unsloth/gemma-4-E4B-it-GGUF and
  https://huggingface.co/ggml-org/gemma-4-E4B-it-GGUF
- QAT checkpoint: https://unsloth.ai/docs/models/gemma-4/qat
- Gemma 4 12B: https://developers.googleblog.com/gemma-4-12b-the-developer-guide/
- Qwen3 embedding GGUF: https://huggingface.co/Qwen/Qwen3-Embedding-0.6B-GGUF
- Qwen3 reranker GGUF: https://huggingface.co/ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF
- Unix sockets and `SO_PEERCRED`: https://man7.org/linux/man-pages/man7/unix.7.html
- Flatpak sandbox permissions: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- ROCm in a Flatpak needing a plugin: https://github.com/Jeffser/Alpaca/issues/139
- MLX on Linux install options: https://ml-explore.github.io/mlx/build/html/install.html
- Ollama on Linux: https://docs.ollama.com/linux

Repository files read for the macOS description: `service/engine/mode.py`,
`service/engine/downloads.py`, `service/inference/qualify.py`,
`service/config/provider_credentials.py`, `docs/REMOTE_INFERENCE.md`,
`docs/training/r1/brev/README.md`, `docs/BROWSER_ASSISTANT_IMPLEMENTATION_PLAN.md`.
