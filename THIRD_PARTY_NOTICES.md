# Third-party notices

Harbor's own code is Copyright 2026 Adi Jain and is licensed under the
[Apache License 2.0](LICENSE). Harbor also includes software made by others, downloads AI models
made by others, and uses data from public web services. Each keeps its own licence or terms. This
file lists them.

The lists below describe the Mac app built from this repository at the versions pinned in
`build-support/`. The notices inside a built app are generated from what actually ships, and they
win if the two ever differ:

- `Harbor.app/Contents/Resources/Licenses/` holds Harbor's `LICENSE`, `NOTICE` and this file,
  `SERVICE-RUNTIME-NOTICES.md` (the Python runtime and every package in Harbor's service, by name,
  version and licence), uv's two licence texts in `uv/`, and in `python/` the licences of the
  libraries linked into the bundled CPython (OpenSSL 3, libffi, SQLite, XZ, bzip2, zlib, Expat,
  mpdecimal, ncurses, libedit, libuuid and Tcl/Tk).
- `Harbor.app/Contents/Resources/Documentation/THIRD-PARTY-NOTICES.md` lists the bundled engine and
  every package in it, with each package's licence files in `Documentation/licenses/`.
- Each Python package in Harbor's own service keeps its licence files in its `*.dist-info` folder in
  `Harbor.app/Contents/Resources/backend/.venv/lib/python3.13/site-packages/`.

A licence marked **unconfirmed** is what the project's page or package metadata says, but the
authors have not found a licence file to confirm it.

## The bundled engine (oMLX)

Harbor includes a private copy of the **oMLX** inference engine so it can run models without a
separate install.

- oMLX 0.8.7, <https://github.com/jundot/omlx>, Apache-2.0. Pinned to tag `v0.8.7`, release asset
  `oMLX-0.8.7-macos26-27.dmg` (SHA-256
  `61cf3c0fceaf49dd9e0c212b01eec222296379a932f7f8014a0f96d7fa3d6131`), recorded in
  `build-support/engine-source.json`.
- Harbor removes optional packages it does not use and adds a small overlay. The overlay's source is
  in [build-support/engine_guard/](build-support/engine_guard/); modified engine files stay readable
  in the app.
- CPython 3.11 interpreter inside the engine: PSF-2.0.
- oMLX's DeepSeek V4.1, MiniCPM5 MoE and ERNIE 5.5 patches: MIT.
- oMLX adapts code from FITQ (<https://github.com/Morrowmake/fitq>, Copyright 2026 Morrowmake, Apache-2.0); its
  [NOTICE](build-support/engine-licenses/oMLX-NOTICE.txt) ships in the app.
- The engine's admin dashboard ships JavaScript libraries and fonts unmodified, each with its own
  licence header: Alpine.js, GridStack, highlight.js, KaTeX, Lucide, marked, DOMPurify, and the
  Inter and Noto Sans fonts.

### Packages in the engine under copyleft licences

These ship unmodified. Pure-Python packages ship as readable source in
`Contents/Resources/engine/sp/`, so you can replace them with another copy of the same package.

| Package | Version | Licence | Source |
| --- | --- | --- | --- |
| mlx-embeddings | 0.1.0 | GPL-3.0 | <https://github.com/Blaizzy/mlx-embeddings> |
| pycountry | 26.2.16 | LGPL-2.1 | <https://github.com/pycountry/pycountry> |
| soxr (python-soxr, compiled) | 1.2.0 | LGPL-2.1 or later | <https://github.com/dofuuz/python-soxr> |
| zeroconf | 0.148.0 | LGPL-2.1 or later | <https://github.com/python-zeroconf/python-zeroconf> |
| certifi | 2026.11.20 | MPL-2.0 | <https://github.com/certifi/python-certifi> |
| tqdm | 4.70.2 | MPL-2.0 and MIT | <https://github.com/tqdm/tqdm> |

mlx-embeddings runs only inside the engine process, which Harbor talks to over a local HTTP
connection on the Mac. **Getting the source:** the source for each version above is published by
its project at the address listed. If you cannot get it there, open an issue at
<https://github.com/adjad/Harbor/issues/new/choose> and Adi Jain will provide it.

The engine's other packages are under permissive licences (MIT, BSD, Apache-2.0, ISC, PSF and
similar). The app's own notice lists all of them by name, version and licence.

