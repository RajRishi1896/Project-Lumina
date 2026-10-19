"""Run Dart analysis with bounded output and an enforced deadline."""

from pathlib import Path
import shutil
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]
ANALYSIS_ROOT = REPO_ROOT / "EduMesh-Android"
MAX_OUTPUT_LINES = 8
MAX_LINE_LENGTH = 400
TIMEOUT_SECONDS = 300


def run_analysis(command: list[str], working_directory: Path) -> int:
    """Run the analyzer, print its last lines, and preserve its exit status."""
    try:
        result = subprocess.run(
            [*command, "analyze", "lib/"],
            cwd=working_directory,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        partial_output = error.stdout or ""
        if isinstance(partial_output, bytes):
            partial_output = partial_output.decode(errors="replace")
        _print_tail(partial_output)
        print(f"dart analyze timed out after {TIMEOUT_SECONDS} seconds", file=sys.stderr)
        return 124

    _print_tail(result.stdout)
    return result.returncode


def _print_tail(output: str) -> None:
    lines = output.splitlines()[-MAX_OUTPUT_LINES:]
    for line in lines:
        if len(line) > MAX_LINE_LENGTH:
            line = line[: MAX_LINE_LENGTH - 3] + "..."
        print(line)


def main() -> int:
    """Resolve the Dart CLI executable across platforms and run analysis."""
    return run_analysis([shutil.which("dart") or "dart"], ANALYSIS_ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
