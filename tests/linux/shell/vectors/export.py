"""Rewrites surface.json beside this file from the Mac app's own code. Run on a Mac after a change to
NotchSpring or RevealMotion:  python3 tests/linux/shell/vectors/export.py

Only the springs that carry a page changing height are kept. Linux has no notch: its card opens and
closes with a fade, and nothing opens it from the top edge, so HoverIntent and the closing shape stay
on the Mac.

The structs are cut out of the app's files as they are and compiled with the questions below, so
the answers are the Mac's. tests/test_linux_shell_card.py holds the Linux port to them."""
import json
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / "app/Sources/HarborApp"

ASK = r"""
@main struct Export {
    static func main() throws {
        var out: [String: Any] = [:]
        func told(_ m: RevealMotion) -> [String: Any] { ["progress": m.progress, "duration": m.duration] }
        out["opening"] = [1.0, 120, 248, 441, 900].map { r -> [String: Any] in
            var row = told(.opening(reach: CGFloat(r))); row["reach"] = r; return row }
        var springs: [[String: Any]] = []
        for (response, ratio) in [(0.5, 0.7), (0.35, 1.0), (0.4, 0.3), (0.6, 0.95)] {
            let plain = NotchSpring(response: response, dampingRatio: ratio)
            for limit in [1.0, 0.05, 0.004, 0] {
                let s = plain.capped(overshoot: limit)
                springs.append(["response": response, "damping": ratio, "limit": limit, "capped": s.dampingRatio,
                                "settle": s.settleTime(tolerance: 0.002),
                                "position": [0, 0.01, 0.1, 0.3, 1.0].map { s.position(at: $0) }])
            }
        }
        out["springs"] = springs
        let data = try JSONSerialization.data(withJSONObject: out, options: [.sortedKeys])
        FileHandle.standardOutput.write(data)
    }
}
"""


def cut(name: str, start: str, end: str) -> str:
    text = (APP / name).read_text()
    assert text.count("\n" + start) == 1 and text.count("\n" + end) == 1, (name, start, end)
    return text[text.index("\n" + start):text.index("\n" + end)]


def main() -> None:
    source = "import Foundation\n" + cut("OverlayPanel.swift", "struct NotchSpring", "final class OverlayPanel") + ASK
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "export.swift").write_text(source)
        subprocess.run(["swiftc", "-j2", "-parse-as-library", "-swift-version", "5", "-module-cache-path",
                        f"{folder}/cache", f"{folder}/export.swift", "-o", f"{folder}/export"], check=True)
        said = subprocess.run([f"{folder}/export"], check=True, capture_output=True).stdout
    (HERE / "surface.json").write_text(json.dumps(json.loads(said), separators=(",", ":"), sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
