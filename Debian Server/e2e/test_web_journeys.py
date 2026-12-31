"""Real-browser teacher workflows against an isolated live hub process."""

from __future__ import annotations

import base64
from contextlib import closing
import json
import re
import sqlite3
from pathlib import Path

from playwright.sync_api import Page, expect

from tests.live_hub import ADMIN_PASSWORD


def _url(hub, path: str) -> str:
    """Join a hub origin to one app path without changing its query string."""
    return hub.url.rstrip("/") + "/" + path.lstrip("/")


def _goto(page: Page, hub, path: str) -> None:
    """Open a page and wait until its DOMContentLoaded initializer has run."""
    page.goto(_url(hub, path))
    page.wait_for_selector("html[data-page-ready]", state="attached")


def _row(page: Page, table_id: str, title: str):
    """Find a rendered table row by its meaningful title text."""
    return page.locator(f"#{table_id} tr").filter(has_text=title)


def test_teacher_login_history_logout_and_protected_revisit(
    journey_page, live_hub, chromium_browser
):
    """Exercise login history, logout protection, and default-admin recovery."""
    page = journey_page
    _goto(page, live_hub, "/welcome")

    page.route("**/token", lambda route: route.abort())
    page.locator("#username").fill("absentteacher")
    page.locator("#password").fill("WrongPass123")
    page.get_by_role("button", name="Sign In").click()
    expect(page.locator("#loginError")).to_be_visible()
    expect(page.locator("#loginError")).to_have_text(
        "Connection error. Check that the hub server is running."
    )
    page.evaluate("applyLanguage()")
    expect(page.locator("#loginError")).to_have_text(
        "Connection error. Check that the hub server is running."
    )
    page.unroute("**/token")

    page.locator("#btn-toggleWelcomeLang").click()
    page.get_by_role("button", name=re.compile("Français.*French")).press("Enter")
    expect(page.locator("html")).to_have_attribute("lang", "fr")
    page.locator("#btn-toggleWelcomeLang").click()
    page.get_by_role("button", name=re.compile("English.*English")).press("Space")
    expect(page.locator("html")).to_have_attribute("lang", "en")

    page.locator("#username").fill("absentteacher")
    page.locator("#password").fill("WrongPass123")
    page.get_by_role("button", name="Sign In").click()
    expect(page.locator("#loginError")).to_be_visible()
    expect(page.locator("#loginError")).to_have_text("Invalid credentials. Please try again.")

    admin_login = page.context.request.post(
        _url(live_hub, "/token"),
        form={"username": "admin", "password": ADMIN_PASSWORD},
    )
    assert admin_login.status == 200, admin_login.text()
    teacher_created = page.context.request.post(
        _url(live_hub, "/api/admin/create-teacher"),
        data={
            "username": "browser_role_teacher",
            "password": "TeacherRoleCheck!842",
            "name": "Browser Role Check",
        },
    )
    assert teacher_created.status == 200, teacher_created.text()
    page.context.clear_cookies()
    _goto(page, live_hub, "/welcome")
    page.locator("#username").fill("browser_role_teacher")
    page.locator("#password").fill("TeacherRoleCheck!842")
    page.get_by_role("button", name="Sign In").click()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))
    page.wait_for_function("sessionStorage.getItem('lumina-role') === 'teacher'")
    expect(page.locator("#nav-danger")).to_have_count(0)

    storage_state = page.context.storage_state()
    session_cookie = next(
        cookie for cookie in storage_state["cookies"]
        if cookie["name"] == "lumina_session"
    )
    assert session_cookie["expires"] > 0, (
        "The hub session cookie should survive browser restarts."
    )
    restarted_context = chromium_browser.new_context(
        storage_state=storage_state,
        viewport={"width": 1280, "height": 900},
        locale="en-US",
        ignore_https_errors=True,
    )
    try:
        restarted_page = restarted_context.new_page()
        restarted_page.route("**/whoami", lambda route: route.abort())
        with restarted_page.expect_request("**/whoami"):
            _goto(restarted_page, live_hub, "/static/index")
        assert restarted_page.evaluate("sessionStorage.getItem('lumina-role')") is None
        assert any(
            cookie["name"] == "lumina_session"
            for cookie in restarted_context.cookies(live_hub.url)
        )
        expect(restarted_page.locator("#nav-danger")).to_have_count(0)
    finally:
        restarted_context.close()

    page.context.clear_cookies()
    page.evaluate("sessionStorage.clear()")
    _goto(page, live_hub, "/welcome")

    page.locator("#username").fill("admin")
    page.locator("#password").fill("lumina2026")
    page.get_by_role("button", name="Sign In").click()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))
    expect(page.locator("#nav-danger")).to_be_visible()

    page.locator("#langPickerBtn").click()
    page.get_by_role("option", name=re.compile("Français.*French")).press("Enter")
    expect(page.locator("#langPickerLabel")).to_have_text("Français")
    page.locator("#langPickerBtn").click()
    page.get_by_role("option", name=re.compile("English.*English")).press("Space")
    expect(page.locator("#langPickerLabel")).to_have_text("English")

    page.locator("aside").get_by_role("link", name="Courses").click()
    expect(page.locator("#courseTable")).to_be_visible()
    page.go_back()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))
    expect(page.locator("#statStudents")).to_be_visible()
    page.go_forward()
    expect(page).to_have_url(re.compile(r".*/static/courses(?:\.html)?$"))
    expect(page.locator("#courseTable")).to_be_visible()

    recovery_admin = page.context.request.post(
        _url(live_hub, "/api/admin/create"),
        data={
            "username": "recovery-admin",
            "password": "RecoveryHelper!842",
            "name": "Recovery Admin",
            "department": "System",
        },
    )
    assert recovery_admin.status == 200, recovery_admin.text()

    page.locator("aside").get_by_role("link", name="Log out").click()
    expect(page).to_have_url(re.compile(r".*/welcome(?:\.html)?$"))
    _goto(page, live_hub, "/static/courses")
    expect(page.locator("#errorTitle")).to_have_text("Session Expired")
    page.evaluate("applyLanguage()")
    expect(page.locator("#errorTitle")).to_have_text("Session Expired")

    _goto(page, live_hub, "/welcome")
    page.locator("#username").fill("recovery-admin")
    page.locator("#password").fill("RecoveryHelper!842")
    page.get_by_role("button", name="Sign In").click()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))

    page.locator("aside").get_by_role("link", name="Settings").click()
    admin_card = page.locator("#defaultAdminCard")
    expect(admin_card).to_be_visible()
    disable_button = page.get_by_role("button", name="Disable Default Admin")
    with page.expect_response(
        lambda response: response.url.endswith("/teacher/disable-default-admin")
        and response.request.method == "POST"
    ) as disabled:
        disable_button.click()
        page.get_by_role("dialog").get_by_role("button", name="Disable").click()
    assert disabled.value.status == 200, disabled.value.text()
    enable_button = page.get_by_role("button", name="Re-enable Default Admin")
    expect(enable_button).to_be_visible()

    chosen_password = "RecoveredAdmin!842"
    enable_button.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Password").fill(chosen_password)
    with page.expect_response(
        lambda response: response.url.endswith("/teacher/enable-default-admin")
        and response.request.method == "POST"
    ) as enabled:
        dialog.get_by_role("button", name="Re-enable").click()
    assert enabled.value.status == 200, enabled.value.text()
    expect(enable_button).not_to_be_visible()
    expect(disable_button).to_be_visible()

    page.locator("aside").get_by_role("link", name="Log out").click()
    expect(page).to_have_url(re.compile(r".*/welcome(?:\.html)?$"))
    page.locator("#username").fill("admin")
    page.locator("#password").fill(chosen_password)
    page.get_by_role("button", name="Sign In").click()
    expect(page).to_have_url(re.compile(r".*/static/index(?:\.html)?$"))
    expect(page.locator("#statStudents")).to_be_visible()


