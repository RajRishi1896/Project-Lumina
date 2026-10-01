"""Real-browser teacher workflows against an isolated live hub process."""

from __future__ import annotations

import base64
from contextlib import closing
import json
import re
import sqlite3
from pathlib import Path

from playwright.sync_api import Page, expect


def _url(hub, path: str) -> str:
    """Join a hub origin to one app path without changing its query string."""
    return hub.url.rstrip("/") + "/" + path.lstrip("/")


def _row(page: Page, table_id: str, title: str):
    """Find a rendered table row by its meaningful title text."""
    return page.locator(f"#{table_id} tr").filter(has_text=title)


def test_teacher_login_history_logout_and_protected_revisit(journey_page, live_hub):
    """Recover from bad credentials, navigate browser history, and enforce logout."""
    page = journey_page
    page.goto(_url(live_hub, "/welcome"))

    page.locator("#username").fill("absentteacher")
    page.locator("#password").fill("WrongPass123")
    page.get_by_role("button", name="Sign In").click()
    expect(page.locator("#loginError")).to_be_visible()

    page.locator("#username").fill("admin")
    page.locator("#password").fill("lumina2026")
    page.get_by_role("button", name="Sign In").click()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))

    page.locator("aside").get_by_role("link", name="Courses").click()
    expect(page.locator("#courseTable")).to_be_visible()
    page.go_back()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))
    expect(page.locator("#statStudents")).to_be_visible()
    page.go_forward()
    expect(page).to_have_url(re.compile(r".*/static/courses(?:\.html)?$"))
    expect(page.locator("#courseTable")).to_be_visible()

    page.locator("aside").get_by_role("link", name="Log out").click()
    expect(page).to_have_url(re.compile(r".*/welcome(?:\.html)?$"))
    page.goto(_url(live_hub, "/static/courses"))
    expect(page.locator("#errorTitle")).to_have_text("Session Expired")


def test_resource_upload_edit_soft_delete_survives_reload(
    admin_page, live_hub, journey_scratch: Path
):
    """Upload and edit a resource, then verify its soft-delete boundary."""
    page = admin_page
    original_title = "Browser E2E Resource"
    edited_title = "Browser E2E Resource Edited"
    resource_path = journey_scratch / "browser-resource.txt"
    resource_path.write_text("Live browser upload test content.\n", encoding="utf-8")

    page.goto(_url(live_hub, "/static/manage-content"))
    page.locator("#btn-openUploadModal").click()
    page.locator("#title").fill(original_title)
    page.locator("#file").set_input_files(str(resource_path))
    with page.expect_response(
        lambda response: "/teacher/upload" in response.url
        and response.request.method == "POST"
    ):
        page.locator("#btn-upload").click()

    resource_row = _row(page, "resourceTable", original_title)
    expect(resource_row).to_be_visible()
    resource_id = resource_row.locator(".js-edit-resource").get_attribute("data-resource-id")
    assert resource_id
    resource_row.get_by_role("button", name="Edit").click()
    expect(page.locator("#editResourceModal")).to_be_visible()
    page.locator("#editResTitle").fill(edited_title)
    with page.expect_response(
        lambda response: response.url.endswith(f"/teacher/resources/{resource_id}")
        and response.request.method == "PUT"
    ):
        page.locator("#btn-saveEditResource").click()
    expect(_row(page, "resourceTable", edited_title)).to_be_visible()

    page.reload()
    resource_row = _row(page, "resourceTable", edited_title)
    expect(resource_row).to_be_visible()
    resource_row.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    with page.expect_response(
        lambda response: response.url.endswith(f"/teacher/resources/{resource_id}")
        and response.request.method == "DELETE"
    ):
        page.locator("#confirmConfirmBtn").click()
    expect(_row(page, "resourceTable", edited_title)).to_have_count(0)
    page.reload()
    expect(_row(page, "resourceTable", edited_title)).to_have_count(0)

    with closing(sqlite3.connect(live_hub.database)) as connection:
        record = connection.execute(
            "SELECT status, deleted_at, filename FROM resources WHERE id = ?",
            (resource_id,),
        ).fetchone()
    assert record is not None
    assert record[0] == "deleted" and record[1]
    assert (live_hub.root / "uploads" / record[2]).is_file()


