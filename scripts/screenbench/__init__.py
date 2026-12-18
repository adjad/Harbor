"""screenbench: a benchmark for app control (service/screen).

It runs the real task loop over scripted windows with an injected model call, and
scores the END STATE (what ended up on screen, what was performed, which cards were
shown), never the exact action sequence.

    scene.py     Scene, Wrong: one task, its window, its gold and wrong plans, its checks
    checks.py    the small declarative checks and their evaluator
    kit.py       helpers that build realistic windows
    scenes/      the scenes, by group
    runner.py    run_scene / run_all, scripted_completer, the engine seam
    score.py     pure functions over results.json data
    report.py    one self-contained HTML file
"""
