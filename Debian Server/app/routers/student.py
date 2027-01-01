"""Student profile and password routes."""
import asyncio
import base64
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from app.async_db import db_exec, db_fetch_one, db_run
from app.audit import Action, audit
from app.dependencies import (
    hash_password,
    invalidate_tokens_for_user,
    validate_password_strength,
    verify_password,
    verify_student,
    verify_student_allow_reset,
    verify_user,
)
from app.models import (
    IconUploadResponse,
    StatusResponse,
    StudentChangePasswordRequest,
    StudentProfileResponse,
)
from app.profile_icons import (
    PROFILE_ICON_EXTENSIONS,
    profile_icon_path,
    save_profile_icon,
)
from app.routers.student_sync import (
    get_analytics as get_analytics,
    get_bookmarks as get_bookmarks,
    get_quiz_best_score as get_quiz_best_score,
    router as student_sync_router,
    sync_bookmarks as sync_bookmarks,
    sync_study_time as sync_study_time,
    sync_subject_time as sync_subject_time,
    update_quiz_best_score as update_quiz_best_score,
)

router = APIRouter()


@router.post("/student/profile/update", response_model=StatusResponse, summary="Update student profile", description="Updates the student's display name and/or grade. Only provided fields are updated.", tags=["Profile"], responses={200: {"description": "Profile updated successfully"}, 400: {"description": "Failed to update profile"}})
async def update_student_profile(data: dict, student_id: str = Depends(verify_student), request: Request = None):
    """Update a student's display name and grade."""
    name = data.get("name")
    grade = data.get("grade")
    ok = True

    def _update_profile(conn):
        """Apply the name/grade updates, recording success into ``ok``."""
        nonlocal ok
        try:
            c = conn.cursor()
            if name:
                c.execute("UPDATE scholars SET name = ? WHERE id = ?", (name.strip(), student_id))
            if grade is not None:
                c.execute("UPDATE scholars SET grade = ? WHERE id = ?", (grade.strip(), student_id))
            conn.commit()
        except Exception:
            ok = False

    await db_run(_update_profile)
    await audit(action=Action.CHANGE_SETTINGS, username=student_id, resource_type="profile",
                changes={"name": name, "grade": grade})
    if not ok:
        raise HTTPException(status_code=400, detail="Failed to update profile.")  # i18n: user-facing error message
    return {"status": "success"}


@router.post("/student/profile/icon", response_model=IconUploadResponse, summary="Upload profile icon", description="Uploads a base64-encoded profile image for the student. Validates file magic bytes to confirm the format and enforces a 500KB size limit. Supports PNG, JPG, GIF, and WebP.", tags=["Profile"], responses={200: {"description": "Icon uploaded successfully"}, 400: {"description": "Invalid image data, format, or size exceeded"}})
async def upload_profile_icon(data: dict, student_id: str = Depends(verify_student), request: Request = None):
    """Upload a base64-encoded profile icon for a student."""
    try:
        raw = base64.b64decode(data.get("image_data"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 image data.")  # i18n: user-facing error message
    if len(raw) > 500 * 1024:
        raise HTTPException(status_code=400, detail="Image too large (max 500KB)")  # i18n: user-facing error message
    ext = (data.get("image_ext") or "png").replace(".", "")
    allowed_magic = {
        b"\x89PNG\r\n\x1a\n": "png",
        b"\xff\xd8\xff": "jpg",
        b"GIF89a": "gif",
        b"GIF87a": "gif",
        b"RIFF": "webp",
    }
    if ext.lower() == "jpeg":
        ext = "jpg"
    is_valid = any(raw[:len(magic)] == magic and fmt == ext.lower() for magic, fmt in allowed_magic.items())
    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid image format")  # i18n: user-facing error message
    if ext not in ("png", "jpg", "gif", "webp"):
        ext = "png"
    filename = await asyncio.to_thread(save_profile_icon, student_id, ext, raw)
    await audit(action=Action.CHANGE_SETTINGS, username=student_id, resource_type="profile",
                resource_name="icon", context={"filename": filename})
    return {"status": "ok", "filename": filename}


@router.get("/student/profile/icon/{scholar_id}", summary="Get profile icon", description="Returns the profile icon image file for the given scholar ID. Searches for PNG, JPG, JPEG, GIF, and WebP extensions.", tags=["Profile"], responses={200: {"description": "Profile icon image file"}, 404: {"description": "No profile icon found for the given scholar"}})
async def get_profile_icon(scholar_id: str, user: str = Depends(verify_user)):
    """Get a student's profile icon image."""
    if not await db_fetch_one("SELECT 1 FROM scholars WHERE id = ?", (scholar_id,)):
        raise HTTPException(status_code=404, detail="No profile icon found.")
    for ext in PROFILE_ICON_EXTENSIONS:
        path = profile_icon_path(scholar_id, ext)
        if await asyncio.to_thread(os.path.exists, path):
            return FileResponse(path, media_type=f"image/{ext}")
    raise HTTPException(status_code=404, detail="No profile icon found.")  # i18n: user-facing error message


@router.post("/student/change-password", response_model=StatusResponse, summary="Change student password", description="Changes the student's password. When reset_required is set, old password is not needed. Otherwise verifies the current password. Clears the reset-required flag on success.", tags=["Auth", "Profile"], responses={200: {"description": "Password changed successfully"}, 400: {"description": "Incorrect current password, password not set, or change failed"}})
async def student_change_password(data: StudentChangePasswordRequest, student_id: str = Depends(verify_student_allow_reset), request: Request = None):
    """Change a student's password and invalidate prior sessions."""
    try:
        row = await db_fetch_one("SELECT hashed_password, reset_required FROM scholars WHERE id = ?", (student_id,))
        if not row or not row[0]:
            raise HTTPException(status_code=400, detail="Password not set. Contact your teacher.")
        reset_required = row["reset_required"]
        if not reset_required:
            if not data.old_password:
                raise HTTPException(status_code=400, detail="Current password is required.")
            password_ok = await asyncio.to_thread(verify_password, data.old_password, row[0])
            if not password_ok:
                raise HTTPException(status_code=400, detail="Incorrect current password.")
        valid, msg = validate_password_strength(data.new_password)
        if not valid:
            raise HTTPException(status_code=400, detail=msg)
        hashed = await asyncio.to_thread(hash_password, data.new_password)
        await db_exec("UPDATE scholars SET hashed_password = ?, reset_required = 0 WHERE id = ?", (hashed, student_id))
        await invalidate_tokens_for_user(student_id)
        await audit(action=Action.CHANGE_PASSWORD, username=student_id, resource_type="account", severity="notice")
        return {"status": "success"}
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"student_change_password: {e}")
        raise HTTPException(status_code=400, detail="Failed to change password")


@router.get("/student/profile", response_model=StudentProfileResponse, summary="Get student profile", description="Returns the student's display name, grade, and scholar ID.", tags=["Profile"], responses={200: {"description": "Profile retrieved successfully"}, 404: {"description": "Student not found"}})
async def get_student_profile(student_id: str = Depends(verify_student)):
    """Get a student's profile information."""
    row = await db_fetch_one("SELECT name, grade, id FROM scholars WHERE id = ?", (student_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Student not found")  # i18n: user-facing error message
    return {"name": row[0], "grade": row[1] or "", "scholar_id": row[2]}


# Preserve api.py's single student-router mount while keeping concerns focused.
router.include_router(student_sync_router)
