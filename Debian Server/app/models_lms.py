"""Pydantic models for ZIM archives, LMS courses, quizzes, and bookmarks."""

from typing import Optional
from pydantic import BaseModel, ConfigDict, Field


class ZimArchiveResponse(BaseModel):
    """Response for a ZIM archive listing."""
    id: str = Field(..., description="Archive UUID.", json_schema_extra={"example": "abc123"})
    filename: str = Field(..., description="Server filename.", json_schema_extra={"example": "wikipedia_en_2024-11.zim"})
    title: str = Field(..., description="Archive title.", json_schema_extra={"example": "Wikipedia EN"})
    article_count: int = Field(..., description="Number of articles in the archive.", json_schema_extra={"example": 65000})
    language: str = Field(..., description="ISO 639-1 language code.", json_schema_extra={"example": "en"})
    uploaded_at: str = Field(..., description="Upload timestamp (ISO 8601).", json_schema_extra={"example": "2026-07-01T12:00:00"})
    file_size: int = Field(..., description="File size in bytes.", json_schema_extra={"example": 524288000})


class ZimArticleResponse(BaseModel):
    """ZIM article metadata."""
    article_id: str = Field(..., description="Article unique ID.", json_schema_extra={"example": "ABC123"})
    title: str = Field(..., description="Article title.", json_schema_extra={"example": "Photosynthesis"})
    archive_id: str = Field(default="", description="ID of the archive this article belongs to.", json_schema_extra={"example": "abc123"})
    has_thumbnail: bool = Field(default=False, description="Whether a thumbnail exists on disk.", json_schema_extra={"example": False})


class ZimPageResponse(BaseModel):
    """ZIM article HTML content response."""
    id: str = Field(..., description="Article ID.", json_schema_extra={"example": "ABC123"})
    html: str = Field(..., description="Raw HTML content of the article.", json_schema_extra={"example": "<html>..."})


class ZimSearchResponse(BaseModel):
    """Paginated ZIM search or browse result with metadata."""
    articles: list[ZimArticleResponse] = Field(default_factory=list, description="Matching articles.", json_schema_extra={"example": [{"article_id": "ABC123", "title": "Photosynthesis"}]})
    total: int = Field(default=0, description="Approximate total matching articles.", json_schema_extra={"example": 1500})
    offset: int = Field(default=0, description="Current offset in the result set.", json_schema_extra={"example": 0})
    has_more: bool = Field(default=False, description="Whether more results are available.", json_schema_extra={"example": True})


class CourseCreate(BaseModel):
    """Payload for creating a new course."""
    model_config = ConfigDict(extra="ignore")
    title: str = Field(..., description="Course title", max_length=120, json_schema_extra={"example": "Introduction to Algebra"})
    description: str = Field("", description="Short summary", json_schema_extra={"example": "Basic algebra concepts"})
    subject: str = Field("General", description="From approved subject taxonomy", json_schema_extra={"example": "Mathematics"})
    grade: int = Field(0, description="Grade level 0-13", ge=0, le=13, json_schema_extra={"example": 9})
    language: str = Field("en", description="ISO 639-1 code", json_schema_extra={"example": "en"})
    status: str = Field("", description="Optional publish state: 'draft' (0) or 'published' (1). Empty leaves it unchanged on update.", json_schema_extra={"example": "draft"})
    cover_image: Optional[str] = Field(default=None, description="Optional cover image as a base64 data-URL (PNG, JPEG, or WebP, max 2MB). Empty string removes the cover. Omitted leaves it unchanged.", json_schema_extra={"example": "data:image/png;base64,iVBORw0KGgo="})


class CourseQuizCreate(BaseModel):
    """Payload for creating or editing a course quiz."""
    model_config = ConfigDict(extra="ignore")
    title: str = Field("Quiz", description="Quiz title", max_length=120, json_schema_extra={"example": "Chapter 1 Quiz"})
    questions: list = Field(default_factory=list, description="List of question payloads", json_schema_extra={"example": [{"text": "What is 2+2?", "options": ["3", "4"], "answer": 1}]})
    topic_id: str = Field("", max_length=64, description="Topic this quiz belongs to, if any", json_schema_extra={"example": "TPC-abc123"})
    time_limit_minutes: int = Field(0, ge=0, le=1440, description="Time limit in minutes, 0 = none", json_schema_extra={"example": 30})
    pass_threshold: int = Field(60, ge=0, le=100, description="Passing percentage", json_schema_extra={"example": 60})
    max_attempts: int = Field(0, ge=0, le=50, description="Max attempts, 0 = unlimited", json_schema_extra={"example": 3})
    shuffle_mode: str = Field("", max_length=20, description="Question shuffle mode", json_schema_extra={"example": "none"})


