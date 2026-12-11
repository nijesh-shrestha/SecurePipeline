"""Registration and email verification for SecurePipeline."""

from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import secrets
from urllib.parse import quote

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import (
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from . import db

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])

# Argon2id is the default variant used by PasswordHasher.
password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)

RESEND_API_URL = "https://api.resend.com/emails"
SESSION_COOKIE_NAME = "securepipeline_session"


def _session_ttl_seconds() -> int:
    """Read and validate the server-side session lifetime."""
    try:
        hours = int(os.getenv("AUTH_SESSION_TTL_HOURS", "12"))
    except ValueError:
        raise RuntimeError("AUTH_SESSION_TTL_HOURS must be an integer")

    if not 1 <= hours <= 168:
        raise RuntimeError("AUTH_SESSION_TTL_HOURS must be between 1 and 168")

    return hours * 60 * 60


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=128)
    display_name: str = Field(min_length=1, max_length=255)


class RegisterResponse(BaseModel):
    message: str


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class LoginResponse(BaseModel):
    message: str


class VerifyEmailRequest(BaseModel):
    token: str = Field(min_length=32, max_length=256)


class VerifyEmailResponse(BaseModel):
    message: str


def _normalize_email(email: str) -> str:
    """Normalize and perform basic email syntax validation."""
    normalized = email.strip().lower()

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter a valid email address.",
        )

    return normalized


