# i18n Translation Debt Tracker

Tracks keys present in English source (`app_en.arb`, `en.json`) that are missing or need translation review. The last full value audit was 2026-09-16. Locale-key parity was checked on 2026-10-17: 785 web keys and 431 Flutter keys matched in all five non-English locales. Re-checked 2026-11-12: 785 web keys unchanged; 435 Flutter keys (1 new) matched in all five non-English locales. Re-checked 2026-12-07: 802 web keys (17 new first-run checklist keys); 446 Flutter keys (the 435 figure in earlier notes was stale). A repair pass the same day rewrote 47 corrupted or stale web values across 19 keys in five locales (student-guide bodies, delete confirmations, empty states); those are machine-assisted drafts awaiting native-speaker review. Re-checked 2026-12-28: 851 web keys matched in all five non-English locales; the 48 new `settings.global_*` keys for the admin Global Access card are machine-assisted drafts awaiting native-speaker review. Re-checked 2026-12-28: 859 web keys matched in all five non-English locales; the 8 new `settings.video_compression_*` keys for the admin Video Compression card are machine-assisted drafts awaiting native-speaker review. Re-checked 2026-12-29: 904 web keys matched in all five non-English locales; the 35 new `settings.wifi_uplink_*` keys for the admin WiFi Network card and `settings.wifi_band_hotspot_only` are machine-assisted drafts awaiting native-speaker review. No full native-speaker translation-quality audit was performed. Non-English values for 162 web keys and 42 ARB keys are machine-drafted and await native-speaker review.

## Summary

| Surface | Key count | Debt |
|----------|-----------|-------|
| Web (`static/lang/*.json`: en, hi, kn, fr, ta, te) | 904 each | 0 missing; 162 keys have drafts pending review: `settings.wifi_uplink_*` (35 keys, added 2026-12-29), `settings.wifi_band_hotspot_only` (added 2026-12-29), `settings.global_*` (48 keys, added 2026-12-28), `settings.video_compression_*` (17 keys, added 2026-12-28), `sg.app_body`, `help.troubleshooting_body`, `welcome.guide.getting_started_body`, `welcome.guide.troubleshooting_body`, `welcome.download_32bit` (added 2026-12-28), the two admin re-enable messages, `flashcards.deck_deleted`, the 17 `setup.*` checklist keys, plus 19 keys repaired on 2026-12-07 (47 values: `sg.*` guide bodies, delete/transfer confirmations, empty states); 12 French teacher-portal keys are identical-by-language (see below) |
| Flutter (`app_xx.arb`: en, hi, kn, fr, ta, te) | 446 each | 0 missing; 42 keys per language are machine-assisted drafts pending native-speaker review |

---

## Web JSON (static/lang/*.json): PARTIAL

All 904 web keys were present in all 6 files in the 2026-12-29 parity check; the 35 `settings.wifi_uplink_*` keys, `settings.wifi_band_hotspot_only`, the 48 `settings.global_*` keys, the 17 `settings.video_compression_*` keys, and `welcome.download_32bit` are machine-assisted drafts in the five non-English locales awaiting native-speaker review. Values intentionally identical to English:

| Category | Examples |
|----------|----------|
| Brand names | `Kiwix`, `Lumina Hub`, `Student Guide \| Lumina Hub` (`sg.page_title`), `Lumina Hub v1.0` (`index.server_version`) |
| English acronyms | `PYQ` |
| Universal unit symbols | `GB`, `%`, `{percent}%`, `N/A` (`index.uptime_na`), `IP` (`settings.log.ip`) |
| Words identical in French | `Description` (`courses.editor_desc_label`), `Info` (`settings.severity_info`), `Document`/`Image`/`Archive` (resource type picker), `Actions` (table headers), `Questions`/`Options` (quiz builder), `Q{n}`/`Option {n}` (quiz preview/placeholders), `Minutes`, `Quiz`, `Menu` |
| Symbol labels | `Globe`/`Microscope`/`Code` (`danger.symbol.*`) |

