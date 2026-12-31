"""Pydantic models for the Lumina EduMesh Hub API."""
from pydantic import BaseModel, Field
from typing import Optional


class TimeSync(BaseModel):
    """Time synchronization response from the hub."""
    current_time: str = Field(..., description="Current server time in ISO 8601 format.", json_schema_extra={"example": "2026-06-07T12:00:00"})
class ScholarReg(BaseModel):
    """Student registration request payload."""
    username: str = Field(..., min_length=1, max_length=100, description="Unique username for the scholar.", json_schema_extra={"example": "student42"})
    name: Optional[str] = Field(default=None, max_length=100, description="Display name for the scholar. Defaults to username if empty.", json_schema_extra={"example": "Alice"})
    password: Optional[str] = Field(default=None, min_length=8, max_length=128, description="Account password. Generated if omitted.", json_schema_extra={"example": "changeme123"})
    grade: Optional[str] = Field(default=None, max_length=50, description="Grade assignment. Defaults to '0' (General) if not provided.", json_schema_extra={"example": "0"})
class AdminStudentCreate(BaseModel):
    """Admin-initiated student account creation payload."""
    username: str = Field(..., min_length=1, max_length=100, description="Unique username for the student.", json_schema_extra={"example": "student_new"})
    password: str = Field(..., min_length=8, max_length=128, description="Account password.", json_schema_extra={"example": "StudentPass1"})
    name: Optional[str] = Field(default=None, max_length=100, description="Display name for the student.", json_schema_extra={"example": "Bob"})
    grade: Optional[str] = Field(default=None, max_length=50, description="Grade or class assignment.", json_schema_extra={"example": "Grade 10"})
class StudentLoginRequest(BaseModel):
    """Student login request payload."""
    username: str = Field(..., min_length=1, max_length=100, description="Scholar username.", json_schema_extra={"example": "student42"})
    password: str = Field(..., min_length=1, max_length=128, description="Scholar password.", json_schema_extra={"example": "mypassword"})
class LogoutRequest(BaseModel):
    """Renewal credentials proving ownership after an access token is pruned."""
    refresh_token: Optional[str] = Field(default=None, max_length=128, description="Unexpired, unused refresh token.", json_schema_extra={"example": "LUMINA_REF-abc"})
    persistent_key: Optional[str] = Field(default=None, max_length=128, description="Unexpired, unused persistent key.", json_schema_extra={"example": "LUMINA_PER-abc"})
class StudentChangePasswordRequest(BaseModel):
    """Password change request for a student account."""
    scholar_id: Optional[str] = Field(default="", max_length=100, description="Scholar identifier. Leave empty for self-service.", json_schema_extra={"example": "42"})
    old_password: Optional[str] = Field(default=None, max_length=128, description="Current password for verification. Not required when resetting after a forced reset.", json_schema_extra={"example": "oldpass"})
    new_password: str = Field(..., min_length=8, max_length=128, description="Desired new password.", json_schema_extra={"example": "newpass123"})
class TeacherChangePasswordRequest(BaseModel):
    """Teacher password change payload with current-password verification."""
    old_password: str = Field(..., max_length=128, description="Current password for verification.", json_schema_extra={"example": "oldpass1"})
    new_password: str = Field(..., min_length=8, max_length=128, description="Desired new password.", json_schema_extra={"example": "newpass123"})
class TeacherForceChangePasswordRequest(BaseModel):
    """Payload for the forced first-login password change; no old password exists."""
    new_password: str = Field(..., min_length=8, max_length=128, description="Desired new password.", json_schema_extra={"example": "newpass123"})
class PasswordResetRequest(BaseModel):
    """Password selected by an administrator for an account reset."""
    new_password: str = Field(..., min_length=8, max_length=128, description="Password selected by the administrator.", json_schema_extra={"example": "Chalk2026x"})
class SubjectCreate(BaseModel):
    """Subject creation request payload."""
    name: str = Field(..., min_length=1, max_length=100, description="Subject name.", json_schema_extra={"example": "Mathematics"})
    symbol: str = Field(..., max_length=50, description="Short symbol or icon label.", json_schema_extra={"example": "MATH"})
    class_name: Optional[str] = Field(default="All Classes", max_length=100, description="Class or grade this subject applies to.", json_schema_extra={"example": "Grade 10"})
