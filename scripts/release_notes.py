"""Print the release version from config.py, or its CHANGELOG.md entry.

    python scripts/release_notes.py version   ->  1.0.1
    python scripts/release_notes.py notes     ->  the body of "## 1.0.1 (...)"

Exits non-zero if config.py has no version or CHANGELOG.md has no entry for it.
CI runs `notes` on every pull request so a release can't merge without one, and
release-draft.yml uses both to draft the GitHub Release after the merge.
"""

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def version() -> str:
    text = (ROOT / "config.py").read_text(encoding="utf-8")
    match = re.search(r'os\.getenv\("DiscordVoiceDatabase_VERSION", "(\d+\.\d+\.\d+)"\)', text)
    if not match:
        sys.exit("config.py has no default DiscordVoiceDatabase_VERSION of the form X.Y.Z")
    return match.group(1)


def notes(ver: str) -> str:
    lines = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    heading = re.compile(rf"^## {re.escape(ver)}(\s|$)")
    try:
        start = next(i for i, line in enumerate(lines) if heading.match(line)) + 1
    except StopIteration:
        sys.exit(f"CHANGELOG.md has no '## {ver}' entry; add one for the version in config.py")
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = "\n".join(lines[start:end]).strip()
    if not body:
        sys.exit(f"CHANGELOG.md's '## {ver}' entry is empty")
    return body


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "version":
        print(version())
    elif what == "notes":
        print(notes(version()))
    else:
        sys.exit(__doc__)