### Outstanding web debt

**Web translation drafts pending native-speaker review:**

| # | Key | Screen | Languages |
|---|-----|--------|-----------|
| 1 | `sg.app_body` | Student guide ("What is Project Lumina?" section body) | hi, kn, fr, ta, te (translated 2026-09-16, unreviewed) |
| 2 | `settings.confirm.enable_admin_body` | Settings (default-admin re-enable confirmation) | hi, kn, fr, ta, te (wording corrected 2026-10-11; machine-drafted, review pending) |
| 3 | `settings.notif.admin_enabled` | Settings (default-admin re-enable notice) | hi, kn, fr, ta, te (wording corrected 2026-10-11; machine-drafted, review pending) |
| 4 | `help.troubleshooting_body` | Help/troubleshooting (admin reset and app-slow guidance) | hi, kn, fr, ta, te (reset wording corrected; machine-drafted, review pending) |
| 5 | `welcome.guide.getting_started_body` | Welcome guide (student certificate and warning instructions) | hi, kn, fr, ta, te (instructions corrected; machine-drafted, review pending) |
| 6 | `welcome.guide.troubleshooting_body` | Welcome guide troubleshooting (HTTPS and app-slow guidance) | hi, kn, fr, ta, te (instructions corrected; machine-drafted, review pending) |
| 7 | `flashcards.deck_deleted` | Teacher flashcard library (notice after deleting a deck) | hi, kn, fr, ta, te (machine-drafted, review pending; local `development` branch, no PR) |
| 8 | `setup.*` (17 keys) | Admin dashboard first-run checklist (title, progress, four steps, button labels, screen-reader done status) | hi, kn, fr, ta, te (machine-drafted 2026-12-06, review pending; local `development` branch, no PR) |

| 9 | `sg.browse_body`, `sg.download_body`, `sg.flash_body`, `sg.quiz_body`, `sg.profile_body`, `sg.tips_body`, `sg.profile_title`, `sg.back`, `sg.lang_aria`, `content.topics_delete_confirm`, `danger.confirm.delete_subject`, `danger.confirm.delete_grade`, `danger.confirm.force_reset_student`, `students_none_registered`, `danger.transfer.select_target`, `courses.empty`, `content.notif.pwd_updated`, `danger.error.grade_create_failed`, `error_access_denied_message` (19 keys) | Student guide bodies, delete/transfer confirmations, empty states | hi, kn, fr, ta, te (47 values repaired 2026-12-07: removed mojibake, foreign-script contamination, truncated sentences, stale wording; machine-assisted rewrite, review pending; local `development` branch, no PR) |

| 10 | `settings.global_*` (48 keys) | Settings (Global Access / remote access admin card) | hi, kn, fr, ta, te (machine-drafted 2026-12-28, review pending; French `settings.global_col_actions` is intentionally `Actions`) |

| 11 | `settings.video_compression_*` (17 keys) | Settings (Video Compression admin card, incl. retroactive compress existing videos) | hi, kn, fr, ta, te (machine-drafted 2026-12-28, review pending) |
| 12 | `settings.wifi_uplink_*` (35 keys) | Settings (WiFi Network admin card: status, scan, join network, return to hotspot) | hi, kn, fr, ta, te (machine-drafted 2026-12-29, review pending) |
| 13 | `settings.wifi_band_hotspot_only` | Settings (WiFi Band card: notice shown when hub is connected to another WiFi network) | hi, kn, fr, ta, te (machine-drafted 2026-12-29, review pending) |

Total outstanding: 24 keys × 5 languages = 120 draft values from earlier batches, plus 47 repaired values across 19 keys (2026-12-07) = 167 unreviewed draft values, plus 48 `settings.global_*` keys added 2026-12-28 (240 draft values), plus 17 `settings.video_compression_*` keys added 2026-12-28 (85 draft values), plus 35 `settings.wifi_uplink_*` keys added 2026-12-29 (175 draft values), plus `settings.wifi_band_hotspot_only` added 2026-12-29 (5 draft values) = 672 unreviewed draft values. (The 12 French teacher-portal keys previously listed here are spelled identically in French and moved to the intentional list above.)

