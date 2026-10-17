# ADR-010: Grade offline attempts against their quiz version

Status: Accepted.

## Context

A teacher can edit a quiz while a student has its previous version downloaded.
Grading the queued answers against the new key changes the student's result.
The app needs local grading and cannot require an online attempt-start request.

## Decision

Save the current quiz definition before publishing an edit with a new version.
The hub grades a submitted version using that immutable definition. Missing or
unknown versions return 409; old definitions lost before this change cannot be
reconstructed. The app retains such attempts locally, but permanent errors
leave the retry queue and require the student to reopen the current quiz.

Count attempts per student and quiz across versions. Enforce the current limit
in the same SQLite transaction as insertion; an existing attempt ID replays
without consuming another attempt. A zero limit means unlimited attempts.

Single-answer grading on the device and hub requires an exact match after
trimming, lowercasing and collapsing whitespace. Overlapping option text must
not turn a wrong answer into a pass while offline.

Snapshots survive soft deletion and are removed with permanently deleted
content. Quiz files are replaced atomically, preserving the prior file if the
write fails. Edits serialize within this single-process hub.

## Consequences

Students can submit retained older versions within the attempt limit. They also
receive answer keys for offline grading. These formative quizzes do not promise
tamper-proof examination security. Adding an online start protocol would change
the offline contract and needs a separate product decision.