class CourseResponse(BaseModel):
    """Course metadata returned to clients."""
    id: str = Field(..., description="Unique course identifier.", json_schema_extra={"example": "CRS-abc123"})
    title: str = Field(..., description="Course title.", json_schema_extra={"example": "Introduction to Algebra"})
    description: str = Field("", description="Short course summary.", json_schema_extra={"example": "Basic algebra concepts"})
    subject: str = Field("", description="Subject category.", json_schema_extra={"example": "Mathematics"})
    grade: int = Field(0, description="Grade level (0=General, 1-13).", json_schema_extra={"example": 9})
    language: str = Field("en", description="ISO 639-1 language code.", json_schema_extra={"example": "en"})
    cover_image: str = Field("", description="Cover image filename.", json_schema_extra={"example": "cover.png"})
    published: int = Field(0, description="Publish status (0=draft, 1=published, -1=archived).", json_schema_extra={"example": 1})
    teacher_username: str = Field("", description="Username of the creating teacher.", json_schema_extra={"example": "teacher_john"})
    enrollment_count: int = Field(0, description="Number of enrolled students.", json_schema_extra={"example": 15})
    created_at: str = Field("", description="Creation timestamp (ISO 8601).", json_schema_extra={"example": "2026-07-01T12:00:00"})
    updated_at: str = Field("", description="Last update timestamp (ISO 8601).", json_schema_extra={"example": "2026-07-15T10:30:00"})


class ProgressSync(BaseModel):
    """Student progress sync payload."""
    current_position: int = Field(0, ge=0, description="Index of the last viewed resource.", json_schema_extra={"example": 3})
    completed_count: int = Field(0, ge=0, description="Number of resources completed.", json_schema_extra={"example": 2})
    completed: int = Field(0, ge=0, le=1, description="Whether the student finished the whole course (1=yes, 0=no).", json_schema_extra={"example": 0})


class EnrollResponse(BaseModel):
    """Enrollment operation response."""
    status: str = Field("ok", description="Operation status.", json_schema_extra={"example": "ok"})
    course_id: str = Field("", description="Enrolled course identifier.", json_schema_extra={"example": "CRS-abc123"})
    message: str = Field("", description="Human-readable message.", json_schema_extra={"example": "Enrolled successfully"})


class QuizAttemptSubmit(BaseModel):
    """Quiz attempt submission payload."""
    attempt_id: str = Field(..., description="Client-generated UUID for idempotency.", json_schema_extra={"example": "abc-123"})
    attempt_number: int = Field(1, ge=1, description="Sequential attempt number for this student/resource.", json_schema_extra={"example": 1})
    score: float = Field(0.0, ge=0.0, le=1.0, description="Score as a fraction (0.0 to 1.0).", json_schema_extra={"example": 0.85})
    passed: int = Field(0, description="Whether the attempt passed (1=yes, 0=no).", json_schema_extra={"example": 1})
    answers_json: str = Field("", description="Serialized JSON of the student's answers.", json_schema_extra={"example": '[{"id":"q1","selected":"a"}]'})
    started_at: str = Field("", description="ISO 8601 timestamp when the quiz was started.", json_schema_extra={"example": "2026-07-15T10:00:00"})
    submitted_at: str = Field("", description="ISO 8601 timestamp when the quiz was submitted.", json_schema_extra={"example": "2026-07-15T10:15:00"})
    time_taken_seconds: int = Field(0, description="Total time taken in seconds.", json_schema_extra={"example": 900})
    quiz_version: int = Field(1, description="Quiz version at time of attempt.", json_schema_extra={"example": 1})
    threshold_at_submission: float = Field(0.0, description="Pass threshold at time of submission.", json_schema_extra={"example": 0.6})


class QuizAttemptResponse(BaseModel):
    """A stored quiz attempt record."""
    id: str = Field(..., description="Attempt identifier.", json_schema_extra={"example": "abc-123"})
    student_id: str = Field(..., description="Student scholar ID.", json_schema_extra={"example": "LUMINA_01-abc"})
    course_id: str = Field(..., description="Course identifier.", json_schema_extra={"example": "CRS-abc123"})
    resource_id: str = Field(..., description="Quiz resource identifier.", json_schema_extra={"example": "quiz-abc123"})
    attempt_number: int = Field(..., description="Sequential attempt number.", json_schema_extra={"example": 1})
    score: float = Field(0.0, description="Score as a fraction (0.0 to 1.0).", json_schema_extra={"example": 0.85})
    passed: int = Field(0, description="Whether the attempt passed.", json_schema_extra={"example": 1})
    answers_json: str = Field("", description="Serialized student answers.", json_schema_extra={"example": '[{"id":"q1","selected":"a"}]'})
    started_at: str = Field("", description="Quiz start timestamp.", json_schema_extra={"example": "2026-07-15T10:00:00"})
    submitted_at: str = Field("", description="Quiz submission timestamp.", json_schema_extra={"example": "2026-07-15T10:15:00"})
    time_taken_seconds: int = Field(0, description="Time taken in seconds.", json_schema_extra={"example": 900})
    quiz_version: int = Field(1, description="Quiz version at time of attempt.", json_schema_extra={"example": 1})
    threshold_at_submission: float = Field(0.0, description="Pass threshold at submission time.", json_schema_extra={"example": 0.6})
    results: Optional[list] = Field(None, description="Per-question grading for the client's review screen. Present only on submit responses: question_id, correct, correct_answers, explanation.", json_schema_extra={"example": [{"question_id": "q1", "correct": True, "correct_answers": ["2"], "explanation": ""}]})