**Note:** resource upload language metadata accepts only `en`, `hi`, `kn`, `fr` — Tamil/Telugu UI exists but is not yet an upload language option. API error strings remain English-only.

---

## Flutter ARB (app_hi/kn/fr/ta/te.arb): 42 MT drafts pending native review

The 42 keys below were added to all 6 ARB files. The 2026-12-07 parity check found 446 keys in each file.
English is the source; hi/kn/fr/ta/te values are careful machine-assisted drafts flagged
with `"x_machine_translated": true` inside each `@key` block of the non-English files.
The original 19 (flashcard review, deck editor, first-login tour, added 2026-08-21) are
joined by 19 more from recent batches (course save/download, unenroll, saved courses,
flashcard reset), 3 more from the 2026-11 audit-fix batch (bookmark-toggle failure,
bulk download notifications), and `sessionEndedNotice` from the 2026-11-12 forced-sign-out
fix. Native speaker review REQUIRED before they can be considered resolved.
Brand names (EduMesh) and WiFi stay untranslated everywhere.

| # | Key | Screen |
|---|-----|--------|
| 1 | `flashcardTitleRequired` | Deck editor (title validation) |
| 2 | `flashcardSubjectOptional` | Deck editor |
| 3 | `flashcardCreateDeck` | New-deck screen |
| 4 | `flashcardAgainDesc` | Flashcard review |
| 5 | `flashcardHardDesc` | Flashcard review |
| 6 | `flashcardGoodDesc` | Flashcard review |
| 7 | `flashcardEasyDesc` | Flashcard review |
| 8 | `flashcardNextInDays` | Flashcard review |
| 9 | `tourSkip` | First-login tour |
| 10 | `tourNext` | First-login tour |
| 11 | `tourGetStarted` | First-login tour |
| 12 | `tourTitleWelcome` | First-login tour (welcome slide) |
| 13 | `tourBodyWelcome` | First-login tour (welcome slide) |
| 14 | `tourTitleOffline` | First-login tour (offline slide) |
| 15 | `tourBodyOffline` | First-login tour (offline slide) |
| 16 | `tourTitleProgress` | First-login tour (progress slide) |
| 17 | `tourBodyProgress` | First-login tour (progress slide) |
| 18 | `tourTitleLanguage` | First-login tour (language slide) |
| 19 | `tourBodyLanguage` | First-login tour (language slide) |
| 20 | `browseDownloadCourse` | Browse course card (download action) |
| 21 | `courseDownloadEmpty` | Course download (empty state) |
| 22 | `courseSave` | Course save action |
| 23 | `courseUnsave` | Course unsave action |
| 24 | `flashcardProgressReset` | Flashcard progress reset |
| 25 | `flashcardResetProgress` | Flashcard reset action |
| 26 | `flashcardResetProgressConfirm` | Flashcard reset confirmation |
| 27 | `flashcardRestartAll` | Flashcard restart-all action |
| 28 | `flashcardRestartAllConfirm` | Flashcard restart-all confirmation |
| 29 | `savedCoursesSection` | Saved page (courses section) |
| 30 | `savedDeletedMessage` | Saved page (deleted notice) |
| 31 | `savedOpenFile` | Saved page (open action) |
| 32 | `statusHubResources` | Hub status (resources line) |
| 33 | `unenrollButton` | Course player (unenroll button) |
| 34 | `unenrollDialogBody` | Unenroll confirmation dialog |
| 35 | `unenrollDialogTitle` | Unenroll confirmation dialog |
| 36 | `unenrollFailed` | Unenroll failure notice |
| 37 | `unenrollSuccess` | Unenroll success notice |
| 38 | `welcomeHubResources` | Welcome page (hub resources line) |
| 39 | `snackbarSaveFailed` | Search / Saved pages (bookmark-toggle failure snackbar) |
| 40 | `downloadCountCompleteNotificationBody` | System notification (bulk download-complete summary) |
| 41 | `downloadCountFailedNotificationBody` | System notification (bulk download-failed summary) |
| 42 | `sessionEndedNotice` | Welcome / profile picker (forced sign-out notice) |