def test_course_draft_quiz_publish_cover_and_failed_upload_recovery(
    admin_page, live_hub, journey_scratch: Path
):
    """Exercise course draft persistence, a failed upload, quiz normalization, and publish."""
    page = admin_page
    course_title = "Browser E2E Course"
    quiz_title = "Browser E2E Quiz"
    cover_path = journey_scratch / "cover.png"
    invalid_path = journey_scratch / "rejected.exe"
    cover_path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADUlEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
        )
    )
    invalid_path.write_bytes(b"not an accepted course file")

    page.goto(_url(live_hub, "/static/courses"))
    page.locator("#btn-createCourse").click()
    page.get_by_label("Course Title").fill(course_title)
    page.locator("#coverInput").set_input_files(str(cover_path))
    expect(page.locator("#coverPreview img")).to_be_visible()
    with page.expect_response(
        lambda response: response.url.endswith("/api/teacher/courses")
        and response.request.method == "POST"
    ) as created:
        page.locator("#btn-saveDraft").click()
    course_id = created.value.json()["id"]
    expect(_row(page, "courseTable", course_title)).to_be_visible()

    _row(page, "courseTable", course_title).locator(".js-edit-course").click()
    expect(page.locator("#courseEditorSection")).to_be_visible()
    expect(page.locator("#coverPreview img")).to_be_visible()
    page.locator("#btn-removeCover").click()
    expect(page.locator("#coverPreview img")).to_have_count(0)

    page.locator("#btn-addQuiz").click()
    expect(page.locator("#quizBuilderModal")).to_be_visible()
    page.locator("#quizTitle").fill(quiz_title)
    page.locator("#btn-addQuestion").click()
    page.get_by_label("Question Text").fill("Which colors are in this set?")
    page.get_by_label("Option 1").fill("Red")
    page.get_by_label("Option 3").fill("Blue")
    page.locator('#qOptionsList .q-correct-opt[data-optindex="2"]').check()
    page.locator("#btn-saveQuestion").click()
    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}/quiz")
        and response.request.method == "POST"
    ) as quiz_response:
        page.locator("#btn-saveQuiz").click()
    assert quiz_response.value.status == 200, quiz_response.value.text()
    quiz_resource_id = quiz_response.value.json()["id"]
    with closing(sqlite3.connect(live_hub.database)) as connection:
        quiz_record = connection.execute(
            "SELECT filename FROM course_resources WHERE id = ? AND course_id = ?",
            (quiz_resource_id, course_id),
        ).fetchone()
    assert quiz_record is not None
    quiz_path = live_hub.root / "uploads" / "courses" / course_id / quiz_record[0]
    expect(page.locator("#quizBuilderModal")).to_be_hidden()
    expect(_row(page, "courseResourceTable", quiz_title)).to_be_visible()

    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}")
        and response.request.method == "PUT"
    ):
        page.locator("#btn-saveDraft").click()
    expect(_row(page, "courseTable", course_title)).to_be_visible()
    page.reload()
    course_row = _row(page, "courseTable", course_title)
    expect(course_row).to_be_visible()
    course_row.locator(".js-edit-course").click()
    expect(page.locator("#coverPreview img")).to_have_count(0)
    expect(_row(page, "courseResourceTable", quiz_title)).to_be_visible()
    page.locator("#btn-addQuiz").click()
    expect(page.locator("#quizBuilderModal")).to_be_visible()
    expect(page.locator("#quizTitle")).to_have_value("")
    expect(page.locator('#quizQuestionList [data-qindex="0"]')).to_have_count(0)
    page.locator("#btn-closeQuizModal").click()

    page.locator("#btn-addResource").click()
    page.locator("#addResTitle").fill("Rejected staged file")
    page.locator("#addResFile").set_input_files(str(invalid_path))
    page.locator("#btn-confirmAddResource").click()
    expect(_row(page, "courseResourceTable", "Rejected staged file")).to_be_visible()
    with page.expect_response(
        lambda response: "/upload-resource" in response.url
        and response.request.method == "POST"
    ) as failed_upload:
        page.locator("#btn-publish").click()
    assert failed_upload.value.status == 400
    expect(page.locator("#courseEditorSection")).to_be_visible()
    expect(_row(page, "courseResourceTable", "Rejected staged file")).to_be_visible()
    course_detail = page.context.request.get(
        _url(live_hub, f"/api/teacher/courses/{course_id}")
    )
    assert course_detail.status == 200
    assert course_detail.json()["published"] == 0
    _row(page, "courseResourceTable", "Rejected staged file").get_by_role(
        "button", name="Remove"
    ).click()

    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}/publish")
        and response.request.method == "POST"
    ):
        page.locator("#btn-publish").click()
    page.reload()
    published_row = _row(page, "courseTable", course_title)
    expect(published_row).to_contain_text("Published")
    published_row.locator(".js-edit-course").click()
    expect(page.locator("#coverPreview img")).to_have_count(0)
    expect(_row(page, "courseResourceTable", quiz_title)).to_be_visible()
    stored_quiz = json.loads(quiz_path.read_text(encoding="utf-8"))["quiz"]
    question = stored_quiz["questions"][0]
    assert question["options"] == ["Red", "Blue"]
    assert question["correct_answer"] == 1