def _token_hash(token: str) -> str:
    """Return the SHA-256 hex digest of a raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _enforce_rate_limit(
    request: Request,
    key: str,
    limit: int,
    window_seconds: int,
) -> None:
    redis_client = request.app.state.redis

    script = """
    local count = redis.call('INCR', KEYS[1])
    if count == 1 then
        redis.call('EXPIRE', KEYS[1], ARGV[1])
    end
    local ttl = redis.call('TTL', KEYS[1])
    return {count, ttl}
    """

    try:
        count, ttl = redis_client.eval(
            script,
            1,
            key,
            window_seconds,
        )
    except Exception:
        logger.exception("Authentication rate limiter unavailable")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service temporarily unavailable.",
        )

    if count > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
            headers={"Retry-After": str(max(ttl, 1))},
        )


def _verification_ttl_hours() -> int:
    """Read and validate the email verification token lifetime."""
    try:
        hours = int(os.getenv("AUTH_VERIFICATION_TTL_HOURS", "24"))
    except ValueError:
        raise RuntimeError("AUTH_VERIFICATION_TTL_HOURS must be an integer")

    if not 1 <= hours <= 168:
        raise RuntimeError("AUTH_VERIFICATION_TTL_HOURS must be between 1 and 168")

    return hours


def _send_verification_email(
    email: str,
    display_name: str,
    raw_token: str,
) -> None:
    """Send a verification email through the Resend API."""
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    sender = os.getenv("EMAIL_FROM", "").strip()
    dashboard_url = os.getenv("DASHBOARD_URL", "http://localhost:3000").rstrip("/")

    if not api_key or not sender:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email delivery is not configured. Please try again later.",
        )

    verification_url = f"{dashboard_url}/verify-email?token={quote(raw_token, safe='')}"

    safe_name = html.escape(display_name)
    safe_url = html.escape(verification_url, quote=True)

    payload = {
        "from": sender,
        "to": [email],
        "subject": "Verify your SecurePipeline account",
        "html": (
            f"<p>Hello {safe_name},</p>"
            "<p>Thanks for registering with SecurePipeline.</p>"
            "<p>Verify your email address using the link below:</p>"
            f'<p><a href="{safe_url}">Verify email address</a></p>'
            "<p>This link expires after the configured verification period.</p>"
            "<p>If you did not create this account, you can ignore this email.</p>"
        ),
    }

    try:
        response = httpx.post(
            RESEND_API_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=10.0,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        # Do not log the API key, raw token, or verification URL.
        logger.exception("Failed to send account verification email")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to send the verification email. Please try again later.",
        ) from None


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def register(
    payload: RegisterRequest,
    request: Request,
) -> RegisterResponse:
    """Register a member account and send an email verification link."""
    email = _normalize_email(payload.email)
    client_ip = request.client.host if request.client else "unknown"

    _enforce_rate_limit(
        request,
        f"auth:register:ip:{_token_hash(client_ip)}",
        limit=10,
        window_seconds=900,
    )

    _enforce_rate_limit(
        request,
        f"auth:register:email:{_token_hash(email)}",
        limit=3,
        window_seconds=3600,
    )
    display_name = payload.display_name.strip()

    if not display_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Display name cannot be empty.",
        )

    # Fail before creating an account if email delivery is unavailable.
    if (
        not os.getenv("RESEND_API_KEY", "").strip()
        or not os.getenv("EMAIL_FROM", "").strip()
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registration is temporarily unavailable.",
        )

    raw_token = secrets.token_urlsafe(32)
    hashed_token = _token_hash(raw_token)
    ttl_hours = _verification_ttl_hours()

    pool = db.init_pool()

    with pool.connection() as conn:
        # The unique lower(email) index protects against concurrent duplicates.
        user = conn.execute(
            """
            INSERT INTO users (email, display_name)
            VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            RETURNING id, email_verified_at
            """,
            (email, display_name),
        ).fetchone()

        if user is not None:
            user_id, email_verified_at = user

            password_hash = password_hasher.hash(payload.password)

            conn.execute(
                """
                INSERT INTO password_credentials (user_id, password_hash)
                VALUES (%s, %s)
                """,
                (user_id, password_hash),
            )
        else:
            # Do not disclose whether an account already exists.
            existing_user = conn.execute(
                """
                SELECT id, email_verified_at
                FROM users
                WHERE LOWER(email) = %s
                """,
                (email,),
            ).fetchone()

            if existing_user is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Registration could not be completed. Please try again.",
                )

            user_id, email_verified_at = existing_user

        if email_verified_at is not None:
            return RegisterResponse(
                message=(
                    "If this address can be registered, "
                    "a verification email will be sent."
                )
            )

        # Invalidate previous outstanding verification links.
        conn.execute(
            """
            UPDATE user_tokens
            SET consumed_at = CURRENT_TIMESTAMP
            WHERE user_id = %s
              AND purpose = 'email_verification'
              AND consumed_at IS NULL
            """,
            (user_id,),
        )

        conn.execute(
            """
            INSERT INTO user_tokens (
                user_id,
                token_hash,
                purpose,
                expires_at
            )
            VALUES (
                %s,
                %s,
                'email_verification',
                CURRENT_TIMESTAMP + (%s * INTERVAL '1 hour')
            )
            """,
            (user_id, hashed_token, ttl_hours),
        )

    # Send only after the database transaction has committed.
    _send_verification_email(email, display_name, raw_token)

    return RegisterResponse(
        message=(
            "If this address can be registered, a verification email will be sent."
        )
    )


@router.post(
    "/verify-email",
    response_model=VerifyEmailResponse,
)
def verify_email(payload: VerifyEmailRequest) -> VerifyEmailResponse:
    """Consume a valid verification token and verify its user's email."""
    hashed_token = _token_hash(payload.token)
    pool = db.init_pool()

    with pool.connection() as conn:
        # The conditional UPDATE makes token consumption single-use,
        # including when two verification requests arrive concurrently.
        token = conn.execute(
            """
            UPDATE user_tokens
            SET consumed_at = CURRENT_TIMESTAMP
            WHERE token_hash = %s
              AND purpose = 'email_verification'
              AND consumed_at IS NULL
              AND expires_at > CURRENT_TIMESTAMP
            RETURNING user_id
            """,
            (hashed_token,),
        ).fetchone()

        if token is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This verification link is invalid or has expired.",
            )

        user_id = token[0]

        updated = conn.execute(
            """
            UPDATE users
            SET email_verified_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = %s
              AND email_verified_at IS NULL
            RETURNING id
            """,
            (user_id,),
        ).fetchone()

        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This account is already verified or is unavailable.",
            )

    return VerifyEmailResponse(
        message="Your email address has been verified. You can now sign in."
    )