Total outstanding: 42 keys × 5 languages = 210 draft values.

---

## Resolved history

- Jun 2026: original ~830 web JSON debt keys resolved across hi/kn/fr.
- Jun 2026: accessibility semantics/tooltips batch reviewed and cleared.
- 2026-08: ta/te joined the parity checks (`scripts/check_i18n.py`); full 728-key parity verified across all six web JSON files.
- 2026-09-16: automated value-identity sweep at 782 web keys / 428 ARB keys. Found `sg.app_body` English in all 5 non-English files, 12 French-only teacher-portal keys, and 19 new MT-draft ARB keys (course save/download, unenroll, saved courses, flashcard reset) joining the original 19.
- 2026-09-17: parity re-verified pre-push (782 web keys, 428 ARB keys, all locales match).
- 2026-11-09: audit-fix batch added `snackbarSaveFailed`, `downloadCountCompleteNotificationBody`, `downloadCountFailedNotificationBody` (machine-drafted, flagged, review pending) to all six ARB files; parity now 785 web / 434 ARB across all six. ta/te still lack `@`-metadata blocks for most older keys (pre-existing; key parity unaffected).
- 2026-11-12: forced-sign-out fix added `sessionEndedNotice` (machine-drafted, flagged, review pending) to all six ARB files; parity now 785 web / 435 ARB across all six.
- 2026-12-06: first-run dashboard checklist added 16 `setup.*` keys to all six web JSON files; parity now 801 web / 435 ARB across all six. Non-English values are machine drafts awaiting native-speaker review.
- 2026-12-07: the checklist gained `setup.step_done`, a screen-reader status for completed steps, in all six web JSON files; parity now 802 web across all six. Flutter ARB key count re-measured at 446 (previously recorded as 435); all six locales match.
- 2026-12-07: web repair pass rewrote 47 corrupted or stale values across 19 keys in hi/kn/fr/ta/te. Removed mojibake (Tamil `sg.browse_body`), foreign-script contamination (Telugu `sg.*` bodies carried Kannada/Malayalam/Sinhala characters), Devanagari danda in Kannada `sg.*` bodies, truncated confirmations and empty states (Tamil and Telugu), and stale student-guide copy that no longer matched the English source. Parity unchanged at 802 web keys; the repaired values are machine-assisted drafts pending native review.
- 2026-12-28: admin Global Access card added 48 `settings.global_*` keys to all six web JSON files; parity now 851 web keys across all six. Non-English values are machine drafts awaiting native-speaker review (French `settings.global_col_actions` is intentionally identical: `Actions`).
- 2026-12-28: admin Video Compression card added 17 `settings.video_compression_*` keys (8 initial + 9 retroactive existing-video action keys) to all six web JSON files; parity now 868 web keys across all six. Non-English values are machine drafts awaiting native-speaker review.
- 2026-12-29: admin WiFi Network card added 35 `settings.wifi_uplink_*` keys and the WiFi Band hotspot-only notice added `settings.wifi_band_hotspot_only` to all six web JSON files; parity now 904 web keys across all six. Non-English values are machine drafts awaiting native-speaker review.
- 2026-12-29: AI-assisted readability review covered all 904 web and 446 Flutter values in hi, kn, fr, ta, te. Repaired nine question-mark-corrupted `settings.video_compression_*` values in each of the five non-English web files (45 strings), reversible upload/download wording in French, literal mistranslations and terminology inconsistencies across web JSON and Flutter ARB, grammar and spelling, and untranslated labels. Key parity remains 904 web / 446 ARB; all repaired translations still require native-speaker review.
