#!/usr/bin/env python3
"""Build App/Acknowledgements.json, the in-app list of open-source code linked into the iPhone app.

Versions come from Packages/HarborLing/Package.resolved (the pins the project also commits in
HarborPhone.xcodeproj/project.xcworkspace). Licence and notice texts are copied verbatim from the
resolved package checkouts, so run it against the checkouts Xcode or SwiftPM fetched:

    python3 ios/scripts/generate_acknowledgements.py --checkouts <DerivedData>/SourcePackages/checkouts

Only packages whose code ends up in the app are listed. Resolved but not linked: swift-asn1 (used
only by swift-crypto's CryptoExtras, which nothing imports) and swift-syntax (build-time macros).
Re-run after changing Packages/HarborLing/Package.swift or its Package.resolved.
"""
from pathlib import Path
import argparse
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
RESOLVED = ROOT / 'Packages/HarborLing/Package.resolved'
OUTPUT = ROOT / 'App/Acknowledgements.json'

# identity in Package.resolved -> (shown name, licence, files to copy, in order).
# A file named "ACKNOWLEDGMENTS.md" contributes only its "Third-Party Software" part.
LINKED = {
    'mlx-swift': ('MLX Swift', 'MIT, with bundled third-party code', [
        'LICENSE', 'Source/Cmlx/mlx/LICENSE', 'Source/Cmlx/mlx-c/LICENSE', 'ACKNOWLEDGMENTS.md',
        'Source/Cmlx/fmt/LICENSE', 'Source/Cmlx/json/LICENSE.MIT', 'Source/Cmlx/metal-cpp/LICENSE.txt']),
    'mlx-swift-lm': ('MLX Swift LM', 'MIT', ['LICENSE']),
    'swift-transformers': ('Swift Transformers', 'Apache-2.0', ['LICENSE']),
    'swift-huggingface': ('Swift Hugging Face', 'Apache-2.0', ['LICENSE']),
    'swift-jinja': ('Swift Jinja', 'Apache-2.0', ['LICENSE']),
    'swift-crypto': ('Swift Crypto', 'Apache-2.0', ['LICENSE.txt', 'NOTICE.txt']),
    'swift-collections': ('Swift Collections', 'Apache-2.0 with Runtime Library Exception', ['LICENSE.txt']),
    'swift-numerics': ('Swift Numerics', 'Apache-2.0 with Runtime Library Exception', ['LICENSE.txt']),
    'eventsource': ('EventSource', 'MIT', ['LICENSE.md']),
    'yyjson': ('yyjson', 'MIT', ['LICENSE']),
}
CHECKOUT_DIRS = {'eventsource': 'EventSource'}

MIT_BODY = """Permission is hereby granted, free of charge, to any person obtaining a copy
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
SOFTWARE."""

# Code in Harbor's own sources that is derived from someone else's.
PORTED = [{
    'name': 'Ling 3.0 model code (ported from mlx-lm)',
    'version': '',
    'url': 'https://github.com/ml-explore/mlx-lm',
    'license': 'MIT',
    'text': ('Packages/HarborLing/Sources/HarborLing/BailingHybrid.swift is a Swift port of the '
             'bailing_hybrid model module that oMLX ships (vendored from a fork of mlx-lm).\n\n'
             'Copyright © 2026 Apple Inc.\n\n' + MIT_BODY),
}]


def third_party_part(text):
    marker = '# Third-Party Software'
    return text[text.index(marker):] if marker in text else ''


def checkout_revision(directory):
    try:
        return subprocess.run(['git', '-C', str(directory), 'rev-parse', 'HEAD'], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--checkouts', type=Path, required=True, help='SourcePackages/checkouts directory')
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    pins = {pin['identity']: pin for pin in json.loads(RESOLVED.read_text())['pins']}
    packages, problems = [], []
    for identity, (name, license_name, files) in LINKED.items():
        pin = pins.get(identity)
        if pin is None:
            problems.append(f'{identity} is not in {RESOLVED.name}')
            continue
        directory = args.checkouts / CHECKOUT_DIRS.get(identity, identity)
        revision = checkout_revision(directory)
        if revision and revision != pin['state']['revision']:
            print(f'warning: {identity} checkout is {revision[:12]}, pinned {pin["state"]["revision"][:12]}; '
                  'licence text taken from the checkout', file=sys.stderr)
        parts = []
        for relative in files:
            path = directory / relative
            if not path.is_file():
                problems.append(f'missing {path}')
                continue
            text = path.read_text(encoding='utf-8')
            if relative == 'ACKNOWLEDGMENTS.md':
                text = third_party_part(text)
            if text.strip():
                parts.append(f'--- {relative} ---\n\n{text.strip()}')
        packages.append({'name': name, 'version': pin['state'].get('version', ''),
                         'url': pin['location'].removesuffix('.git'), 'license': license_name,
                         'text': '\n\n'.join(parts)})
    if problems:
        sys.exit('Not written:\n  ' + '\n  '.join(problems))
    packages.sort(key=lambda item: item['name'].lower())
    args.output.write_text(json.dumps({'packages': packages + PORTED}, indent=1, ensure_ascii=False) + '\n',
                           encoding='utf-8')
    print(f'wrote {len(packages) + len(PORTED)} entries to {args.output}')


if __name__ == '__main__':
    main()