## Harbor's service (Python)

**Python:** CPython 3.13.14 from python-build-standalone (release 20260728), PSF-2.0. Its licence
file ships at `Contents/Resources/backend/.venv/lib/python3.13/LICENSE.txt`. The licences of the
libraries CPython builds in (such as OpenSSL, SQLite, zlib and libffi) ship in
`Contents/Resources/Licenses/python/`, copied unchanged from `build-support/python-licenses`.

**uv and uvx** 0.12.23 (Astral), MIT OR Apache-2.0, pinned in `build-support/uv_tool.py`. Used to
fetch and run the Google tools helper.

**Packages** (from `build-support/requirements-runtime.lock`):

| Package | Version | Licence |
| --- | --- | --- |
| annotated-doc | 0.0.5 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.15.1 | MIT |
| attrs | 26.1.0 | MIT |
| cattrs | 26.2.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| click | 8.5.0 | BSD-3-Clause |
| coremltools | 9.0 | BSD-3-Clause |
| et-xmlfile | 2.0.0 | MIT |
| fastapi | 0.138.1 | MIT |
| filelock | 4.3.3 | MIT |
| fsspec | 2026.9.0 | BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| hf-xet | 1.6.0 | Apache-2.0 |
| httpcore | 1.0.9 | BSD-3-Clause |
| httptools | 0.8.0 | MIT |
| httpx | 0.28.1 | BSD-3-Clause |
| huggingface-hub | 1.32.0 | Apache-2.0 |
| idna | 3.19 | BSD-3-Clause |
| laya-coreml | 0.1.0 | Apache-2.0 |
| lxml | 6.1.3 | BSD-3-Clause |
| mpmath | 1.3.0 | BSD-3-Clause |
| numpy | 2.1.3 | BSD-3-Clause, with bundled parts under their own licences (see its licence file) |
| openpyxl | 3.1.5 | MIT |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause |
| pillow | 13.0.0 | MIT-CMU |
| protobuf | 7.36.2 | BSD-3-Clause |
| pyaml | 26.7.0 | WTFPL |
| pydantic | 2.13.4 | MIT |
| pydantic-core | 2.46.4 | MIT |
| pypdf | 6.21.4 | BSD-3-Clause |
| python-docx | 1.2.0 | MIT |
| python-dotenv | 1.2.3 | BSD-3-Clause |
| python-pptx | 1.0.2 | MIT |
| PyYAML | 6.0.3 | MIT |
| safetensors | 0.8.0 | Apache-2.0 |
| starlette | 1.6.0 | BSD-3-Clause |
| sympy | 1.14.0 | BSD-3-Clause |
| tokenizers | 0.23.2 | Apache-2.0 (unconfirmed: the package ships no licence file) |
| tqdm | 4.70.1 | MPL-2.0 AND MIT |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.4 | MIT |
| uvicorn | 0.49.0 | BSD-3-Clause |
| uvloop | 0.22.1 | MIT OR Apache-2.0 |
| watchfiles | 1.2.0 | MIT |
| websockets | 17.1 | BSD-3-Clause |
| xlsxwriter | 3.2.9 | BSD-2-Clause |

The service environment also contains pip (MIT), which Harbor does not run.

**Downloaded on first use, not bundled:** when you connect Google, Harbor uses uvx to download
`workspace-mcp` 2.2.0 and its dependencies from PyPI (and, if needed, a Python 3.12 runtime from
python-build-standalone). Those packages come from their publishers under their own licences.

## The Mac app (Swift)

The Mac app uses no third-party Swift packages. It uses Apple's system frameworks.

## Harbor for iPhone (unreleased)

The iPhone app links these Swift packages. The list and the licence texts match
`ios/App/Acknowledgements.json`, which the app shows in Settings › About › Acknowledgements and
which `ios/scripts/generate_acknowledgements.py` builds from the pinned versions in
`ios/Packages/HarborLing/Package.resolved`.

