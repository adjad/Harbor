"""What Ideate and Study tell the model about where Harbor runs. Each is worked out at import, so
a fresh Python imports it once as Linux and once as a Mac."""
import subprocess
import sys

import pytest

pytest.importorskip("httpx")            # the service's own Python, not the shell's

READ = """
from service import hostplatform
hostplatform.IS_LINUX = {linux}
from service.ideate import config
from service.study import ask_tools
print(config.SYSTEM_PROMPT.split(". ")[0])
print(ask_tools._HERE)
"""


@pytest.mark.parametrize("linux, here", [(True, "this computer"), (False, "this Mac")])
def test_the_model_is_told_the_right_computer(linux, here):
    done = subprocess.run([sys.executable, "-c", READ.format(linux=linux)], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr[-800:]
    assert done.stdout.splitlines() == [f"You are Ideate, a creative partner inside Harbor on {here}", here]
