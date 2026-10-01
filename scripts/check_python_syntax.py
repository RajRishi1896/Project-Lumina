"""Parse server Python files without importing runtime modules."""

import ast
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = REPO_ROOT / "Debian Server"


def main() -> int:
    failures = 0
    for source in sorted(SERVER_ROOT.rglob("*.py")):
        if "__pycache__" in source.parts:
            continue
        try:
            ast.parse(source.read_text(encoding="utf-8-sig"), filename=str(source))
        except (OSError, SyntaxError) as error:
            print(f"[FAIL] {source.relative_to(REPO_ROOT)}: {error}", file=sys.stderr)
            failures += 1
    if failures:
        return 1
    print("[OK] Server Python sources parse without importing runtime modules.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