| Package | Version | Licence |
| --- | --- | --- |
| EventSource (<https://github.com/mattt/EventSource>) | 1.5.1 | MIT |
| MLX Swift (<https://github.com/ml-explore/mlx-swift>) | 0.32.3 | MIT, with bundled third-party code under its own licences |
| MLX Swift LM (<https://github.com/ml-explore/mlx-swift-lm>) | 3.32.3 | MIT |
| Swift Collections (<https://github.com/apple/swift-collections>) | 1.7.3 | Apache-2.0 with Runtime Library Exception |
| Swift Crypto (<https://github.com/apple/swift-crypto>) | 4.5.2 | Apache-2.0 |
| Swift Hugging Face (<https://github.com/huggingface/swift-huggingface>) | 1.0.0 | Apache-2.0 |
| Swift Jinja (<https://github.com/huggingface/swift-jinja>) | 2.5.2 | Apache-2.0 |
| Swift Numerics (<https://github.com/apple/swift-numerics>) | 1.1.1 | Apache-2.0 with Runtime Library Exception |
| Swift Transformers (<https://github.com/huggingface/swift-transformers>) | 1.3.5 | Apache-2.0 |
| yyjson (<https://github.com/ibireme/yyjson>) | 0.12.0 | MIT |

Packages that the resolver pins but the app does not link, such as swift-syntax (used only while
building), are not listed.

**Ported code.** `ios/Packages/HarborLing/Sources/HarborLing/BailingHybrid.swift` is a Swift port of
the `bailing_hybrid` model module that oMLX ships (vendored from a fork of mlx-lm,
<https://github.com/ml-explore/mlx-lm>). That module carries this notice:

```text
Copyright © 2026 Apple Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Harbor for Linux (unreleased)

The Linux package includes **llama.cpp** release `b12977` (MIT, <https://github.com/ggml-org/llama.cpp>),
CPython from python-build-standalone (PSF-2.0) and the service's Python packages pinned in
`build-support/requirements-linux-runtime.lock` (each package's dist-info folder is kept, with the
licence files its wheel carries; certifi is MPL-2.0). `harbor setup` downloads the Gemma 4 E2B model below. The package's own notice ships as
`share/doc/harbor/THIRD-PARTY-NOTICES.md`; the same folder also carries `llama.cpp/LICENSE`
and `python-licenses/`. Of llama.cpp only its server and the
libraries that loads are in the package. Built into those are cpp-httplib (MIT, copyright yhirose), JSON for
Modern C++ (MIT, copyright Niels Lohmann), rotate-bits (MIT, copyright William Casarin), llamafile's matrix
code (MIT, copyright Mozilla Foundation) and YaRN (MIT, copyright Jeffrey Quesnelle and Bowen Peng). Their
licences are kept unchanged in `linux/packaging/llama.cpp-licenses/` and ship in the package's `llama.cpp/`,
with their texts in its notices.

**Python on Linux:** CPython 3.13.18 from python-build-standalone (release 20261201). Its own
licence ships inside the interpreter (`lib/harbor/python/lib/python3.13/LICENSE.txt`) and in full
in the package's notices. The licences of the libraries built into it ship in `python-licenses/`,
copied unchanged from `linux/packaging/python-licenses/`. Those 17 texts were taken from
`python/licenses/` in that release's `pgo+lto-full` archives for x86_64 and aarch64, which hold
the same texts, and each is pinned by SHA-256 in `linux/packaging/build_tarball.py`. They are the
files that build's `PYTHON.json` names: Berkeley DB, bzip2, Expat, libX11, libXau, libxcb, libedit,
libffi, XZ Utils (liblzma), libuuid, mpdecimal, ncurses, OpenSSL 3, SQLite, Tcl/Tk, zlib and
zlib-ng. A different Python version or release in `linux/engine.lock.json` stops the build until
the texts are taken again. `linux/packaging/check_python_licences.py` checks those archives, the
files they name and the source addresses below against these records again; it runs weekly and
when a record changes.

Berkeley DB 6.0.19 (built into CPython's `_dbm` module, which Harbor's own code does not import)
is under the Sleepycat licence. It asks that a copy come with information on how to get the
complete source of Berkeley DB and of the software that uses it, so the package's notices give
the address of each: Berkeley DB 6.0.19
(<https://ftp.osuosl.org/pub/blfs/conglomeration/db/db-6.0.19.tar.gz>), CPython 3.13.18
(<https://www.python.org/ftp/python/3.13.18/Python-3.13.18.tar.xz>), python-build-standalone
(<https://github.com/astral-sh/python-build-standalone/tree/20261201>) and Harbor
(<https://github.com/adjad/Harbor>, at the commit the package was built from).

## AI models

Harbor does not include model weights in its download. It downloads them from Hugging Face when
you choose a model, and each model comes under its own licence. Using a model means following that
licence.

| Model (Hugging Face id) | Used for | Licence |
| --- | --- | --- |
| `Neo-Arid/Gemma-Wisp`, shown as **Gemma Harbor** | Harbor's default model on Macs with 16 GB or more | Apache-2.0 per its model page; a fine-tune of Google's `google/gemma-4-E4B-it` (Apache-2.0). Licence file on the model page: unconfirmed. How it was trained: [docs/training/AB2013.md](docs/training/AB2013.md) |
| `Jundot/gemma-4-E4B-it-oQ4e-mtp` | Gemma 4 E4B, an alternative on 16 GB Macs | Quantized from Google's Gemma 4 E4B (Apache-2.0). The quantized copy's own licence: unconfirmed |
| `Jundot/gemma-4-E2B-it-oQ4e-mtp` | Gemma 4 E2B on 8 GB Macs and on iPhone (unreleased) | Quantized from Google's Gemma 4 E2B (Apache-2.0). The quantized copy's own licence: unconfirmed |
| `google/gemma-4-E2B-it-qat-q4_0-gguf` | Linux build (unreleased) | Apache-2.0 |
| `mlx-works/Ling-3.0-tiny-oQ6e`, `mlx-works/Ling-3.0-tiny-oQ4e` | Ling on iPhone, and as an option on the Mac | Converted from inclusionAI's Ling models. Licence: unconfirmed (no licence stated on the converted copies) |
| `Neo-Arid/Mellum2.1-12B-A2.5B-Thinking-Wisp-R1-merged-oQ4e` | An optional coding model | Apache-2.0 per its model page; a fine-tune of JetBrains' Mellum. Base model licence: unconfirmed |
| `mlx-community/Qwen3-Embedding-0.6B-4bit-DWQ` | Smart Search | Converted from Qwen's Qwen3-Embedding-0.6B (Apache-2.0). The converted copy's own licence: unconfirmed |

Gemma is a trademark of Google LLC. "Gemma Harbor" is a model fine-tuned by the Harbor project from
Gemma 4; it is not made or endorsed by Google.

Models you add yourself, and models run by a local app (Ollama, LM Studio, oMLX) or a cloud
provider you connect, come under their own licences and terms.

## Data from web services

When a request needs it, Harbor shows data from public services. Their data keeps its own licence:

- **Open-Meteo** (weather, air quality, place search): data licensed under
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Weather data by Open-Meteo.com.
- **OpenStreetMap** (Nominatim, Overpass, OSRM: places and routes): © OpenStreetMap contributors,
  available under the [Open Database License](https://www.openstreetmap.org/copyright).
- **Wikipedia**: text available under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); Harbor links to the article it
  used.
- **US National Weather Service** (api.weather.gov): US government data.
- **wttr.in**, **DuckDuckGo**, **Google News**, **Yahoo Finance**, **OpenAlex**, **CoinGecko** and
  the **Internet Archive**: used under each service's own terms. Harbor shows their results for
  your own use and links to the source.

## Skills adapted from other projects

- `service/skills/bundled/idea-refine` and `service/skills/bundled/interview-me` are adapted from
  Addy Osmani's `agent-skills` project (<https://github.com/addyosmani/agent-skills>), MIT License,
  Copyright (c) 2025 Addy Osmani. The notice is kept in each skill's file.
- `service/skills/bundled/humanizer` declares the MIT License. Its origin is not recorded:
  unconfirmed.

## Reporting a problem with this file

If something here is wrong or missing, open an issue at
<https://github.com/adjad/Harbor/issues/new/choose>.
