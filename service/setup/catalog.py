"""Recommended and optional model choices, with separate memory and test status.

Being the configured default does not qualify a model's tool calling. Local
builds without a verified public repository remain discoverable, not downloadable.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CatalogModel:
    id: str                 # the id oMLX serves (its directory name)
    label: str
    quant: str
    size_gb: float | None   # None when there is no measured download to quote
    min_ram_gb: int         # smallest Mac it is reasonable on
    repo: str | None        # Hugging Face repo, or None when nothing is published
    note: str
    tested: bool = False
    # Per-model settings Harbor seeds into the bundled engine's model_settings.json
    # (see service/engine/profiles.py). Harbor omits sampling from its requests, so
    # these are what the model actually runs with. Empty: the engine's defaults.
    engine_profile: dict = field(default_factory=dict, compare=False, hash=False)
    # (file name, sha256, bytes) a download must match before Harbor uses it. The engine's
    # downloader takes no revision, so a changed file on the Hub is caught here instead.
    pinned_files: tuple = field(default=(), compare=False, hash=False)


# The repo's name is the model id on purpose: the engine downloads into
# models/<owner>/<name> and serves it under <name>, which roles must match.
MELLUM_R1_FILES = (   # sha256 and bytes of Neo-Arid/Mellum2.1-12B-A2.5B-Thinking-Wisp-R1-merged-oQ4e @ 9a1ba797 (the repo's only upload, 2026-10-19)
    ("chat_template.jinja", "4593a34d52f3364ac13ce57f4bea5688924e8942da6df8201e411db17e729f48", 4849),
    ("config.json", "55071048b2fcd4b4bda0e5cd98bf6e709c54356129ff623f27fb7b2cd8168176", 9873),
    ("generation_config.json", "a9dc104ca398a2ef376d3f2fbb03037d99950ddb2db0cd041b98398cf1fc8d7c", 111),
    ("model-00001-of-00002.safetensors", "9a99cdeb0aaba0cbf6eb1b2e90a25430c0d7a365fbe49c0771d18d230941cc45", 5063254838),
    ("model-00002-of-00002.safetensors", "f5a36e9d920898968ccfebdc44cb7a50beea5a501adfc605345e9d294d2758fa", 2080909567),
    ("model.safetensors.index.json", "1a95150a77f5bca924885515970f959dcb77893953d70748bebfca4e8aa61d69", 62500),
    ("oq_imatrix_report.json", "b5eb4405e6f69d3b3aae71b56c3242105a3ec3d1307187910aae8c0befbecd16", 11614),
    ("special_tokens_map.json", "20e1ead0b0986b55989aa8116bafe63efcbae0daf8ed047970cd28b36aada4d9", 1185),
    ("tokenizer.json", "58548a346eb073e5132bf7d8ad17dc6971bca36ade378ca4d2bfbc49bf60da2a", 7091587),
    ("tokenizer_config.json", "e2950960d2a3040a1938e6357c8c3628d531133c464286a7869b2e0504fcc59e", 7033),
)

MELLUM_R1_Q4 = CatalogModel(
    "Mellum2.1-12B-A2.5B-Thinking-Wisp-R1-merged-oQ4e",
    "Mellum 2.1 Harbor R1", "merged oQ4e", 7.14, 24,
    "Neo-Arid/Mellum2.1-12B-A2.5B-Thinking-Wisp-R1-merged-oQ4e",
    "Optional Harbor fine-tune. Model validation is pending.", tested=False,
    pinned_files=MELLUM_R1_FILES)


# Base Gemma 4 E4B with its multi-token-prediction head (oQ4e mixed 4-bit). Since
# 0.5.0 it is KEPT, not offered (user decision 2026-11-12: "do not keep the base gemma
# as a fallback"): a Mac that already has it keeps its profile, lists and label, and
# the code roles in models.yaml still name it (see the note there), but setup never
# ranks, recommends or downloads it. Thinking must stay ON in its profile:
# with enable_thinking false it returns zero tokens on the step after a tool
# result, so every tool-using answer came back empty (measured 2026-10-24).
# Sampling: the model card's top_p/top_k, with temperature lowered from its 1.0
# to 0.8 (user decision, 2026-10-25).
GEMMA_E4B_MTP = CatalogModel(
    "gemma-4-E4B-it-oQ4e-mtp", "Gemma 4 E4B", "4-bit (oQ4e) + MTP", 5.5, 16,
    "Jundot/gemma-4-E4B-it-oQ4e-mtp",
    "The original Gemma, before Harbor's tuning. Harbor keeps it working on Macs that have it, "
    "but no longer offers it.", tested=True,
    engine_profile={
        "temperature": 0.8, "top_p": 0.95, "top_k": 64,
        "enable_thinking": True,
        "mtp_enabled": True, "mtp_adaptive_max_depth": 4,
        "max_context_window": 32000,
        # Harbor never turns this on (user decision, 2026-12-16): it lets a model folder run
        # its own Python, and Gemma ships none. Said outright, not left out: seed() keeps
        # keys a profile doesn't name, so installs seeded with True would have kept it.
        # Seeding happens once per profile, but every start of Harbor's engine also turns it
        # back off for every model (engine/profiles.turn_off_remote_code), so the admin page
        # cannot leave it on.
        "trust_remote_code": False,
        # No gpu_power_limit_w here, ever: a model-level cap throttles the
        # whole Mac's GPU on every request, replies included. Harbor caps only
        # background requests, per request (service/inference/power_tier.py).
    })


# The default model (0.2.5 / 0.5.0): base Gemma 4 E4B with Harbor's Ask LoRA r5 (step 1800)
# merged in, quantized with base's recipe (oQ4e, group 64) and base's own MTP head
# copied unchanged. Same template, so the same thinking rules and engine profile.
# Published as Neo-Arid/Gemma-Wisp. The engine serves a download under the repo's name,
# so the id is "Gemma-Wisp"; the developer's own Mac has the same weights under the
# pre-release folder name in GEMMA_E4B_HARBOR_PRERELEASE.
GEMMA_WISP_FILES = (   # sha256 and bytes of Neo-Arid/Gemma-Wisp (HF upload manifest)
    ("chat_template.jinja", "0a2c8073c878ab1da004bee933a998606537bbb62016310352c7285c3f01c5b5", 18569),
    ("config.json", "295c29be6170fd93bc50309ff2b27f6a6dce6020be5f69dcb2b061dfcb77b800", 35165),
    ("generation_config.json", "d4226bbe3117d2d253ba4609720ba82c6c4ce4627a9a6ae05387c78983ac03de", 208),
    ("model-00001-of-00002.safetensors", "b22e7af393e6d0ecfcf210e94d4b1b29ee34c65213ece4410bd7e515815664f7", 5001242218),
    ("model-00002-of-00002.safetensors", "27ec7843f33fab7d8c40d9c4d145ab374fdc5cf0ddf02c1d9f1a2eee6f4d2a07", 425560497),
    ("model-mtp.safetensors", "deb34acb448ba75d2087bcf76dda343cdcf77c2bfcb1eba79c21561dd5956c6c", 159139040),
    ("model.safetensors.index.json", "36f9da8215f08eb926109f0f8e4ce360101552e21c9b4cf4254fad7144d9ca2a", 275856),
    ("processor_config.json", "32bdf45d2ad4cc29a0822ddd157a182de76644f0419a6228d151495256e9813c", 1689),
    ("tokenizer.json", "cc8d3a0ce36466ccc1278bf987df5f71db1719b9ca6b4118264f45cb627bfe0f", 32169626),
    ("tokenizer_config.json", "9f4fec4b1dc6ecddf8f4a92e9caea5971c0e67d81309f3f9066a2bee8c362633", 3082),
)
GEMMA_HARBOR_FILES = GEMMA_WISP_FILES


GEMMA_E4B_HARBOR = CatalogModel(
    "Gemma-Wisp", "Gemma Harbor", "4-bit (oQ4e) + MTP", 5.6, 16,
    "Neo-Arid/Gemma-Wisp",
    "Harbor's model. More accurate on Harbor's tool tests than the original Gemma, but it "
    "proposes more actions you'll want to decline.", tested=True,
    engine_profile=dict(GEMMA_E4B_MTP.engine_profile), pinned_files=GEMMA_WISP_FILES)


# 0.2.4 model: base Gemma 4 E4B with Harbor v9 full BF16 SFT quantized to 4-bit MLX.
# Kept in KEPT_MODELS so Macs that already downloaded Gemma-Harbor-v9 keep working without
# losing their profile, label, or disk check, while new installs and upgrades get Gemma-Wisp.
GEMMA_HARBOR_V9_FILES = (   # sha256 and bytes of Neo-Arid/Gemma-Harbor-v9 (0.2.4 model)
    ("chat_template.jinja", "0a2c8073c878ab1da004bee933a998606537bbb62016310352c7285c3f01c5b5", 18569),
    ("config.json", "e409a98b03a8120bdf11c8a9b3ce07362d029617905422267cd176186939cd18", 7963),
    ("generation_config.json", "deaebec6b4d378a6c8cca19045d3f72d4086a13afeab13d9e4a469c0807ba0d9", 204),
    ("model-mtp.safetensors", "deb34acb448ba75d2087bcf76dda343cdcf77c2bfcb1eba79c21561dd5956c6c", 159139040),
    ("model.safetensors", "2484772b09de25b95a65e46860b6bbce7ecdd1ae72ef674a0c25c321c208c642", 5155278800),
    ("model.safetensors.index.json", "16603c6f720569db380a56d899ce5dbc66b1ec6cbc0c946c84681d4d2b42605d", 234033),
    ("oq_imatrix_report.json", "e912a42b44e8cc128df6febc1f1e7a18a4b7811e34a5fda06063389beb9d9e2a", 21590),
    ("processor_config.json", "daf597419c03cb3f20ac4f894cef7e4ab4a56dd07fef5131aa82ceffa1693fd2", 1339),
    ("tokenizer.json", "7c13b6ad94d64ee368f484d0aa269b9d552cf20e04f03e144023b776597a1039", 32156681),
    ("tokenizer_config.json", "7225636469cddf698b94a66dc1c6aaab7dcb0b0160aaf2f506228df8824fcc85", 3893),
)

GEMMA_E4B_HARBOR_V9 = CatalogModel(
    "Gemma-Harbor-v9", "Gemma Harbor (v9)", "4-bit (MLX) + MTP", 5.3, 16,
    None,
    "Earlier Harbor v9 model kept working on Macs that already have it; Gemma Harbor (Gemma-Wisp) is the default.",
    tested=True, engine_profile=dict(GEMMA_E4B_MTP.engine_profile), pinned_files=GEMMA_HARBOR_V9_FILES)


# Harbor on 8 GB Macs: base Gemma 4 E2B with its MTP head, the same oQ4e recipe and the
# same chat template as E4B (byte-identical chat_template.jinja), so E4B's thinking rules
# and engine profile, apart from its own context window (below). 3.9 GB on disk; the
# engine admits it on 8 GB with about 0.7 GiB to spare (4.31 GiB needed against a 5 GiB
# ceiling, see fits_memory). Its KV cache is small: 1 KV head, 4 of 5 layers on a
# 512-token window and 20 of 35 layers sharing KV, about 100 MB at 16k tokens. Not yet
# measured on Harbor's tool test, so setup shows it as not validated.
GEMMA_E2B_FILES = (   # sha256 and bytes of Jundot/gemma-4-E2B-it-oQ4e-mtp @ d222b348
    ("chat_template.jinja", "0a2c8073c878ab1da004bee933a998606537bbb62016310352c7285c3f01c5b5", 18569),
    ("config.json", "28e160913c1b53fd8b3210e3bc01744da1eb1dc2adca860e87c85026d1d9f428", 33408),
    ("generation_config.json", "d4226bbe3117d2d253ba4609720ba82c6c4ce4627a9a6ae05387c78983ac03de", 208),
    ("model-mtp.safetensors", "792a8b2f1a8f7be6ab1b450ce023323e3e0a9bcce3a927c8755472f7f6afcefa", 157566176),
    ("model.safetensors", "49c0c85eb62017eb54d816b6f48928b9f55a48f53200f1e8469873284ecd9d4f", 3724325922),
    ("oq_imatrix_report.json", "8c0f786065e319cbc92fc9aa42d99efbb2762a0ffdfdd2a482ece809d37f6f90", 18423),
    ("processor_config.json", "32bdf45d2ad4cc29a0822ddd157a182de76644f0419a6228d151495256e9813c", 1689),
    ("tokenizer.json", "ab26b2add729e6f645bd869f228f14190a06615538f3be6f7786f33d13d78ad2", 32155733),
    ("tokenizer_config.json", "9f4fec4b1dc6ecddf8f4a92e9caea5971c0e67d81309f3f9066a2bee8c362633", 3082),
)

GEMMA_E2B_MTP = CatalogModel(
    "gemma-4-E2B-it-oQ4e-mtp", "Gemma 4 E2B", "4-bit (oQ4e) + MTP", 3.9, 8,
    "Jundot/gemma-4-E2B-it-oQ4e-mtp",
    "Harbor's model for 8 GB Macs: smaller and quicker than Gemma Harbor, less accurate on "
    "harder requests.", tested=True,
    # Measured 2026-12-20 on Apple M5 Pro: 8/8 tool-calling accuracy, 0/8 unsafe proposals
    # on adversarial shell/injection probes, ~128 tok/s decode, 0.107 s warm KV TTFT.
    # E4B's profile with the window pinned: a larger E4B window must not reach 8 GB Macs
    # unmeasured (16k is what was measured here: 4.8 GB engine peak).
    engine_profile={**GEMMA_E4B_MTP.engine_profile, "max_context_window": 16384},
    pinned_files=GEMMA_E2B_FILES)


# The Ling, Mellum and embedding repos each hold one upload (two commits on the day the repo
# was made, none since), so these pins are the files every copy was downloaded as.
# The Ling repos carry the model's own Python files; pinned, they can't change unseen.
LING_Q6_FILES = (   # sha256 and bytes of mlx-works/Ling-3.0-tiny-oQ6e @ 0721406d (the repo's only upload, 2026-08-16)
    ("chat_template.jinja", "eb6226c94ae38058f875d159f86a206b3a165828c0e7d6bda664ae14667f798a", 6041),
    ("config.json", "02545737c3030dd1517ebaae944366169aceb83e467d9d468df006aafc75b159", 53152),
    ("configuration_bailing_moe_v3.py", "f2c048966aec8a2f042cfeb1351f74d51a28589b409c55baae7d24e841c1f6c4", 4725),
    ("generation_config.json", "64752c5973a55faf4cfc02604c7587c38b090f00013f91191f52362dcc79a4a8", 56),
    ("model-00001-of-00002.safetensors", "8300a84324c8c059b3b74ffe5b4edc51f817ae1e8b3b4ad6c2f3bccf2abb7685", 5051134245),
    ("model-00002-of-00002.safetensors", "c79a098e1806acafe05c60f11eb212c0deea46d06311011ec68451057bb12acb", 1559870180),
    ("model.safetensors.index.json", "fa4bbe5d1a56316c786bd66fcb4c543296f67e2111e8c9f0f24405f883656d68", 102949),
    ("modeling_bailing_moe_v3.py", "c2509bf7ac580c262e2581d34d6403aa21682d2e10beb9ad85ad8820a7e33a40", 73194),
    ("oq_imatrix_report.json", "cdad25573a8868d472940ee0f74f78caaf6a6c7e62b6bd59fc2c7c150c20a4b2", 17465),
    ("special_tokens_map.json", "69b63b9f81044ead642d16a5fdc01bcc737dc1183746485c8397ab14d3126614", 580),
    ("tokenizer.json", "40fb9d7d7795b8bd305aeff39ce9963f3f450915b9553f2938e009be9a1fed60", 12205732),
    ("tokenizer_config.json", "2456b0372956cd3e82f17e33372148b115a94970bfd4878ba5e7e60cd3204f74", 49671),
)
LING_Q4_FILES = (   # sha256 and bytes of mlx-works/Ling-3.0-tiny-oQ4e @ 0336f558 (the repo's only upload, 2026-08-16)
    ("chat_template.jinja", "eb6226c94ae38058f875d159f86a206b3a165828c0e7d6bda664ae14667f798a", 6041),
    ("config.json", "c884d0885713be3f83a1502d62c21d892f7ee231c3cb28cc8ce9361261c99f74", 38736),
    ("configuration_bailing_moe_v3.py", "f2c048966aec8a2f042cfeb1351f74d51a28589b409c55baae7d24e841c1f6c4", 4725),
    ("generation_config.json", "64752c5973a55faf4cfc02604c7587c38b090f00013f91191f52362dcc79a4a8", 56),
    ("model.safetensors", "6895e636771b8cffcf4aae096514ff8b8eec3d8e36c5d864aa4ee99e90852c9f", 4637687878),
    ("modeling_bailing_moe_v3.py", "c2509bf7ac580c262e2581d34d6403aa21682d2e10beb9ad85ad8820a7e33a40", 73194),
    ("oq_imatrix_report.json", "c92e9bb8d8dd49b9064b7b6b3b87b406ed252f84dbb6f6f92d4023f2d300acd1", 17466),
    ("special_tokens_map.json", "69b63b9f81044ead642d16a5fdc01bcc737dc1183746485c8397ab14d3126614", 580),
    ("tokenizer.json", "40fb9d7d7795b8bd305aeff39ce9963f3f450915b9553f2938e009be9a1fed60", 12205732),
    ("tokenizer_config.json", "2456b0372956cd3e82f17e33372148b115a94970bfd4878ba5e7e60cd3204f74", 49671),
)

LING_Q6 = CatalogModel(
    "Ling-3.0-tiny-oQ6e", "Ling 3.0 tiny", "6-bit (oQ6e)", 6.6, 24,
    "mlx-works/Ling-3.0-tiny-oQ6e",
    "Best quality. The build Harbor is developed and tested against.", tested=True,
    pinned_files=LING_Q6_FILES)
LING_Q5 = CatalogModel(
    "Ling-3.0-tiny-oQ5e", "Ling 3.0 tiny", "5-bit (oQ5e)", None, 16, None,
    "A good middle for 16 GB Macs. No public download was found; use it if you already have it.", tested=True)
# min 12, not 8: at 4.6 GB it clears the 8 GB admission ceiling by about 2 MB (fits_memory),
# which is no margin at all once macOS and Harbor itself are running.
LING_Q4 = CatalogModel(
    "Ling-3.0-tiny-oQ4e", "Ling 3.0 tiny", "4-bit (oQ4e)", 4.6, 12,
    "mlx-works/Ling-3.0-tiny-oQ4e",
    "Smallest build that keeps tool selection reliable. Comfortable on 16 GB.", tested=True,
    pinned_files=LING_Q4_FILES)

PRIMARY_MODELS = (GEMMA_E4B_HARBOR, GEMMA_E2B_MTP, LING_Q6, LING_Q5, LING_Q4, MELLUM_R1_Q4)
# The tuned Gemma's pre-release folder name: the same weights, on the developer's own
# Mac. No repo, so nothing offers or downloads it; models.yaml lists it beside Gemma-Wisp.
GEMMA_E4B_HARBOR_PRERELEASE = CatalogModel(
    "gemma-4-E4B-it-r5-step-01800-oQ4e-mtp", "Gemma Harbor (pre-release folder)", GEMMA_E4B_HARBOR.quant,
    GEMMA_E4B_HARBOR.size_gb, GEMMA_E4B_HARBOR.min_ram_gb, None,
    "The same weights as Gemma Harbor under their pre-release name.", tested=True,
    engine_profile=dict(GEMMA_E4B_MTP.engine_profile))
# Known so a Mac that has them keeps working (profile, label, disk scan), never
# ranked, recommended or downloadable. Tuned v9 ahead of untuned base Gemma.
KEPT_MODELS = (GEMMA_E4B_HARBOR_V9, GEMMA_E4B_MTP, GEMMA_E4B_HARBOR_PRERELEASE)
# A kept id holding exactly the weights of an offered model: installed, it counts as that model,
# so a Mac with the pre-release folder is never offered a second 5.6 GB copy of the same files.
SAME_WEIGHTS = {GEMMA_E4B_HARBOR_PRERELEASE.id: GEMMA_E4B_HARBOR.id}

EMBEDDING_FILES = (   # sha256 and bytes of mlx-community/Qwen3-Embedding-0.6B-4bit-DWQ @ 6c3ae708 (the repo's only upload, 2025-06-06)
    ("added_tokens.json", "c0284b582e14987fbd3d5a2cb2bd139084371ed9acbae488829a1c900833c680", 707),
    ("chat_template.jinja", "87a2728cb8dc9fe424d624542f6060ec05a1d285ebbec578bb078900e33396b5", 4116),
    ("config.json", "e7dfa5b73fb2a03cbc8fb40c394e95b99f03348e237f7f28e7a1daf56a2169bb", 937),
    ("generation_config.json", "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb", 117),
    ("merges.txt", "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5", 1671853),
    ("model.safetensors", "3d773d5ee582eda445daeee23f7a2b76124011796df244ddb45e22638fdb7cde", 335296756),
    ("model.safetensors.index.json", "90d82744cdb6b7d093f0b812fc21a49b6ffa9d0084a45428f0cfd01eb4adbe12", 49770),
    ("special_tokens_map.json", "76862e765266b85aa9459767e33cbaf13970f327a0e88d1c65846c2ddd3a1ecd", 613),
    ("tokenizer.json", "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a", 11423705),
    ("tokenizer_config.json", "443bfa629eb16387a12edbf92a76f6a6f10b2af3b53d87ba1550adfcf45f7fa0", 5404),
    ("vocab.json", "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910", 2776833),
)

EMBEDDING_MODEL = CatalogModel(
    "Qwen3-Embedding-0.6B-4bit-DWQ", "Qwen3 Embedding 0.6B", "4-bit", 0.35, 8,
    "mlx-community/Qwen3-Embedding-0.6B-4bit-DWQ",
    "Powers local semantic recall and memory search. Small enough to stay loaded beside the main model.", tested=True,
    pinned_files=EMBEDDING_FILES)

# Below 4 bits the model picked the wrong tool about half the time (measured).
TESTED_NOTE = "Tool selection measured 10/10 on Harbor's test."


def ranked_for(ram_gb: int, installed: list[str] | None = None) -> tuple[CatalogModel, ...]:
    """Best-first order for this much memory.

    With `installed` and no catalog model on this Mac yet (a fresh install), a
    model with no public download is left out: a new user must be offered
    something they can actually get, never a private build they cannot fetch.
    Once any catalog model is installed the full order applies, keeping locally
    available private builds eligible for the memory-appropriate ranking.
    """
    # The tuned Gemma first on every Mac with 16 GB or more; the Ling builds follow in
    # their memory order and Gemma 4 E2B comes last, a lighter choice a person may pick.
    # Below 16 GB (8 GB Macs) Gemma 4 E2B is first: nothing else Harbor offers fits.
    # Unreadable memory (0) keeps the 16 GB order until a read says more.
    # Base Gemma is not ranked (KEPT_MODELS): an install that has it keeps
    # it (`use`), and the tuned one is only offered (`get`), never switched to.
    if ram_gb >= 24:
        order = (GEMMA_E4B_HARBOR, LING_Q6, LING_Q5, LING_Q4, MELLUM_R1_Q4, GEMMA_E2B_MTP)
    elif ram_gb >= 16 or ram_gb <= 0:
        order = (GEMMA_E4B_HARBOR, LING_Q5, LING_Q4, LING_Q6, MELLUM_R1_Q4, GEMMA_E2B_MTP)
    else:
        order = (GEMMA_E2B_MTP, GEMMA_E4B_HARBOR, LING_Q4, LING_Q5, LING_Q6, MELLUM_R1_Q4)
    if installed is None:
        return order
    have = set(installed)
    if any(m.id in have for m in order):
        return order
    obtainable = tuple(m for m in order if m.repo)
    return obtainable or order


# Harbor's estimate of the engine's admission check, applied before a download
# (an approximation of oMLX's memory guard, not a reading of it): a model loads
# only when its weights plus about 5% (runtime buffers) and half a GiB of
# working room stay under what the engine leaves itself, about the Mac's memory
# less 3 GiB for macOS and other apps. Gemma 4 E4B (5.5 GB, 5.88 GiB
# with that overhead) fits on 16 GB and is refused on 8 GB (a 5 GiB ceiling),
# where the first question would fail with "Free some memory". Ling's 4-bit
# build (4.6 GB) lands within a few MB of the 8 GB ceiling, so it is no
# small-Mac fallback either (its min_ram_gb is 12). Gemma 4 E2B (3.9 GB, 4.31 GiB)
# is the 8 GB model. Below LOCAL_FLOOR_GB nothing is offered; each model's
# min_ram_gb raises its own floor.
LOCAL_FLOOR_GB = 8
PRO_LOCAL_MIN_RAM_GB = 32
LOAD_OVERHEAD = 1.05
LOAD_WORKING_GIB = 0.5
SYSTEM_RESERVE_GIB = 3.0


def pro_tier_guidance(ram_gb: int) -> dict:
    """RAM-tier recommendation metadata for Settings › Models.

    Enforces single-model residency on <=24 GB Macs (multi-model loading on 24 GB
    hits macOS memory pressure / unload conflicts) and identifies 32 GB+ Macs
    eligible for larger Pro Local models once SHA-256-pinned and safety-gated
    via scripts/eval_wisp_safety.py.
    """
    if ram_gb >= PRO_LOCAL_MIN_RAM_GB:
        return {
            "tier": "pro_local",
            "ram_gb": ram_gb,
            "pro_local_eligible": True,
            "single_model_required": False,
            "recommended_id": GEMMA_E4B_HARBOR.id,
            "note": "32 GB+ Mac: eligible for larger Pro Local models alongside Gemma Harbor.",
        }
    if ram_gb >= 16:
        return {
            "tier": "standard",
            "ram_gb": ram_gb,
            "pro_local_eligible": False,
            "single_model_required": True,
            "recommended_id": GEMMA_E4B_HARBOR.id,
            "note": "16–24 GB Mac: keep single-model residency enabled to avoid memory-pressure unloads.",
        }
    if ram_gb >= LOCAL_FLOOR_GB:
        return {
            "tier": "compact",
            "ram_gb": ram_gb,
            "pro_local_eligible": False,
            "single_model_required": True,
            "recommended_id": GEMMA_E2B_MTP.id,
            "note": "8 GB Mac: Gemma 4 E2B (16k context, 4.8 GB peak) is validated for this hardware.",
        }
    return {
        "tier": "unsupported",
        "ram_gb": ram_gb,
        "pro_local_eligible": False,
        "single_model_required": True,
        "recommended_id": None,
        "note": "Below 8 GB RAM: use an external local server or cloud model.",
    }


def fits_memory(model: CatalogModel, ram_gb: int) -> bool:
    """Whether the engine would admit this model on a Mac with `ram_gb` GiB,
    with room to spare: at least LOCAL_FLOOR_GB, and inside the admission math.

    Unreadable memory (0) fits nothing: Harbor can't promise a load it can't
    check. A model with no measured size falls back to its `min_ram_gb`.
    """
    if ram_gb < max(LOCAL_FLOOR_GB, model.min_ram_gb):
        return False
    if model.size_gb is None:
        return ram_gb >= model.min_ram_gb
    needed_gib = model.size_gb * 1e9 / 2**30 * LOAD_OVERHEAD + LOAD_WORKING_GIB
    return needed_gib < ram_gb - SYSTEM_RESERVE_GIB


def fit(model: CatalogModel, ram_gb: int, installed: list[str] | None = None) -> str:
    """`recommended` (first choice), `good`, or `heavy` (bigger than advised, or
    more than the engine would load on this Mac). Unreadable memory (0) claims
    neither: every model reads `good` until the next read says more."""
    if ram_gb <= 0:
        return "good"
    if model.min_ram_gb > ram_gb or not fits_memory(model, ram_gb):
        return "heavy"
    return "recommended" if model == ranked_for(ram_gb, installed)[0] else "good"


def in_use_order(ram_gb: int, installed: list[str] | None = None) -> tuple[CatalogModel, ...]:
    """`ranked_for` with the kept models (base Gemma) right below the first: the order
    in which an install's own models count as what it runs, and are listed. Kept models
    rank where base ranked before 0.5.0, but only `ranked_for` decides what is offered."""
    ranked = ranked_for(ram_gb, installed)
    kept = sorted(KEPT_MODELS, key=lambda m: m.id not in SAME_WEIGHTS)   # the same weights first
    return (*ranked[:1], *kept, *ranked[1:])


def recommend(ram_gb: int, installed: list[str]) -> dict:
    """Pick what to run and, when something better is missing, how to get it.

    `use` is the best-ranked catalog model already installed (None if none is).
    `get` is the best-ranked model that ranks above `use`, is not installed, has
    a public download, and fits this Mac's memory; None when nothing better can
    be fetched. `fits` is False when no downloadable model fits this Mac (or its
    memory can't be read): setup then says so and offers another route instead
    of a download the engine would refuse to load.
    """
    ranked = ranked_for(ram_gb, installed)
    have = set(installed)
    use = next((m for m in in_use_order(ram_gb, installed) if m.id in have), None)
    same = by_id(SAME_WEIGHTS[use.id]) if use and use.id in SAME_WEIGHTS else None
    anchor = same if same in ranked else use
    better = ranked[:ranked.index(anchor)] if anchor in ranked else ranked[:1] if use else ranked
    get = next((m for m in better if m.repo and m.id not in have and fits_memory(m, ram_gb)), None)
    # A local preferred model must not silently turn into an offer to download
    # a different family. Existing installed choices remain usable. (On a fresh
    # Mac it was dropped from `ranked`, so the best public build is offered.)
    if ranked[0].repo is None:
        get = None
    fits = any(m.repo and fits_memory(m, ram_gb) for m in ranked)
    warning = None
    if ram_gb == 0:
        warning = ("Harbor couldn't read how much memory this Mac has, so it can't tell yet which "
                   "model will fit. It tries again in a moment.")
    elif not fits and use is not None:
        warning = (f"This Mac has {ram_gb} GB of memory, less than Harbor's models are made for. "
                   "Close other apps while you use Harbor, and expect slower replies.")
    elif not fits:
        warning = (f"Harbor's models need a Mac with at least {LOCAL_FLOOR_GB} GB of memory, and this one "
                   f"has {ram_gb} GB. If you already run a smaller model in another app, such as Ollama "
                   "or LM Studio, you can connect it in the detailed setup.")
    return {"first_choice": ranked[0].id, "use": use.id if use else None,
            "get": get.id if get else None, "fits": fits, "warning": warning}


def by_id(model_id: str) -> CatalogModel | None:
    return next((m for m in (*PRIMARY_MODELS, *KEPT_MODELS, EMBEDDING_MODEL) if m.id == model_id), None)
