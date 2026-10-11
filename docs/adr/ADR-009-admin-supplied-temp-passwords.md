# ADR-009: Admin-supplied temporary passwords on reset

## Context

Student resets used the published default password. Reset and account-creation
responses also returned plaintext passwords. A chosen password should remain
known to the administrator without appearing in response bodies or audit logs.

## Decision

Web reset routes for student and teacher accounts accept an administrator-
selected `new_password`. The server validates its strength, hashes it,
invalidates existing tokens, and requires the affected user to change it at
their next authenticated session. Responses contain status only. The web
dialogs collect and submit the chosen password.

Student creation and re-enabling the default administrator also require a
chosen password. Missing or empty passwords are rejected before changing
credentials; there is no fallback to an undisclosed random or published password.

## Consequences

A reset no longer assigns a publicly known constant or returns a secret. The
administrator still has to communicate the chosen password to the user through
an appropriate channel. Existing teacher/admin authorization remains in force.
The forced-change flag requires password rotation; it is not a one-use token.

This decision does not change first-run provisioning: the initial admin account
still receives the documented bootstrap credential, and database initialization
does not reset it on later service starts. The emergency CLI reset instead asks
the operator to enter and confirm a new password, revokes the admin's stored
tokens, and restarts the hub service.

Email-based recovery was rejected because the hub operates without internet
or mail infrastructure. HTTPS protects the request containing the chosen
password; removing response fields does not replace transport security.

## Status

Accepted.
