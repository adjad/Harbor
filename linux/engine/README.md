# Harbor's engine on Linux

Harbor runs llama.cpp's `llama-server`, pinned in [engine.lock.json](../engine.lock.json). The
service owns it (`service/engine/linux/`). Nobody has to know what a model or a device is: Harbor
picks both, and every choice has a next step down.

## What happens

1. **Look.** The engine lists the graphics devices. Software renderers are ignored.
2. **Test.** A 19 MB model answers a fixed prompt on each device. A driver that crashes or writes
   nonsense is not used again until a driver or the engine changes.
3. **Measure.** The real model reads a page and answers from it. The fastest device with a right
   answer wins. Results are kept in `engine/linux.json` in Harbor's data folder, and time limits
   come from them. A question stops a measurement at once.
4. **Run.** The first question starts the engine. If a start fails, the next way is tried: the
   smaller model on the card, shared between card and processor, then the processor alone.
   Nothing starts without the memory for it. A smaller model stands in, or Harbor says how much
   is missing and asks you to close some programs.
5. **Rest.** One chat model at most is loaded. It goes after 30 minutes unused, after 5 when memory
   is short, and within seconds when the computer is very short of it. Reading Harbor's instructions
   again takes up to a minute on a processor, so it doesn't go sooner.

## Which model

| Computer | Model |
|---|---|
| Separate card, 6 GB or more | Gemma 4 E4B on the card |
| Separate card, 2 to 4 GB | Gemma 4 E2B, on the card or shared with the processor |
| Built-in graphics or processor, about 20 GB of memory or more | E2B; E4B once measured fast enough |
| Built-in graphics or processor, 8 to 16 GB of memory | E2B |
| Less, and no suitable card | None. Harbor offers a cloud provider. |

NVIDIA cards work through Vulkan. An engine made for them (825 MB) is offered only with an NVIDIA
driver of 570.26 or newer, and used only if it measures faster.

## Privacy

The engine listens on a Unix socket in a folder only you can open. No network port is opened. Its
key is in a file only you can read, never on a command line. Before sending a word, Harbor checks
with the kernel that the other end is the engine it started.

## Measure a real computer

Hosted checks have no graphics card. They prove that the Vulkan engine loads and answers correctly
on a software renderer, and nothing about speed or real drivers. On a computer with a card:

```sh
HARBOR_ROOT=/path/to/harbor linux/engine/measure.sh --models all --json report.json
```

It tests every device with the real models, prints speeds, memory use and tool calls, and says what
Harbor would choose. It changes no setting and reports no names or paths.

### To send the result back

On a computer where Harbor is installed and has downloaded its model, quit Harbor, then run this one
command. It downloads nothing and sends nothing, tests the models Harbor already has on every
graphics device and the processor, and ends with a block to copy and paste back:

```sh
cd "$(dirname "$(readlink -f "$(command -v harbor)")")/../lib/harbor/backend" && PYTHONPATH=../site-packages ../python/bin/python3 -B -m service.engine.linux.report --paste
```

It takes a few minutes. It refuses to start while Harbor's own engine is running. The block holds
the processor, memory, graphics devices and driver, the speeds and what Harbor would choose; the
home folder is shown as `~`.

### What the models really take

Harbor's memory figures (`service/engine/linux/choose.py`) are worked out from file sizes, not
measured. This measures them on the processor, with the 16k context full:

```sh
HARBOR_ROOT=/path/to/harbor linux/engine/measure.sh --memory --json memory.json
```

It downloads up to 9.5 GB and can take an hour. Close Harbor first. For each model it prints what Harbor
counts on and what the engine took.

## Before changing the engine or a model

`qualify.py` downloads a pinned model with Harbor's own code and checks that it can drive Harbor on
the pinned engine: the real context, tool calls, thinking off, pictures and search. Run it for each
model whenever `linux/engine.lock.json` changes. It uses the folder in `HARBOR_HOME`, never yours.