def test_flashcard_submission_approval_publishes_deck_after_reload(
    admin_page, live_hub
):
    """Create a pending student submission over HTTP and approve it in the teacher UI."""
    page = admin_page
    title = "Browser E2E Student Deck"
    request = page.context.request
    registered = request.post(
        _url(live_hub, "/register"),
        data={
            "username": "browser_e2e_student",
            "name": "Browser E2E Student",
            "password": "StudentPass123",
            "grade": "General",
        },
    )
    assert registered.status == 200, registered.text()
    student = registered.json()
    submitted = request.post(
        _url(live_hub, "/api/flashcards/submit"),
        headers={"Authorization": f"Bearer {student['token']}"},
        data={
            "title": title,
            "cards": [{"front": "Question", "back": "Answer"}],
        },
    )
    assert submitted.status == 200, submitted.text()
    submission_id = submitted.json()["id"]
    admin_login = request.post(
        _url(live_hub, "/token"),
        form={"username": "admin", "password": "lumina2026"},
    )
    assert admin_login.status == 200

    page.goto(_url(live_hub, "/static/flashcards"))
    submission_row = _row(page, "submissionTable", title)
    expect(submission_row).to_be_visible()
    expect(submission_row).to_contain_text("Pending")
    submission_row.get_by_role("button", name="Approve").click()
    expect(page.locator("#approveModal")).to_be_visible()
    with page.expect_response(
        lambda response: response.url.endswith(
            f"/api/teacher/flashcards/submissions/{submission_id}/approve"
        )
        and response.request.method == "POST"
    ):
        page.locator("#btn-confirmApprove").click()
    expect(_row(page, "submissionTable", title)).to_contain_text("Approved")
    expect(_row(page, "deckTable", title)).to_be_visible()

    page.reload()
    expect(_row(page, "submissionTable", title)).to_contain_text("Approved")
    deck_row = _row(page, "deckTable", title)
    deck_row.get_by_role("button", name="Edit").click()
    expect(page.locator("#deckEditorModal")).to_be_visible()
    card_row = page.locator("#cardsList .js-card-row")
    expect(card_row).to_have_count(1)
    expect(card_row.locator(".card-front")).to_have_value("Question")
    expect(card_row.locator(".card-back")).to_have_value("Answer")