def test_resource_upload_edit_soft_delete_survives_reload(
    admin_page, live_hub, journey_scratch: Path
):
    """Upload and edit a resource, then verify its soft-delete boundary."""
    page = admin_page
    original_title = "Browser E2E Resource"
    edited_title = "Browser E2E Resource Edited"
    upload_grade = "Browser Class 1 & 2"
    grade_created = page.context.request.post(
        _url(live_hub, "/grades"), data={"name": upload_grade}
    )
    assert grade_created.status == 200, grade_created.text()
    resource_path = journey_scratch / "browser-resource.txt"
    resource_path.write_text("Live browser upload test content.\n", encoding="utf-8")

    _goto(page, live_hub, "/static/manage-content")
    expect(page.locator("#gradeSelect")).to_contain_text(upload_grade)
    page.locator("#btn-openUploadModal").click()
    page.locator("#title").fill(original_title)
    page.locator("#gradeSelect").select_option(label=upload_grade)
    page.locator("#file").set_input_files(str(resource_path))
    with page.expect_response(
        lambda response: "/teacher/upload" in response.url
        and response.request.method == "POST"
    ) as uploaded:
        page.locator("#btn-upload").click()
    assert uploaded.value.status == 200, uploaded.value.text()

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
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()
    expect(resource_row).to_be_visible()
    resource_row.get_by_role("button", name="Delete").click()
    resource_delete_pattern = re.compile(
        re.escape(_url(live_hub, f"/teacher/resources/{resource_id}")) + r"$"
    )

    def drop_resource_delete_response(route):
        assert route.fetch().status == 200
        route.abort()

    page.route(resource_delete_pattern, drop_resource_delete_response)
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/resources")
        and response.request.method == "GET"
    ) as refreshed_resources:
        page.locator("#confirmConfirmBtn").click()
    assert refreshed_resources.value.status == 200, refreshed_resources.value.text()
    expect(_row(page, "resourceTable", edited_title)).to_have_count(0)
    expect(page.locator("#globalToastContainer")).to_contain_text(
        f'Resource "{edited_title}" deleted.'
    )
    page.unroute(resource_delete_pattern)
    page.reload()
    expect(_row(page, "resourceTable", edited_title)).to_have_count(0)

    with closing(sqlite3.connect(live_hub.database)) as connection:
        record = connection.execute(
            "SELECT status, deleted_at, filename, grade FROM resources WHERE id = ?",
            (resource_id,),
        ).fetchone()
    assert record is not None
    assert record[0] == "deleted" and record[1]
    assert (live_hub.root / "uploads" / record[2]).is_file()
    assert record[3] == upload_grade

    topic_name = "Browser E2E Lost Response Topic"
    topic_created = page.context.request.post(
        _url(live_hub, "/teacher/resource-topics"),
        data={"subject": "General", "name": topic_name},
    )
    assert topic_created.status == 200, topic_created.text()
    page.reload()
    topic_row = _row(page, "topicTable", topic_name)
    expect(topic_row).to_be_visible()
    topic_id = topic_created.json()["id"]
    delete_pattern = re.compile(
        re.escape(_url(live_hub, f"/teacher/resource-topics/{topic_id}")) + r"\?.*"
    )

    def drop_delete_response(route):
        assert route.fetch().status == 200
        route.abort()

    page.route(delete_pattern, drop_delete_response)
    topic_row.get_by_role("button", name="Delete").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    with page.expect_response(
        lambda response: response.url.split("?", 1)[0].endswith("/teacher/resource-topics")
        and response.request.method == "GET"
    ):
        page.locator("#confirmConfirmBtn").click()
    expect(_row(page, "topicTable", topic_name)).to_have_count(0)
    expect(page.locator("#topicNotif")).to_be_visible()
    expect(page.locator("#topicNotif")).to_contain_text(topic_name)