class SimilarLinkCreate(BaseModel):
    """Payload to link a course as similar."""
    similar_course_id: str = Field(..., description="UUID of the course to link as similar", json_schema_extra={"example": "CRS-abc123"})


class BookmarkItem(BaseModel):
    """A single bookmark entry for sync."""
    resource_id: str = Field(..., description="Resource ID.", json_schema_extra={"example": "RES-abc123"})
    title: str = Field("", description="Resource title.", json_schema_extra={"example": "Chapter 1"})
    subject: str = Field("", description="Resource subject.", json_schema_extra={"example": "Mathematics"})
    grade: str = Field("", description="Resource grade.", json_schema_extra={"example": "Grade 10"})
    resource_type: str = Field("", description="Resource type.", json_schema_extra={"example": "textbook"})


class BookmarkSync(BaseModel):
    """Full bookmark sync payload that replaces all server bookmarks."""
    bookmarks: list[BookmarkItem] = Field(default_factory=list, description="All bookmarks the student has.", json_schema_extra={"example": [{"resource_id": "RES-abc123", "title": "Chapter 1"}]})


class EnrolledCourseItem(BaseModel):
    """An enrolled course with progress for restore."""
    course_id: str = Field(..., description="Unique course identifier.", json_schema_extra={"example": "CRS-abc123"})
    title: str = Field("", description="Course title.", json_schema_extra={"example": "Algebra Basics"})
    description: str = Field("", description="Short course description.", json_schema_extra={"example": "Linear equations and graphs."})
    subject: str = Field("", description="Subject the course belongs to.", json_schema_extra={"example": "math"})
    grade: int = Field(0, description="Target grade level.", json_schema_extra={"example": 9})
    language: str = Field("en", description="ISO 639-1 course language code.", json_schema_extra={"example": "en"})
    cover_image: str = Field("", description="Cover image URL or path.", json_schema_extra={"example": "/files/covers/a1b2.png"})
    published: int = Field(0, description="1 if the course is published.", json_schema_extra={"example": 1})
    teacher_username: str = Field("", description="Username of the course teacher.", json_schema_extra={"example": "teacher1"})
    enrollment_count: int = Field(0, description="Number of enrolled students.", json_schema_extra={"example": 12})
    created_at: str = Field("", description="Creation timestamp (UTC ISO 8601).", json_schema_extra={"example": "2026-08-01T10:00:00Z"})
    updated_at: str = Field("", description="Last update timestamp (UTC ISO 8601).", json_schema_extra={"example": "2026-08-10T10:00:00Z"})
    current_position: int = Field(0, description="Student's current resource index.", json_schema_extra={"example": 3})
    completed_count: int = Field(0, description="Resources completed by the student.", json_schema_extra={"example": 2})
    total_resources: int = Field(0, description="Total resources in the course.", json_schema_extra={"example": 10})
    completed: int = Field(0, description="1 if the student completed the course.", json_schema_extra={"example": 0})
    enrolled_at: str = Field("", description="Enrollment timestamp (UTC ISO 8601).", json_schema_extra={"example": "2026-08-02T10:00:00Z"})


class EnrolledCoursesResponse(BaseModel):
    """All courses the student is enrolled in."""
    courses: list[EnrolledCourseItem] = Field(default_factory=list, description="All courses the student is enrolled in.", json_schema_extra={"example": [{"course_id": "CRS-abc123", "title": "Algebra"}]})


class QuizBestScoreResponse(BaseModel):
    """Best quiz score for a student on a specific quiz."""
    best_score: float = Field(0.0, description="Best score as fraction 0-1.", json_schema_extra={"example": 0.85})
    best_attempt_id: str = Field("", description="ID of the best attempt.", json_schema_extra={"example": "abc-123"})
    attempts_count: int = Field(0, description="Total attempts made.", json_schema_extra={"example": 3})


class QuizBestScoreUpdate(BaseModel):
    """Update the best quiz score after submission."""
    score: float = Field(..., ge=0.0, le=1.0, description="Score as fraction 0-1.", json_schema_extra={"example": 0.85})
    attempt_id: str = Field(..., min_length=1, description="ID of this attempt.", json_schema_extra={"example": "abc-123"})