class TeacherCreate(BaseModel):
    """Teacher account creation request payload."""
    username: str = Field(..., min_length=1, max_length=100, description="Unique teacher username.", json_schema_extra={"example": "teacher_john"})
    password: str = Field(..., min_length=8, max_length=128, description="Account password.", json_schema_extra={"example": "TeacherPass1"})
    name: Optional[str] = Field(default=None, max_length=100, description="Display name for the teacher.", json_schema_extra={"example": "John Doe"})
    department: Optional[str] = Field(default="General", max_length=100, description="Department assignment.", json_schema_extra={"example": "Science"})
class NameUpdate(BaseModel):
    """Teacher display name update request."""
    name: str = Field(..., min_length=1, max_length=100, description="New display name.", json_schema_extra={"example": "Dr. Smith"})
class DepartmentUpdate(BaseModel):
    """Teacher department update request."""
    department: str = Field(..., min_length=1, max_length=100, description="New department name.", json_schema_extra={"example": "Mathematics"})
class StudyTimeSync(BaseModel):
    """Aggregate study time sync from the student app."""
    total_seconds: int = Field(..., ge=0, le=604800, description="Total study seconds in the current week.", json_schema_extra={"example": 3600})
    streak_days: int = Field(default=0, ge=0, le=365, description="Consecutive study days.", json_schema_extra={"example": 5})
class SubjectTimeItem(BaseModel):
    """Per-subject study time entry."""
    name: str = Field(..., min_length=1, max_length=100, description="Subject name.", json_schema_extra={"example": "Mathematics"})
    minutes: int = Field(..., ge=0, le=10080, description="Study minutes spent on this subject.", json_schema_extra={"example": 45})
    seconds: int = Field(default=0, ge=0, le=604800, description="Study seconds spent on this subject (precise value; minutes is kept for backward compatibility).", json_schema_extra={"example": 2700})
class SubjectTimeSync(BaseModel):
    """Bulk per-subject study time sync payload."""
    subjects: list[SubjectTimeItem] = Field(default_factory=list, description="List of per-subject time entries.", json_schema_extra={"example": [{"name": "Mathematics", "minutes": 45}]})
# ── Response Models ──────────────────────────────────────────────────────────

class StatusResponse(BaseModel):
    """Generic status response."""
    status: str = Field(..., description="Status indicator, typically 'ok' or 'pong'.", json_schema_extra={"example": "ok"})
class TokenResponse(BaseModel):
    """Session token response with associated credentials."""
    token: str = Field(..., description="Session token.", json_schema_extra={"example": "abc123"})
    refresh_token: str = Field(..., description="One-time refresh token.", json_schema_extra={"example": "LUMINA_REF-abc"})
    persistent_key: str = Field(..., description="One-time persistent key.", json_schema_extra={"example": "LUMINA_PER-abc"})
class LoginTokenResponse(BaseModel):
    """Teacher/admin login response with user metadata."""
    access_token: str = Field(..., description="Bearer access token.", json_schema_extra={"example": "abc123"})
    token_type: str = Field(default="bearer", description="Token type.", json_schema_extra={"example": "bearer"})
    username: str = Field(..., description="Authenticated username.", json_schema_extra={"example": "admin"})
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "Admin"})
    department: str = Field(..., description="User department.", json_schema_extra={"example": "General"})
    scholar_id: str = Field(..., description="Scholar ID for the user.", json_schema_extra={"example": "LUMINA_01-Tabc"})
    role: str = Field(..., description="User role: admin or teacher.", json_schema_extra={"example": "admin"})
    reset_required: int = Field(..., description="Whether a password reset is required.", json_schema_extra={"example": 0})
class ScholarRegisterResponse(BaseModel):
    """Student registration response."""
    id: str = Field(..., description="Assigned scholar ID.", json_schema_extra={"example": "LUMINA_01-abc"})
    token: str = Field(..., description="Session token.", json_schema_extra={"example": "abc123"})
    refresh_token: str = Field(..., description="One-time refresh token.", json_schema_extra={"example": "LUMINA_REF-abc"})
    persistent_key: str = Field(..., description="One-time persistent key.", json_schema_extra={"example": "LUMINA_PER-abc"})
