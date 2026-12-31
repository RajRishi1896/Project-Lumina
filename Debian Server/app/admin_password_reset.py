"""Reset the built-in admin password from the hub host.

Replacing the ``DISABLED`` password sentinel re-enables login only while the
built-in account still has the ``admin`` role. This command does not restore
an account whose role was changed.
"""

import asyncio
import getpass
import os
import subprocess
import sys
import warnings
from collections.abc import Callable

from app.async_db import db_run
from app.audit import Action, Severity, audit
from app.dependencies import hash_password, validate_password_strength

SERVICE_RESTART_TIMEOUT_SECONDS = 30


def _restart_hub_service() -> None:
    """Restart the hub so its process-local session cache is cleared."""
    try:
        subprocess.run(
            ["systemctl", "restart", "lumina-hub.service"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SERVICE_RESTART_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(
            "The password and tokens were updated, but the hub service did not "
            "restart. Run 'sudo systemctl restart lumina-hub.service' before "
            "using the hub."
        ) from error


async def reset_admin_password(
    password: str,
    *,
    restart_service: Callable[[], None] = _restart_hub_service,
) -> None:
    """Set the chosen password, revoke admin tokens, audit, and restart.

    This replaces the ``DISABLED`` sentinel when present, but refuses to
    change a built-in account whose role is no longer ``admin``.
    """
    from app.database import DEFAULT_ADMIN_PASSWORD

    if password != DEFAULT_ADMIN_PASSWORD:
        valid, reason = validate_password_strength(password)
        if not valid:
            raise ValueError(reason)

    password_hash = await asyncio.to_thread(hash_password, password)

    def _reset(conn):
        conn.execute("BEGIN IMMEDIATE")
        admin = conn.execute(
            "SELECT role, hashed_password FROM users WHERE username = 'admin'"
        ).fetchone()
        if admin is None:
            raise RuntimeError("The built-in admin account was not found.")
        if admin["role"] != "admin":
            raise RuntimeError(
                "The built-in admin account does not have the admin role; "
                "its password was not reset."
            )

        account_was_disabled = admin["hashed_password"] == "DISABLED"
        conn.execute(
            "UPDATE users SET hashed_password = ? WHERE username = 'admin'",
            (password_hash,),
        )
        for table in ("sessions", "refresh_tokens", "persistent_keys"):
            conn.execute(f"DELETE FROM {table} WHERE username = 'admin'")
        conn.commit()
        return account_was_disabled

    account_was_disabled = await db_run(_reset)
    try:
        from app.database import BOOTSTRAP_PASSWORD_FILE
        try:
            os.remove(BOOTSTRAP_PASSWORD_FILE)
        except OSError:
            pass
        await audit(
            Action.RESET_PASSWORD,
            username=os.environ.get("SUDO_USER") or getpass.getuser(),
            severity=Severity.NOTICE,
            target_user="admin",
            resource_type="account",
            context={
                "source": "emergency_cli",
                "account_was_disabled": account_was_disabled,
            },
        )
    finally:
        restart_service()


def _hidden_prompt(label: str) -> str:
    """Refuse getpass's echoing fallback when no controlling terminal exists."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(label)


def main() -> int:
    """Prompt without echo and reset the built-in admin password."""
    try:
        password = _hidden_prompt("New admin password: ")
        confirmation = _hidden_prompt("Confirm admin password: ")
        if password != confirmation:
            raise ValueError("The passwords did not match.")
        asyncio.run(reset_admin_password(password))
    except (KeyboardInterrupt, EOFError):
        sys.stderr.write(
            "\nCancelled. The reset may already be committed; run "
            "'sudo systemctl restart lumina-hub.service' before using the hub.\n"
        )
        return 1
    except (getpass.GetPassWarning, ValueError, RuntimeError) as error:
        sys.stderr.write(f"[ERROR] {error}\n")
        return 1
    except Exception as error:
        sys.stderr.write(
            f"[ERROR] Admin reset failed ({type(error).__name__}); the reset may "
            "already be committed. Run 'sudo systemctl restart "
            "lumina-hub.service' before using the hub, then check the hub logs.\n"
        )
        return 1

    sys.stdout.write("[SUCCESS] Admin password changed and existing sessions revoked.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
