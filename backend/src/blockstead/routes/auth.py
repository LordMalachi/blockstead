"""Authentication, administrator setup, and household viewer account routes."""

import logging
import secrets
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..app_context import AppContext
from ..models import Administrator, AuditEvent, LoginSession, PasswordRecoveryToken
from ..schemas import (
    AccountStatusRequest,
    Credentials,
    PasswordChangeRequest,
    PasswordRecoveryRequest,
    ViewerAccountRequest,
)
from ..security import (
    SESSION_COOKIE,
    PasswordHashError,
    create_session,
    digest,
    hash_password,
    require_mutation_security,
    require_role,
    verify_password_constant_time,
)

log = logging.getLogger("blockstead.api")


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "version": ctx.installed_build.version,
            "commit": ctx.installed_build.commit,
            "short_commit": ctx.installed_build.short_commit,
        }

    @router.get("/api/v1/setup/status")
    def setup_status(db: Db) -> dict[str, bool]:
        return {
            "needs_setup": (db.scalar(select(func.count()).select_from(Administrator)) or 0) == 0
        }

    def set_session_cookie(response: Response, token: str) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            secure=ctx.config.secure_cookies,
            samesite="strict",
            max_age=ctx.config.session_hours * 3600,
            path="/",
        )

    @router.post("/api/v1/setup/admin", status_code=201)
    def setup_admin(
        payload: Credentials, request: Request, response: Response, db: Db
    ) -> dict[str, str]:
        if request.headers.get("origin") not in ctx.config.origins:
            raise HTTPException(403, "This request came from an untrusted page.")
        if (db.scalar(select(func.count()).select_from(Administrator)) or 0) != 0:
            raise HTTPException(409, "An administrator already exists.")
        admin = Administrator(
            username=payload.username, password_hash=hash_password(payload.password)
        )
        db.add(admin)
        db.commit()
        token, csrf = create_session(db, admin, ctx.config.session_hours)
        set_session_cookie(response, token)
        return {"username": admin.username, "role": admin.role, "csrf_token": csrf}

    @router.post("/api/v1/auth/login")
    def login(payload: Credentials, request: Request, response: Response, db: Db) -> dict[str, str]:
        if request.headers.get("origin") not in ctx.config.origins:
            raise HTTPException(403, "This request came from an untrusted page.")
        client_host = request.client.host if request.client else "unknown"
        admin = db.scalar(
            select(Administrator).where(
                func.lower(Administrator.username) == payload.username.lower()
            )
        )
        password_epoch = (
            digest(admin.password_hash)[:12]
            if admin is not None and not admin.disabled
            else "none"
        )
        key = f"{client_host}:{payload.username.casefold()}:{password_epoch}"
        ctx.limiter.check(key)
        try:
            stored_hash = (
                admin.password_hash if admin is not None and not admin.disabled else None
            )
            password_valid = verify_password_constant_time(stored_hash, payload.password)
        except PasswordHashError as exc:
            log.error("The stored administrator password hash could not be verified")
            raise HTTPException(
                500,
                "The stored administrator password could not be read. Use the local password "
                "recovery command shown on this page.",
            ) from exc
        if not password_valid:
            ctx.limiter.fail(key)
            raise HTTPException(401, "The username or password was not accepted.")
        assert admin is not None
        ctx.limiter.clear(key)
        token, csrf = create_session(db, admin, ctx.config.session_hours)
        set_session_cookie(response, token)
        return {"username": admin.username, "role": admin.role, "csrf_token": csrf}

    @router.post("/api/v1/auth/logout", status_code=204)
    def logout(request: Request, response: Response, db: Db) -> None:
        _, session = ctx.current(request, db)
        require_mutation_security(request, session, ctx.config.origins)
        db.delete(session)
        db.commit()
        response.delete_cookie(SESSION_COOKIE, path="/")

    @router.get("/api/v1/auth/me")
    def me(request: Request, db: Db) -> dict[str, str]:
        admin, _ = ctx.current(request, db)
        return {"username": admin.username, "role": admin.role}

    @router.get("/api/v1/accounts")
    def list_accounts(request: Request, db: Db) -> list[dict[str, object]]:
        owner = require_role(ctx.current(request, db)[0])
        return [
            {
                "id": row.id,
                "username": row.username,
                "role": row.role,
                "disabled": row.disabled,
                "created_at": row.created_at.astimezone(UTC).isoformat(),
            }
            for row in db.scalars(select(Administrator).order_by(Administrator.created_at)).all()
            if row.id != owner.id or row.role == "owner"
        ]

    @router.post("/api/v1/accounts", status_code=201)
    def create_viewer_account(
        payload: ViewerAccountRequest, request: Request, db: Db
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        existing = db.scalar(
            select(Administrator).where(
                func.lower(Administrator.username) == payload.username.lower()
            )
        )
        if existing is not None:
            raise HTTPException(409, "That account name is already in use.")
        account = Administrator(
            username=payload.username,
            password_hash=hash_password(payload.password),
            role="viewer",
        )
        db.add(account)
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="account_change",
                result="success",
                safe_detail=f"Created view-only account {account.username}",
            )
        )
        db.commit()
        return {
            "id": account.id,
            "username": account.username,
            "role": account.role,
            "disabled": account.disabled,
        }

    @router.post("/api/v1/accounts/{account_id}/status")
    def update_account_status(
        account_id: str, payload: AccountStatusRequest, request: Request, db: Db
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        account = db.get(Administrator, account_id)
        if account is None or account.role != "viewer":
            raise HTTPException(404, "That view-only account was not found.")
        account.disabled = payload.disabled
        if payload.disabled:
            db.execute(delete(LoginSession).where(LoginSession.admin_id == account.id))
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="account_change",
                result="success",
                safe_detail=(
                    f"{'Disabled' if payload.disabled else 'Enabled'} view-only account "
                    f"{account.username}"
                ),
            )
        )
        db.commit()
        return {
            "id": account.id,
            "username": account.username,
            "role": account.role,
            "disabled": account.disabled,
        }

    @router.delete("/api/v1/accounts/{account_id}", status_code=204)
    def delete_viewer_account(account_id: str, request: Request, db: Db) -> None:
        owner = ctx.mutation(request, db)
        account = db.get(Administrator, account_id)
        if account is None or account.role != "viewer":
            raise HTTPException(404, "That view-only account was not found.")
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="account_change",
                result="success",
                safe_detail=f"Removed view-only account {account.username}",
            )
        )
        db.delete(account)
        db.commit()

    @router.post("/api/v1/accounts/{account_id}/recovery")
    def issue_account_recovery(account_id: str, request: Request, db: Db) -> dict[str, str]:
        owner = ctx.mutation(request, db)
        account = db.get(Administrator, account_id)
        if account is None or account.role != "viewer":
            raise HTTPException(404, "That view-only account was not found.")
        raw_token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)  # noqa: UP017
        db.execute(delete(PasswordRecoveryToken).where(PasswordRecoveryToken.expires_at <= now))
        db.add(
            PasswordRecoveryToken(
                admin_id=account.id,
                token_hash=digest(raw_token),
                expires_at=now + timedelta(minutes=15),
            )
        )
        db.execute(delete(LoginSession).where(LoginSession.admin_id == account.id))
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="account_change",
                result="success",
                safe_detail=f"Issued a one-time password recovery for {account.username}",
            )
        )
        db.commit()
        return {"token": raw_token, "expires_at": (now + timedelta(minutes=15)).isoformat()}

    @router.post("/api/v1/auth/password-recovery")
    def redeem_account_recovery(
        payload: PasswordRecoveryRequest, request: Request, db: Db
    ) -> dict[str, str]:
        if request.headers.get("origin") not in ctx.config.origins:
            raise HTTPException(403, "This request came from an untrusted page.")
        token = db.scalar(
            select(PasswordRecoveryToken).where(
                PasswordRecoveryToken.token_hash == digest(payload.token)
            )
        )
        now = datetime.now(timezone.utc)  # noqa: UP017
        if (
            token is None
            or token.used_at is not None
            or token.expires_at.replace(tzinfo=UTC) <= now
        ):
            raise HTTPException(400, "That recovery token is invalid or expired.")
        account = db.get(Administrator, token.admin_id)
        if account is None or account.disabled:
            raise HTTPException(400, "That recovery token is no longer usable.")
        account.password_hash = hash_password(payload.password)
        token.used_at = now
        db.execute(delete(LoginSession).where(LoginSession.admin_id == account.id))
        db.commit()
        return {"username": account.username, "detail": "Password updated. Sign in again."}

    @router.post("/api/v1/auth/password")
    def change_own_password(
        payload: PasswordChangeRequest, request: Request, db: Db
    ) -> dict[str, str]:
        admin, session = ctx.current(request, db)
        require_mutation_security(request, session, ctx.config.origins)
        admin.password_hash = hash_password(payload.password)
        db.execute(delete(LoginSession).where(LoginSession.admin_id == admin.id))
        db.add(
            AuditEvent(
                admin_id=admin.id,
                category="account_change",
                result="success",
                safe_detail="Changed the signed-in account password",
            )
        )
        db.commit()
        return {"detail": "Password updated. Sign in again."}

    return router