class StudentLoginResponse(BaseModel):
    """Student login response with profile info."""
    status: str = Field(..., description="Status indicator.", json_schema_extra={"example": "ok"})
    scholar_id: str = Field(..., description="Assigned scholar ID.", json_schema_extra={"example": "LUMINA_01-abc"})
    token: str = Field(..., description="Session token.", json_schema_extra={"example": "abc123"})
    refresh_token: str = Field(..., description="One-time refresh token.", json_schema_extra={"example": "LUMINA_REF-abc"})
    persistent_key: str = Field(..., description="One-time persistent key.", json_schema_extra={"example": "LUMINA_PER-abc"})
    name: str = Field(..., description="Student display name.", json_schema_extra={"example": "Alice"})
    grade: str = Field(..., description="Student grade or class.", json_schema_extra={"example": "Grade 10"})
    reset_required: bool = Field(..., description="Whether a password reset is required.", json_schema_extra={"example": False})
class WhoamiResponse(BaseModel):
    """Current authenticated user identity."""
    username: str = Field(..., description="Authenticated username.", json_schema_extra={"example": "admin"})
    role: str = Field(..., description="User role: admin, teacher, or student.", json_schema_extra={"example": "admin"})
class SubjectResponse(BaseModel):
    """Subject definition."""
    id: str = Field(..., description="Subject ID.", json_schema_extra={"example": "SUBJ-90286c83"})
    name: str = Field(..., description="Subject name.", json_schema_extra={"example": "Mathematics"})
    symbol: str = Field(..., description="Subject icon symbol.", json_schema_extra={"example": "MATH"})
    class_name: str = Field(..., description="Associated class or grade.", json_schema_extra={"example": "Grade 10"})
# ── Additional Response Models ───────────────────────────────────────────────

class StudentAnalyticsResponse(BaseModel):
    """Student analytics from the student's own perspective."""
    study_minutes_this_week: int = Field(..., description="Total study minutes this week.", json_schema_extra={"example": 120})
    study_seconds_this_week: int = Field(default=0, description="Total study seconds this week (precise value).", json_schema_extra={"example": 7250})
    streak_days: int = Field(..., description="Consecutive study days.", json_schema_extra={"example": 5})
    resources_downloaded: int = Field(..., description="Number of downloaded resources.", json_schema_extra={"example": 3})
    subjects: list = Field(default_factory=list, description="Per-subject study breakdown with minutes and seconds.", json_schema_extra={"example": [{"name": "Mathematics", "minutes": 120, "seconds": 7250}]})
    quiz_scores: list = Field(default_factory=list, description="Quiz best scores list.", json_schema_extra={"example": [{"title": "Math Quiz", "best_score": 0.85, "attempts_count": 3}]})
class IconUploadResponse(BaseModel):
    """Profile icon upload result."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "ok"})
    filename: str = Field(..., description="Saved icon filename.", json_schema_extra={"example": "abc_icon.png"})
class StudentProfileResponse(BaseModel):
    """Student profile information."""
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "Alice"})
    grade: str = Field(..., description="Grade or class.", json_schema_extra={"example": "Grade 10"})
    scholar_id: str = Field(..., description="Scholar ID.", json_schema_extra={"example": "LUMINA_01-abc"})
class ScholarListItem(BaseModel):
    """Minimal scholar info for teacher listing."""
    id: str = Field(..., description="Scholar ID.", json_schema_extra={"example": "LUMINA_01-abc"})
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "Alice"})
    username: str = Field("", description="Login username.", json_schema_extra={"example": "alice"})
    reset_required: int = Field(..., description="Whether password reset is required.", json_schema_extra={"example": 0})
class TeacherSummary(BaseModel):
    """Teacher profile summary."""
    username: str = Field(..., description="Teacher username.", json_schema_extra={"example": "teacher_john"})
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "John Doe"})
    department: str = Field(..., description="Department.", json_schema_extra={"example": "Science"})
    scholar_id: Optional[str] = Field(default=None, description="Scholar ID.", json_schema_extra={"example": "LUMINA_01-Tabc"})
    reset_required: int = Field(default=0, description="Whether password reset is required.", json_schema_extra={"example": 0})
class TeacherProfileResponse(BaseModel):
    """Authenticated teacher/admin profile."""
    username: str = Field(..., description="Username.", json_schema_extra={"example": "admin"})
    name: Optional[str] = Field(default=None, description="Display name.", json_schema_extra={"example": "Admin"})
    department: Optional[str] = Field(default=None, description="Department.", json_schema_extra={"example": "General"})
    scholar_id: Optional[str] = Field(default=None, description="Scholar ID.", json_schema_extra={"example": "LUMINA_01-Tabc"})
    reset_required: int = Field(default=0, description="Whether password reset is required.", json_schema_extra={"example": 0})
class TeacherCreateResponse(BaseModel):
    """Teacher account creation response."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "success"})
    username: str = Field(..., description="Created username.", json_schema_extra={"example": "teacher_john"})
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "John Doe"})
    department: str = Field(..., description="Department.", json_schema_extra={"example": "Science"})
    scholar_id: str = Field(..., description="Assigned scholar ID.", json_schema_extra={"example": "LUMINA_01-Tabc"})
