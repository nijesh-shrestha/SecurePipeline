"""One-time initial platform administrator bootstrap.

Run only after the configured email belongs to an existing, verified user:
    INITIAL_ADMIN_EMAIL=... python -m app.bootstrap_admin

This command does not create or verify an account and never prints credentials.
"""
from __future__ import annotations

import os

from . import db

_BOOTSTRAP_LOCK_ID = 734921002
_BOOTSTRAP_SETTING = "initial_admin_bootstrapped_at"


def bootstrap_initial_admin() -> None:
    email = os.getenv("INITIAL_ADMIN_EMAIL", "").strip().lower()
    if not email:
        raise RuntimeError("INITIAL_ADMIN_EMAIL is required")

    pool = db.init_pool()
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (_BOOTSTRAP_LOCK_ID,),
            )

            completed = conn.execute(
                "SELECT value FROM platform_settings WHERE key = %s",
                (_BOOTSTRAP_SETTING,),
            ).fetchone()
            if completed:
                raise RuntimeError("Initial administrator bootstrap has already run")

            user = conn.execute(
                """
                SELECT id
                FROM users
                WHERE LOWER(email) = %s
                  AND email_verified_at IS NOT NULL
                  AND is_active = TRUE
                FOR UPDATE
                """,
                (email,),
            ).fetchone()
            if user is None:
                raise RuntimeError(
                    "No active user with this verified email exists. "
                    "Complete account registration and email verification first."
                )

            user_id = user[0]
            other_admin = conn.execute(
                """
                SELECT id
                FROM users
                WHERE platform_role = 'admin'
                  AND id <> %s
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            if other_admin:
                raise RuntimeError(
                    "Another platform administrator already exists; "
                    "refusing to replace or supersede that administrator."
                )

            conn.execute(
                """
                UPDATE users
                SET platform_role = 'admin',
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (user_id,),
            )

            conn.execute(
                """
                INSERT INTO repository_memberships
                    (user_id, repository_id, role, granted_by)
                SELECT %s, id, 'admin', %s
                FROM repositories
                ON CONFLICT (user_id, repository_id)
                DO UPDATE SET
                    role = 'admin',
                    granted_by = EXCLUDED.granted_by
                """,
                (user_id, user_id),
            )

            conn.execute(
                """
                INSERT INTO platform_settings (key, value)
                VALUES (%s, CURRENT_TIMESTAMP::text)
                """,
                (_BOOTSTRAP_SETTING,),
            )

    print("Initial platform administrator bootstrapped successfully.")


if __name__ == "__main__":
    bootstrap_initial_admin()