def test_admin_updates_class_subject_and_removes_a_student(admin_page, live_hub):
    """Administrator changes persist and destructive table actions reach the hub."""
    page = admin_page
    _goto(page, live_hub, "/static/manage-danger")
    page.locator("#btn-addGrade").click()
    page.get_by_label("Grade Name", exact=True).filter(visible=True).fill("Browser class")
    page.locator("#btn-confirmAddGrade").click()
    _row(page, "gradeDangerTable", "Browser class").get_by_role("button", name="Edit").click()
    page.locator("#editGradeName").fill("Updated class")
    page.locator("#editGradeModal").get_by_role("button", name="Save", exact=True).click()
    expect(_row(page, "gradeDangerTable", "Updated class")).to_be_visible()

    page.locator("#btn-addDangerSubject").click()
    page.locator("#addSubjectModal").get_by_label("Subject Name", exact=True).fill("Browser subject")
    page.locator("#modalSubjectClass").select_option(label="Updated class")
    page.locator("#btn-confirmAddSubject").click()
    _row(page, "subjectDangerTable", "Browser subject").get_by_role("button", name="Edit").click()
    page.locator("#editSubjectName").fill("Updated subject")
    page.locator("#editSubjectModal").get_by_role("button", name="Save", exact=True).click()
    expect(_row(page, "subjectDangerTable", "Updated subject")).to_be_visible()

    page.locator("#btn-openCreateStudentModal").click()
    page.locator("#modalStudentName").fill("Browser student")
    page.locator("#modalStudentUsername").fill("browser-student")
    page.locator("#modalStudentPwd").fill("StudentPassword!842")
    page.locator("#modalStudentGrade").select_option(label="Updated class")
    page.locator("#createModalConfirmBtn").click()
    expect(_row(page, "studentDangerTable", "Browser student")).to_be_visible()
    page.reload()
    expect(_row(page, "gradeDangerTable", "Updated class")).to_be_visible()
    expect(_row(page, "subjectDangerTable", "Updated subject")).to_be_visible()
    subject_row = _row(page, "subjectDangerTable", "Updated subject")
    subject_id = subject_row.locator(".js-danger-delete-subject").get_attribute("data-subject-id")
    assert subject_id
    delete_pattern = re.compile(
        re.escape(_url(live_hub, f"/teacher/subjects/{subject_id}")) + r"$"
    )

    def drop_subject_delete_response(route):
        assert route.fetch().status == 200
        route.abort()

    page.route(delete_pattern, drop_subject_delete_response)
    subject_row.get_by_role("button", name="Delete", exact=True).click()
    with page.expect_response(lambda response:
        response.url.split("?", 1)[0].endswith("/subjects") and response.request.method == "GET") as refreshed_subjects:
        page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
    assert refreshed_subjects.value.status == 200, refreshed_subjects.value.text()
    expect(_row(page, "subjectDangerTable", "Updated subject")).to_have_count(0)
    expect(page.locator("#subjectDangerNotif")).to_contain_text("Subject deleted.")
    page.unroute(delete_pattern)

    student_row = _row(page, "studentDangerTable", "Browser student")
    student_id = student_row.locator(".js-danger-delete-student").get_attribute("data-student-id")
    assert student_id
    student_row.get_by_role("button", name="Delete", exact=True).click()
    with page.expect_response(lambda response:
        response.url.endswith(f"/teacher/scholars/{student_id}") and response.request.method == "DELETE") as deleted:
        page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
    assert deleted.value.status == 200, deleted.value.text()
    page.reload()
    expect(_row(page, "studentDangerTable", "Browser student")).to_have_count(0)


