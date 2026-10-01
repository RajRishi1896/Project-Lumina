"""Check that all web JSON and Flutter ARB translations match English."""
import json
import sys
from pathlib import Path

LANGUAGES = ("hi", "kn", "fr", "ta", "te")
SERVER_LANG_DIR = Path("Debian Server/static/lang")
FLUTTER_L10N_DIR = Path("EduMesh-Android/lib/l10n")


def value_keys(path: Path, metadata_prefix: str = "") -> set[str]:
    """Read user-facing keys, excluding Flutter ARB metadata entries."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return {key for key in data if not metadata_prefix or not key.startswith(metadata_prefix)}


def check_language_set(reference: Path, translations: list[tuple[str, Path]], metadata_prefix: str = "") -> int:
    """Report missing or extra keys against one English source file."""
    reference_keys = value_keys(reference, metadata_prefix)
    failures = 0
    for language, path in translations:
        keys = value_keys(path, metadata_prefix)
        missing = reference_keys - keys
        extra = keys - reference_keys
        if missing:
            print(f"[FAIL] {path}: missing {len(missing)} keys: {sorted(missing)[:10]}")
            failures += 1
        if extra:
            print(f"[FAIL] {path}: {len(extra)} extra keys: {sorted(extra)[:10]}")
            failures += 1
        if not missing and not extra:
            print(f"[OK] {language}: all {len(keys)} keys match {reference.name}")
    return failures


exit_code = check_language_set(
    SERVER_LANG_DIR / "en.json",
    [(language, SERVER_LANG_DIR / f"{language}.json") for language in LANGUAGES],
)
exit_code += check_language_set(
    FLUTTER_L10N_DIR / "app_en.arb",
    [(language, FLUTTER_L10N_DIR / f"app_{language}.arb") for language in LANGUAGES],
    metadata_prefix="@",
)

sys.exit(exit_code)
