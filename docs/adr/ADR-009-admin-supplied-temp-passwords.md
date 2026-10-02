# ADR-009: Admin-supplied temporary passwords on reset

## Context

Four reset paths returned a plaintext password in the JSON response body:

- `POST /teacher/scholars/reset-password/{id}` returned `temporary_password: "lumina2026"`
- `POST /teacher/reset-password/{username}` returned a generated value
- `POST /teacher/enable-default-admin` returned a generated value
- student create with no password returned a generated value

Two problems, and the second is the serious one. `lumina2026` is a **published
constant**: it appears in `README.md`, `start_hotspot.sh`, `setup_hub.sh`,
`show_banner.sh` and the public GitHub repository. Resetting a student set their
password to a value any reader of the repository already knew, so "reset this
student's password" was equivalent to "log in as this student" for anyone who had read
the source. It was also the hotspot's WPA2 password and the default admin password, so
the same string was load-bearing in three unrelated places.

The response bodies were a second, smaller problem: readable by anyone on the hotspot
once TLS landed, and readable by any admin/teacher's browser extension or proxy log.

## Decision

The admin supplies the temporary password. The server never generates one and never
returns one.

- Reset endpoints accept an optional `{"new_password": "..."}` body.
- When supplied, it is validated with `validate_password_strength()`, hashed with
  `hash_password()`, stored, and `reset_required` is set to 1 with
  `invalidate_tokens_for_user()` called, exactly as before.
- When omitted, the `secrets.token_urlsafe(12)` fallback still applies for the
  create-account paths, so an admin provisioning thirty students does not have to type
  thirty passwords. The generated value is **not** returned.
- `DEFAULT_RESET_PASSWORD` is deleted. There is no fixed reset constant anywhere.
- `StatusResponse.temporary_password` is removed from the response model.
- The three reset dialogs in `manage-danger.html` prompt the admin for the temporary
  password and send it in the request body.

Reset capability itself is unchanged: a teacher or admin can still reset any account,
and the account is still forced to choose its own password at next login.

## Consequences

Positive:

- No plaintext password in any response body. A reset is not a credential disclosure.
- No published reset constant, so repository access confers no account access.
- The admin knows the temporary password by construction, since they chose it.
- `reset_required` still forces rotation, so a shared or overheard temporary password
  has a one-login lifetime.

Negative and accepted:

- **A student account can still be reset to a password the admin must transmit out of
  band.** That is inherent to any teacher-driven reset, and the teacher already has the
  authority to do this. What changed is that the value no longer travels through a
  logged, cached, or third-party-visible HTTP response.
- **Reset capability is admin-gated but not hidden.** `verify_teacher` /
  `verify_admin` remain the only gate. The routes are still discoverable via
  `/docs`, which is acceptable: the OpenAPI schema is not a secret, and the endpoints
  were never the weak link once the password stopped being returned.
- **The UI gained a prompt**, so a reset is two steps instead of one confirm. That is
  the cost of not disclosing the password.

## Alternatives considered

**Return the temporary password once, over HTTPS, to the admin only.** Rejected. It
keeps the credential in a response body, which is the thing being removed, and it still
lands in browser history and any proxy log. The admin typing it costs one dialog and
removes the class of problem.

**Keep `lumina2026` as the reset default but stop returning it.** Rejected. The value
stays a published secret; anyone who reads the repository can still log in as any reset
student. Not a fix.

**Require the student to set a password via a one-time emailed link.** Rejected: no
internet, and no mail infrastructure. `reset_required` already achieves the same
one-login window.

## Status

Accepted