def test_course_draft_quiz_publish_cover_and_failed_upload_recovery(
    admin_page, live_hub, student_api, journey_scratch: Path
):
    """Exercise course drafts, related links, uploads, quiz normalization, and publish."""
    page = admin_page
    course_title = "Browser E2E Course"
    quiz_title = "Browser E2E Quiz"
    related_title = "Browser E2E Related Course"
    request = page.context.request
    custom_grade = "Browser Class 1 & 2"
    custom_grade_created = request.post(
        _url(live_hub, "/grades"), data={"name": custom_grade}
    )
    assert custom_grade_created.status == 200, custom_grade_created.text()
    grade_9_created = request.post(
        _url(live_hub, "/grades"), data={"name": "Grade 9"}
    )
    assert grade_9_created.status == 200, grade_9_created.text()
    related_course = request.post(
        _url(live_hub, "/api/teacher/courses"),
        data={
            "title": related_title,
            "description": "Related course used by the browser journey.",
            "subject": "General",
            "grade": 0,
            "language": "en",
        },
    )
    assert related_course.status == 200, related_course.text()
    related_course_id = related_course.json()["id"]
    with closing(sqlite3.connect(live_hub.database)) as connection:
        connection.execute(
            "INSERT INTO course_resources (id, course_id, resource_type, title, position) "
            "VALUES (?, ?, 'textbook', 'Related course resource', 0)",
            (f"RES-{related_course_id}", related_course_id),
        )
        connection.commit()
    related_published = request.put(
        _url(live_hub, f"/api/teacher/courses/{related_course_id}"),
        data={
            "title": related_title,
            "description": "Related course used by the browser journey.",
            "subject": "General",
            "grade": 0,
            "language": "en",
            "status": "published",
        },
    )
    assert related_published.status == 200, related_published.text()
    assert related_published.json()["published"] == 1

    cover_path = journey_scratch / "cover.png"
    invalid_path = journey_scratch / "rejected.exe"
    cover_path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADUlEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
        )
    )
    invalid_path.write_bytes(b"not an accepted course file")

    _goto(page, live_hub, "/static/courses")
    page.locator("#btn-createCourse").click()
    page.get_by_label("Course Title").fill(course_title)
    expect(page.locator('#courseGrade option').filter(has_text=custom_grade)).to_have_count(0)
    expect(page.locator('#courseGrade option[value="12"]')).to_have_count(0)
    page.locator("#courseGrade").select_option(label="Grade 9")
    expect(page.locator("#courseGrade")).to_have_value("9")
    page.locator("#coverInput").set_input_files(str(cover_path))
    expect(page.locator("#coverPreview img")).to_be_visible()
    with page.expect_response(
        lambda response: response.url.endswith("/api/teacher/courses")
        and response.request.method == "POST"
    ) as created:
        page.locator("#btn-saveDraft").click()
    course_id = created.value.json()["id"]
    persisted_grade = request.get(
        _url(live_hub, f"/api/teacher/courses/{course_id}")
    )
    assert persisted_grade.status == 200, persisted_grade.text()
    assert persisted_grade.json()["grade"] == "9"
    expect(_row(page, "courseTable", course_title)).to_be_visible()

    _row(page, "courseTable", course_title).locator(".js-edit-course").click()
    expect(page.locator("#courseEditorSection")).to_be_visible()
    expect(page.locator("#coverPreview img")).to_be_visible()

    chapter_title = "Browser E2E Lost Chapter Response"
    page.locator("#btn-addChapter").click()
    page.locator("#chapterTitle").fill(chapter_title)
    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}/topics")
        and response.request.method == "POST"
    ) as created_chapter:
        page.locator("#btn-saveChapter").click()
    assert created_chapter.value.status == 200, created_chapter.value.text()
    chapter_id = created_chapter.value.json()["id"]
    chapter_row = page.locator(f'#chapterList .chapter-item[data-topic-id="{chapter_id}"]')
    expect(chapter_row).to_be_visible()
    delete_pattern = re.compile(
        re.escape(_url(live_hub, f"/api/teacher/courses/{course_id}/topics/{chapter_id}"))
        + r"\?.*"
    )

    def drop_chapter_delete_response(route):
        assert route.fetch().status == 200
        route.abort()

    page.route(delete_pattern, drop_chapter_delete_response)
    chapter_row.locator(".js-delete-chapter").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}")
        and response.request.method == "GET"
    ) as reconciled_course:
        page.locator("#confirmConfirmBtn").click()
    assert reconciled_course.value.status == 200, reconciled_course.value.text()
    expect(chapter_row).to_have_count(0)
    assert all(topic["id"] != chapter_id for topic in reconciled_course.value.json()["topics"])
    expect(page.locator("#globalToastContainer").get_by_text("Connection error.", exact=True)).to_have_count(0)
    page.unroute(delete_pattern)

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

    page.locator("#similarSearch").fill(related_title)
    related_option = page.locator(
        f'#similarDropdown .js-similar-option[data-course-id="{related_course_id}"]'
    )
    expect(related_option).to_be_visible()
    related_option.click()
    related_chip = page.locator(
        f'#linkedCourses .js-remove-similar[data-course-id="{related_course_id}"]'
    )
    expect(related_chip).to_be_visible()
    with page.expect_response(
        lambda response: response.url.endswith(
            f"/api/teacher/courses/{course_id}/similar"
        )
        and response.request.method == "POST"
    ) as related_saved:
        with page.expect_response(
            lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}")
            and response.request.method == "PUT"
            and response.request.post_data_json.get("status") == "published"
        ) as published:
            page.locator("#btn-publish").click()
    assert related_saved.value.status == 200, related_saved.value.text()
    assert published.value.status == 200
    assert published.value.json()["published"] == 1
    page.reload()
    published_row = _row(page, "courseTable", course_title)
    expect(published_row).to_contain_text("Published")
    published_row.locator(".js-edit-course").click()
    expect(page.locator("#coverPreview img")).to_have_count(0)
    expect(_row(page, "courseResourceTable", quiz_title)).to_be_visible()
    related_chip = page.locator(
        f'#linkedCourses .js-remove-similar[data-course-id="{related_course_id}"]'
    )
    expect(related_chip).to_be_visible()

    related_chip.click()
    with page.expect_response(
        lambda response: response.url.endswith(
            f"/api/teacher/courses/{course_id}/similar/{related_course_id}"
        )
        and response.request.method == "DELETE"
    ) as related_removed:
        with page.expect_response(
            lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}")
            and response.request.method == "PUT"
            and response.request.post_data_json.get("status") == "draft"
        ) as saved_as_draft:
            page.locator("#btn-saveDraft").click()
    assert related_removed.value.status == 200, related_removed.value.text()
    assert saved_as_draft.value.status == 200, saved_as_draft.value.text()
    draft_row = _row(page, "courseTable", course_title)
    expect(draft_row).to_contain_text("Draft")
    page.reload()
    draft_row = _row(page, "courseTable", course_title)
    expect(draft_row).to_be_visible()
    draft_row.locator(".js-edit-course").click()
    # Wait for the editor load so it cannot overwrite the revised title.
    expect(page.locator("#courseTitle")).to_have_value(course_title)
    expect(
        page.locator(
            f'#linkedCourses .js-remove-similar[data-course-id="{related_course_id}"]'
        )
    ).to_have_count(0)

    revised_title = "Browser E2E Course Revised"
    page.locator("#courseTitle").fill(revised_title)
    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/courses/{course_id}")
        and response.request.method == "PUT"
        and response.request.post_data_json.get("status") == "published"
    ) as republished:
        page.locator("#btn-publish").click()
    assert republished.value.status == 200, republished.value.text()
    assert republished.value.json()["published"] == 1
    expect(_row(page, "courseTable", revised_title)).to_contain_text("Published")

    persisted = page.context.request.get(
        _url(live_hub, f"/api/teacher/courses/{course_id}")
    )
    assert persisted.status == 200
    assert persisted.json()["title"] == revised_title
    assert persisted.json()["published"] == 1

    student = student_api.post(
        _url(live_hub, "/register"),
        data={
            "username": "browser_e2e_course_student",
            "name": "Browser E2E Course Student",
            "password": "StudentPass123",
            "grade": "General",
        },
    )
    assert student.status == 200, student.text()
    student_headers = {"Authorization": f"Bearer {student.json()['token']}"}
    student_catalog = student_api.get(
        _url(live_hub, "/api/courses"), headers=student_headers
    )
    assert student_catalog.status == 200, student_catalog.text()
    assert any(
        item["id"] == course_id and item["title"] == revised_title
        for item in student_catalog.json()["items"]
    )
    enrolled = student_api.post(
        _url(live_hub, f"/api/courses/{course_id}/enroll"), headers=student_headers
    )
    assert enrolled.ok, enrolled.text()
    quiz = student_api.get(
        _url(live_hub, f"/api/courses/{course_id}/quiz/{quiz_resource_id}"),
        headers=student_headers,
    ).json()["quiz"]
    graded = student_api.post(
        _url(live_hub, f"/api/courses/{course_id}/quiz/{quiz_resource_id}/submit"),
        headers=student_headers,
        data={"attempt_id": "browser-course-attempt", "answers_json": json.dumps({
            "answers": {"0": {"question_id": quiz["questions"][0]["id"], "answer": "Blue"}}
        })},
    )
    assert graded.ok, graded.text()
    assert graded.json()["score"] == 1

    _goto(page, live_hub, "/static/courses")
    course_row = _row(page, "courseTable", revised_title)
    expect(course_row).to_be_visible()
    course_delete_pattern = re.compile(
        re.escape(_url(live_hub, f"/api/teacher/courses/{course_id}")) + r"$"
    )

    def drop_course_delete_response(route):
        assert route.fetch().status == 200
        route.abort()

    page.route(course_delete_pattern, drop_course_delete_response)
    course_row.locator(".js-delete-course").click()
    with page.expect_response(
        lambda response: response.url == _url(live_hub, "/api/teacher/courses")
        and response.request.method == "GET"
    ) as refreshed_courses:
        page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
    assert refreshed_courses.value.status == 200, refreshed_courses.value.text()
    expect(_row(page, "courseTable", revised_title)).to_have_count(0)
    expect(page.locator("#globalToastContainer")).to_contain_text("Course deleted.")
    page.unroute(course_delete_pattern)


