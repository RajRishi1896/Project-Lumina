"""Shared profile-icon filename policy and filesystem cleanup."""
import logging
import os
import re
import threading

PROFILE_ICON_EXTENSIONS = ("png", "jpg", "jpeg", "gif", "webp")
_LEGACY_PROFILE_ICON_EXTENSIONS = ("png", "jpg", "jpeg", "webp")
logger = logging.getLogger(__name__)
_write_lock = threading.Lock()


def _safe_scholar_id(scholar_id: str) -> str:
    """Match the established safe filename encoding for scholar IDs."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", scholar_id)


def profile_icon_filename(scholar_id: str, ext: str) -> str:
    """Return the current filename for a supported image extension."""
    if ext not in PROFILE_ICON_EXTENSIONS:
        raise ValueError("Unsupported profile icon extension.")
    return f"{_safe_scholar_id(scholar_id)}_icon.{ext}"


def profile_icon_path(scholar_id: str, ext: str) -> str:
    """Return the current icon path for a supported image extension."""
    from app.database import PROFILE_ICONS_DIR

    return os.path.join(PROFILE_ICONS_DIR, profile_icon_filename(scholar_id, ext))


def save_profile_icon(scholar_id: str, ext: str, content: bytes) -> str:
    """Replace this profile's image, including an earlier image format."""
    filename = profile_icon_filename(scholar_id, ext)
    # Concurrent uploads must not delete each other's new format.
    with _write_lock:
        with open(profile_icon_path(scholar_id, ext), "wb") as icon:
            icon.write(content)
        for old_ext in PROFILE_ICON_EXTENSIONS:
            if old_ext == ext:
                continue
            try:
                os.remove(profile_icon_path(scholar_id, old_ext))
            except FileNotFoundError:
                pass
    return filename


def remove_profile_icons(scholar_id: str) -> None:
    """Remove only this scholar's current and previously supported icon names."""
    safe_id = _safe_scholar_id(scholar_id)
    from app.database import PROFILE_ICONS_DIR

    paths = [
        os.path.join(PROFILE_ICONS_DIR, f"{safe_id}_icon.{ext}")
        for ext in PROFILE_ICON_EXTENSIONS
    ]
    paths.extend(os.path.join(PROFILE_ICONS_DIR, f"{safe_id}.{ext}")
                 for ext in _LEGACY_PROFILE_ICON_EXTENSIONS)
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Could not remove a deleted profile icon.")
