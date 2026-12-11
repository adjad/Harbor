import json, sys
from pathlib import Path
R2="675cff42a74c774d6cb76f76d8eacb49b48c9b93"; R4="4b4a2c1d584be7264f87aac328a1bc739ce81b6c"
def m(size, rev, n, sha, bytes_):
    f=f"gemma-4-{size}_q4_0-it.gguf"
    return dict(file=f, size=bytes_, sha256=sha, key=f"harbor-model-{rev}-{f}",
                url=f"https://huggingface.co/google/gemma-4-{size}-it-qat-q4_0-gguf/resolve/{rev}/{f}")
models={"E2B":m("E2B",R2,0,"fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634",3349516256),
        "E4B":m("E4B",R4,0,"676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee",5154941280)}
six=["calc_hint","calc_plain","calc_word","timezone","weather","file"]
every=["calc_named","calc_hint","calc_plain","calc_word","unit_tools","timezone","weather","web","file","remember","none_sky_tools","none_haiku_tools"]
shards=[]
def add(name, model, cells, flags=(), n=None):
    s={"name":name,"model":model,"cells":cells}
    if flags: s["flags"]=list(flags)
    if n: s["n"]=n
    shards.append(s)
if sys.argv[1]=="smoke":
    add("smoke","E2B",[["calc_hint","base"],["calc_hint","think_off"],["calc_hint","merged_system"],["calc_hint_step2","think_off"]],n=3)
elif sys.argv[1]=="compact":
    asked=["calendar","send_mail","unknown_fact","format","who"]
    for size in ("E2B","E4B"):
        for variant in ("compact","compact_families"):
            if size=="E4B" and variant=="compact": continue
            add(f"{size.lower()}-{variant}-a",size,[[c,variant] for c in every[:6]])
            add(f"{size.lower()}-{variant}-b",size,[[c,variant] for c in every[6:]]+[[c,variant] for c in asked])
    add("e2b-asked-base","E2B",[[c,"base"] for c in asked])
    for cut in ("no_base","no_lead","no_style"):
        add(f"e2b-{cut}","E2B",[[c,cut] for c in ("calc_hint","calc_plain","calc_word","timezone","weather","remember")])
else:
    for half,name in ((every[:6],"a"),(every[6:],"b")):
        add(f"e2b-base-{name}","E2B",[[c,"base"] for c in half])
        add(f"e4b-base-{name}","E4B",[[c,"base"] for c in half])
    for change in ("think_off","think_absent","temp0","temp1.0","server_sampling","short_tools","no_loader","merged_system","mini_prompt","call_first","tail_rule"):
        add(f"e2b-{change}","E2B",[[c,change] for c in six])
    add("e2b-required-step2","E2B",[["calc_named","required"],["calc_hint","required"],["calc_hint_step2","think_on"],["calc_hint_step2","think_off"],["calc_hint_step2","think_absent"]])
    add("e2b-flag-reasoning-on","E2B",[[c,x] for c in six[:3] for x in ("base","think_off")],flags=["--reasoning","on"])
Path(__file__).with_name("plan.json").write_text(json.dumps({"n":16,"max_tokens":700,"budget_s":3600,"models":models,"shards":shards},indent=1)+"\n")
print(len(shards), sum(len(s["cells"]) for s in shards))