def test_standalone_quiz_edit_preserves_previous_attempt(admin_page, live_hub, student_api):
    """Create and revise a quiz in the portal without rewriting a student's grade."""
    page = admin_page
    request = student_api
    title = "Browser standalone quiz"
    _goto(page, live_hub, "/static/manage-content")
    page.locator("#btn-openUploadModal").click()
    page.locator("#title").fill(title)
    page.get_by_label("Category", exact=True).click()
    page.get_by_role("option", name="Quiz", exact=True).click()
    page.get_by_role("button", name="Open Quiz Builder").click()
    page.locator("#btn-addQuestion").click()
    page.get_by_label("Question Text").fill("What is two plus two?")
    page.get_by_label("Option 1", exact=True).fill("4")
    page.get_by_label("Option 3", exact=True).fill("5")
    page.locator('#qOptionsList .q-correct-opt[data-optindex="0"]').check()
    page.locator("#btn-saveQuestion").click()
    with page.expect_response(
        lambda response: response.url.endswith("/api/teacher/quiz-resource")
        and response.request.method == "POST"
    ) as created:
        page.get_by_role("button", name="Save Quiz", exact=True).click()
    assert created.value.ok, created.value.text()
    resource_id = created.value.json()["id"]
    expect(_row(page, "resourceTable", title)).to_be_visible()

    student = request.post(_url(live_hub, "/register"), data={
        "username": "browser-standalone-student", "password": "StudentPass123", "grade": "9",
    })
    assert student.ok, student.text()
    auth = {"Authorization": f"Bearer {student.json()['token']}"}
    quiz_url = _url(live_hub, f"/api/quiz-resource/{resource_id}")
    original = request.get(quiz_url, headers=auth).json()["quiz"]
    answer = json.dumps({"answers": {"0": {
        "question_id": original["questions"][0]["id"], "answer": "4",
    }}})
    attempt = {"attempt_id": "browser-original-attempt", "quiz_version": original["quiz_version"],
               "answers_json": answer}
    submitted = request.post(quiz_url + "/submit", headers=auth, data=attempt)
    assert submitted.ok, submitted.text()
    assert submitted.json()["score"] == 1

    page.reload()
    _row(page, "resourceTable", title).get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Edit Quiz", exact=True).click()
    expect(page.locator("#quizTitle")).to_have_value(title)
    page.locator("#quizQuestionList").get_by_role("button", name="Edit", exact=True).click()
    page.locator('#qOptionsList .q-correct-opt[data-optindex="1"]').check()
    page.locator("#btn-saveQuestion").click()
    with page.expect_response(
        lambda response: response.url.endswith(f"/api/teacher/quiz-resource/{resource_id}")
        and response.request.method == "PUT"
    ) as edited:
        page.get_by_role("button", name="Save Quiz", exact=True).click()
    assert edited.value.ok, edited.value.text()
    page.reload()
    revised = request.get(quiz_url, headers=auth).json()["quiz"]
    assert revised["quiz_version"] > original["quiz_version"]
    replayed = request.post(quiz_url + "/submit", headers=auth, data=attempt)
    assert replayed.ok, replayed.text()
    assert replayed.json()["score"] == 1
    updated_attempt = dict(attempt, attempt_id="browser-revised-attempt", quiz_version=revised["quiz_version"])
    graded = request.post(quiz_url + "/submit", headers=auth, data=updated_attempt)
    assert graded.ok, graded.text()
    assert graded.json()["score"] == 0


