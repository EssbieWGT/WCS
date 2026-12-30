"""Check tracked files for Google API keys without printing secret values."""

import re
import subprocess
import sys
from pathlib import Path


GOOGLE_API_KEY = re.compile(rb"AIza[0-9A-Za-z_-]{35}")


def check_repository():
    root = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], text=True
    ).strip())
    paths = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=root
    ).split(b"\0")
    findings = []
    for raw_path in paths:
        if not raw_path:
            continue
        path = raw_path.decode("utf-8")
        file = root / path
        if not file.is_file():
            continue
        for number, line in enumerate(file.read_bytes().splitlines(), 1):
            if GOOGLE_API_KEY.search(line):
                findings.append(f"{path}:{number}: Google API key detected")
    if findings:
        print("Publication blocked. Remove exposed keys before committing.", file=sys.stderr)
        print("\n".join(findings), file=sys.stderr)
        return 1
    print("No Google API keys found in tracked working files.")
    return 0


if __name__ == "__main__":
    sys.exit(check_repository())