class SubjectCreateResponse(BaseModel):
    """Subject creation response."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "success"})
    id: str = Field(..., description="Assigned subject ID.", json_schema_extra={"example": "SUBJ-abc123"})
    name: str = Field(..., description="Subject name.", json_schema_extra={"example": "Mathematics"})
    symbol: str = Field(..., description="Subject symbol.", json_schema_extra={"example": "MATH"})
    class_name: str = Field(..., description="Associated class.", json_schema_extra={"example": "Grade 10"})
class GradeInfo(BaseModel):
    """Grade level info."""
    id: str = Field(..., description="Grade ID.", json_schema_extra={"example": "GRD-a1b2c3d4"})
    name: str = Field(..., description="Grade name.", json_schema_extra={"example": "Grade 10"})
class CatalogResourceResponse(BaseModel):
    """Resource catalog entry."""
    id: str = Field(..., description="Resource ID.", json_schema_extra={"example": "GRD-00000000-SUBJ-00000000-a1b2c3d4"})
    title: str = Field(..., description="Resource title.", json_schema_extra={"example": "Chapter 1"})
    pdfUrl: str = Field(..., description="File download URL.", json_schema_extra={"example": "/files/abc.pdf"})
    type: str = Field(..., description="Resource type.", json_schema_extra={"example": "textbook"})
    subject: str = Field(..., description="Subject.", json_schema_extra={"example": "Mathematics"})
    grade: str = Field(..., description="Grade level.", json_schema_extra={"example": "10"})
    mtime: float = Field(..., description="Last modified timestamp.", json_schema_extra={"example": 1234567890.0})
    downloads: int = Field(default=0, description="Number of unique student downloads.", json_schema_extra={"example": 12})
    topic_name: str = Field(default="", description="Topic name if assigned.", json_schema_extra={"example": "Chapter 1"})
    page_count: int = Field(default=0, description="Number of pages for PDF resources (0 when unknown).", json_schema_extra={"example": 120})
    duration_seconds: int = Field(default=0, description="Duration in seconds for video resources (0 when unknown).", json_schema_extra={"example": 900})
    file_size: int = Field(default=0, description="File size in bytes (0 when unknown).", json_schema_extra={"example": 1048576})
class FileEntryResponse(BaseModel):
    """Uploaded file info."""
    name: str = Field(..., description="File name.", json_schema_extra={"example": "chapter1.pdf"})
    size: int = Field(..., description="File size in bytes.", json_schema_extra={"example": 1048576})
class LimitsResponse(BaseModel):
    """Upload limits."""
    zim_upload_max_size: int = Field(..., description="Max ZIM upload size in bytes.", json_schema_extra={"example": 524288000})
class UploadResponse(BaseModel):
    """Resource upload response."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "success"})
    filename: str = Field(..., description="Server-assigned filename.", json_schema_extra={"example": "abc.pdf"})
    original_name: str = Field(..., description="Original upload filename.", json_schema_extra={"example": "chapter1.pdf"})
class ZimUploadResponse(BaseModel):
    """ZIM archive upload response."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "success"})
    imported: list = Field(default_factory=list, description="List of imported article filenames.", json_schema_extra={"example": ["article_1.html", "article_2.html"]})
class DeleteResourceResponse(BaseModel):
    """Resource deletion result."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "success"})
    action: str = Field(..., description="Delete action taken.", json_schema_extra={"example": "recycled"})
    download_count: Optional[int] = Field(default=None, description="Active download count when moved to the 30-day recycle bin.", json_schema_extra={"example": 3})