def test_flashcard_submission_approval_publishes_deck_after_reload(
    admin_page, live_hub, student_api
):
    """Create a pending student submission over HTTP and approve it in the teacher UI."""
    page = admin_page
    title = "Browser E2E Student Deck"
    request = student_api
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

    _goto(page, live_hub, "/static/flashcards")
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

    deck_id = deck_row.locator(".js-edit-deck").get_attribute("data-deck-id")
    assert deck_id
    revised_title = title + " Revised"
    revised_cards = [{"front": "Revised question", "back": "Revised answer"}]
    page.locator("#deckTitle").fill(revised_title)
    card_row.locator(".card-front").fill(revised_cards[0]["front"])
    card_row.locator(".card-back").fill(revised_cards[0]["back"])
    with page.expect_response(
        lambda response: response.url.endswith(
            f"/api/teacher/flashcards/decks/{deck_id}"
        )
        and response.request.method == "PUT"
    ) as edited:
        page.locator("#btn-saveDeck").click()
    assert edited.value.status == 200, edited.value.text()
    assert edited.value.request.post_data_json["cards"] == revised_cards
    expect(_row(page, "deckTable", revised_title)).to_contain_text("1 cards")

    new_title = "Browser E2E Teacher Deck"
    new_cards = [{"front": "New question", "back": "New answer"}]
    page.locator("#btn-newDeck").click()
    page.locator("#deckTitle").fill(new_title)
    page.locator("#btn-addCard").click()
    new_card_row = page.locator("#cardsList .js-card-row").first
    new_card_row.locator(".card-front").fill(new_cards[0]["front"])
    new_card_row.locator(".card-back").fill(new_cards[0]["back"])
    with page.expect_response(
        lambda response: response.url.endswith("/api/teacher/flashcards/decks")
        and response.request.method == "POST"
    ) as created:
        page.locator("#btn-saveDeck").click()
    assert created.value.status == 200, created.value.text()
    assert created.value.request.post_data_json["cards"] == new_cards
    expect(_row(page, "deckTable", new_title)).to_contain_text("1 cards")
    deck_row = _row(page, "deckTable", new_title)
    deck_id = deck_row.locator(".js-delete-deck").get_attribute("data-deck-id")
    assert deck_id
    deck_delete_pattern = re.compile(
        re.escape(_url(live_hub, f"/api/teacher/flashcards/decks/{deck_id}")) + r"$"
    )

    def drop_deck_delete_response(route):
        assert route.fetch().status == 200
        route.abort()

    page.route(deck_delete_pattern, drop_deck_delete_response)
    deck_row.locator(".js-delete-deck").click()
    with page.expect_response(
        lambda response: response.url == _url(live_hub, "/api/teacher/flashcards/decks")
        and response.request.method == "GET"
    ) as refreshed_decks:
        page.locator("#confirmConfirmBtn").click()
    assert refreshed_decks.value.status == 200, refreshed_decks.value.text()
    expect(_row(page, "deckTable", new_title)).to_have_count(0)
    expect(page.locator("#globalToastContainer")).to_contain_text("Deck deleted.")
    page.unroute(deck_delete_pattern)