@router.post(
    "/login",
    response_model=LoginResponse,
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
) -> LoginResponse:
    """Authenticate a user and create a server-side session."""
    email = _normalize_email(payload.email)

    client_ip = request.client.host if request.client else "unknown"

    # Protect login against brute-force attempts.
    _enforce_rate_limit(
        request,
        f"auth:login:ip:{_token_hash(client_ip)}",
        limit=15,
        window_seconds=900,
    )

    _enforce_rate_limit(
        request,
        f"auth:login:email:{_token_hash(email)}",
        limit=5,
        window_seconds=900,
    )

    pool = db.init_pool()

    with pool.connection() as conn:
        user = conn.execute(
            """
            SELECT
                u.id,
                u.email_verified_at,
                u.is_active,
                pc.password_hash
            FROM users u
            JOIN password_credentials pc ON pc.user_id = u.id
            WHERE LOWER(u.email) = %s
            """,
            (email,),
        ).fetchone()

        if user is None:
            # Perform comparable password-hashing work for unknown emails.
            password_hasher.hash(payload.password)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials or account unavailable.",
            )

        user_id, email_verified_at, is_active, stored_hash = user

        try:
            password_hasher.verify(stored_hash, payload.password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials or account unavailable.",
            ) from None

        if email_verified_at is None or not is_active:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid credentials or account unavailable.",
            )

        # Generate an unpredictable session token.
        raw_token = secrets.token_urlsafe(32)
        hashed_token = _token_hash(raw_token)
        ttl_seconds = _session_ttl_seconds()

        conn.execute(
            """
            INSERT INTO sessions (user_id, token_hash, expires_at)
            VALUES (
                %s,
                %s,
                CURRENT_TIMESTAMP + (%s * INTERVAL '1 second')
            )
            """,
            (user_id, hashed_token, ttl_seconds),
        )

    # Only the raw token goes to the browser, never into the database.
    secure_cookie = os.getenv("COOKIE_SECURE", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=ttl_seconds,
        httponly=True,
        secure=secure_cookie,
        samesite="lax",
        path="/",
    )

    return LoginResponse(message="Login successful.")


def get_current_user(request: Request) -> dict:
    """Validate the browser's session cookie against PostgreSQL."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    hashed_token = _token_hash(raw_token)
    pool = db.init_pool()

    with pool.connection() as conn:
        user = conn.execute(
            """
            UPDATE sessions s
            SET last_seen_at = CURRENT_TIMESTAMP
            FROM users u
            WHERE s.user_id = u.id
              AND s.token_hash = %s
              AND s.revoked_at IS NULL
              AND s.expires_at > CURRENT_TIMESTAMP
              AND u.is_active = TRUE
              AND u.email_verified_at IS NOT NULL
            RETURNING u.id, u.email, u.display_name, u.platform_role
            """,
            (hashed_token,),
        ).fetchone()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session is invalid or expired.",
        )

    return {
        "id": str(user[0]),
        "email": user[1],
        "display_name": user[2],
        "platform_role": user[3],
    }


@router.post("/logout", response_model=LoginResponse)
def logout(
    request: Request,
    response: Response,
) -> LoginResponse:
    """Revoke the current session and clear the browser cookie."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)

    if raw_token:
        pool = db.init_pool()

        with pool.connection() as conn:
            conn.execute(
                """
                UPDATE sessions
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE token_hash = %s
                  AND revoked_at IS NULL
                """,
                (_token_hash(raw_token),),
            )

    secure_cookie = os.getenv("COOKIE_SECURE", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=secure_cookie,
        samesite="lax",
    )

    return LoginResponse(message="Logout successful.")


def require_role(*allowed_roles: str):
    """Allow access only to users with one of the specified platform roles."""

    def role_checker(
        current_user: dict = Depends(get_current_user),
    ) -> dict:
        if current_user["platform_role"] not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )

        return current_user

    return role_checker


@router.get("/me")
def get_profile(
    current_user: dict = Depends(get_current_user),
):
    """Return the currently authenticated user's profile."""
    return current_user


@router.get("/repositories/{github_repo_id}/access")
def check_repository_access(
    github_repo_id: int,
    current_user: dict = Depends(get_current_user),
) -> dict:
    """Verify that the authenticated user belongs to a repository."""

    if github_repo_id <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid repository ID.",
        )

    pool = db.init_pool()

    with pool.connection() as conn:
        row = conn.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM repositories r
                JOIN repository_memberships rm
                    ON rm.repository_id = r.id
                WHERE r.github_repo_id = %s
                  AND rm.user_id = %s
            )
            """,
            (github_repo_id, current_user["id"]),
        ).fetchone()

    if not row or not row[0]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this repository.",
        )

    return {"authorized": True}