class AdminSummary(BaseModel):
    """Admin user summary."""
    username: str = Field(..., description="Admin username.", json_schema_extra={"example": "admin2"})
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "Admin Two"})
    department: str = Field(..., description="Department.", json_schema_extra={"example": "System"})
    scholar_id: str = Field(default="", description="UUID-based scholar ID.", json_schema_extra={"example": "LUMINA_01-Tabc123"})
    reset_required: int = Field(default=0, description="Whether password reset is required.", json_schema_extra={"example": 0})
class AdminCreateResponse(BaseModel):
    """Admin/teacher/student account creation response."""
    status: str = Field(..., description="Operation status.", json_schema_extra={"example": "success"})
    username: str = Field(..., description="Created username.", json_schema_extra={"example": "newuser"})
    name: str = Field(..., description="Display name.", json_schema_extra={"example": "New User"})
    scholar_id: str = Field(..., description="Assigned scholar ID.", json_schema_extra={"example": "LUMINA_01-abc"})
class AuditLogResponse(BaseModel):
    """Admin audit log response."""
    log: list = Field(default_factory=list, description="List of structured audit log entries.", json_schema_extra={"example": ['{"action":"delete_resource","actor":"admin"}']})
class SettingsResponse(BaseModel):
    """Admin settings response."""
    log_retention: str = Field(..., description="Log retention policy.", json_schema_extra={"example": "30d"})
    video_compression: bool = Field(
        default=False,
        description="Whether uploaded videos are compressed automatically in the background.",
        json_schema_extra={"example": False},
    )
    log_min_severity: str = Field(
        default="info",
        description="Minimum audit severity to record (info, notice, warning, error).",
        json_schema_extra={"example": "info"},
    )
    log_disabled_categories: list[str] = Field(
        default_factory=list,
        description="Audit log categories that are muted.",
        json_schema_extra={"example": ["auth"]},
    )
class HubStatsResponse(BaseModel):
    """Hub statistics response (actual /stats shape)."""
    scholars: int = Field(..., description="Total registered scholars.", json_schema_extra={"example": 42})
    resources: int = Field(..., description="Total resources.", json_schema_extra={"example": 100})
    subjects: int = Field(..., description="Total subjects.", json_schema_extra={"example": 8})
    published_courses: int = Field(default=0, description="Published courses.", json_schema_extra={"example": 5})
    draft_courses: int = Field(default=0, description="Draft courses.", json_schema_extra={"example": 3})
    storage: str = Field(..., description="Storage usage string.", json_schema_extra={"example": "4.5 GB / 100.0 GB"})
    storage_percent: float = Field(..., description="Storage usage percentage.", json_schema_extra={"example": 4.5})
    battery_percent: Optional[int] = Field(default=None, description="Battery percentage, or null when the hub has no battery.", json_schema_extra={"example": 85})
    battery_charging: bool = Field(default=False, description="Whether the battery is currently charging.", json_schema_extra={"example": True})
    uptime: str = Field(..., description="Uptime string.", json_schema_extra={"example": "2h 15m"})
    disk_usage: str = Field(..., description="Disk usage string.", json_schema_extra={"example": "4.5 GB / 100.0 GB"})
class StudentListResponse(BaseModel):
    """Wrapped student list response."""
    students: list = Field(default_factory=list, description="List of student summaries.", json_schema_extra={"example": [{"name": "Alice", "grade": "Grade 10"}]})


from app.models_lms import (  # noqa: E402, F401
    BookmarkItem,
    BookmarkSync,
    CourseCreate,
    CourseQuizCreate,
    CourseResponse,
    EnrolledCourseItem,
    EnrolledCoursesResponse,
    EnrollResponse,
    ProgressSync,
    QuizAttemptResponse,
    QuizAttemptSubmit,
    QuizBestScoreResponse,
    QuizBestScoreUpdate,
    SimilarLinkCreate,
    ZimArchiveResponse,
    ZimArticleResponse,
    ZimPageResponse,
    ZimSearchResponse,
)
