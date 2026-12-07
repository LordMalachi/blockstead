"""Backup lifecycle, policy, recovery drills, restores, and World Care routes."""

import asyncio
import json
import logging
import secrets
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .. import __version__
from .. import app as app_mod
from ..app_context import AppContext, ReviewedCleanupPlan
from ..backups import (
    BackupArchive,
    BackupError,
    RestoreError,
    backup_directory,
    export_portable_archive,
)
from ..backups import world_roots as backup_world_roots
from ..import_scan import canonical_child
from ..models import (
    AuditEvent,
    BackupDestinationCheck,
    BackupRecord,
    DiagnosticCapture,
    Profile,
)
from ..overview import read_properties, strict_world_size
from ..retention import enforce_retention
from ..schemas import BackupPolicyRequest, CleanupApplyRequest
from ..world_care import (
    CleanupTarget,
    check_backup_destination,
    cleanup_candidates,
    disk_payload,
    recovery_snapshot_entries,
    remove_cleanup_targets,
    tree_size,
)

log = logging.getLogger("blockstead.api")


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/profiles/{profile_id}/backups")
    def list_backups(profile_id: str, request: Request, db: Db) -> list[dict[str, object]]:
        admin, _ = ctx.current(request, db)
        if db.get(Profile, profile_id) is None:
            raise HTTPException(404, "That profile was not found.")
        records = db.scalars(
            select(BackupRecord)
            .where(BackupRecord.profile_id == profile_id)
            .order_by(BackupRecord.created_at.desc())
            .limit(50)
        ).all()
        return [ctx.backup_payload(record, viewer=admin.role == "viewer") for record in records]

    @router.get("/api/v1/profiles/{profile_id}/backups/{backup_id}/download")
    async def download_backup(
        profile_id: str, backup_id: str, request: Request, db: Db
    ) -> FileResponse:
        ctx.current(request, db)
        record = db.get(BackupRecord, backup_id)
        if record is None or record.profile_id != profile_id:
            raise HTTPException(404, "That backup was not found for this server.")
        if record.status != "completed" or not record.file_name:
            raise HTTPException(409, "Only a completed backup can be saved elsewhere.")
        if "/" in record.file_name or "\\" in record.file_name or record.file_name.startswith("."):
            raise HTTPException(409, "This backup's archive name is not usable.")
        archive = ctx.config.data_dir / "backups" / profile_id / record.file_name
        if not archive.is_file():
            raise HTTPException(409, "This backup archive is no longer on disk.")
        if record.file_name.endswith(".manifest.json"):
            if not record.manifest_name:
                raise HTTPException(409, "This backup snapshot cannot be exported.")
            stem = record.manifest_name.removesuffix(".manifest.json")
            export_path = (
                backup_directory(ctx.config.data_dir, profile_id)
                / f".download-{record.id}-{secrets.token_hex(4)}.partial"
            )
            try:
                await asyncio.to_thread(
                    export_portable_archive,
                    ctx.config.data_dir,
                    profile_id,
                    record.manifest_name,
                    export_path,
                    record.sha256,
                )
            except RestoreError as exc:
                export_path.unlink(missing_ok=True)
                raise HTTPException(409, str(exc)) from exc
            return FileResponse(
                export_path,
                filename=f"{stem}.tar.gz",
                media_type="application/gzip",
                background=BackgroundTask(export_path.unlink, missing_ok=True),
            )
        media_type = (
            "application/x-tar" if record.file_name.endswith(".tar") else "application/gzip"
        )
        return FileResponse(archive, filename=record.file_name, media_type=media_type)

    @router.post("/api/v1/profiles/{profile_id}/backups", status_code=201)
    async def create_backup(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        async with ctx.update_lock:
            if ctx.update_install_in_progress():
                raise HTTPException(
                    409, "Blockstead is being updated. Create the backup after it finishes."
                )
            profile = db.get(Profile, profile_id)
            if profile is None:
                raise HTTPException(404, "That profile was not found.")
            pending = db.scalar(
                select(BackupRecord).where(
                    BackupRecord.profile_id == profile_id,
                    BackupRecord.status == "in_progress",
                )
            )
            if pending is not None:
                raise HTTPException(409, "A backup is already in progress for this server.")
            if profile.id in ctx.restoring_profiles:
                raise HTTPException(
                    409, "A restore is in progress for this server. Wait for it to finish."
                )

            created_at = datetime.now(timezone.utc)  # noqa: UP017
            record = BackupRecord(profile_id=profile.id, trigger="manual", created_at=created_at)
            db.add(record)
            # The durable in-progress row is the update gate after this lock is
            # released; lifespan marks it failed if the process is interrupted.
            db.commit()
        ctx.events.publish("backups_changed", {"profile_id": profile.id})
        started = time.monotonic()
        archive: BackupArchive | None = None
        failure: str | None = None
        snapshot = ctx.manager.snapshot()
        running = ctx.app.state.active_profile_id == profile.id and snapshot["state"] in {
            "RUNNING",
            "STARTING",
            "DEGRADED",
        }
        saving_suspended = False
        try:
            try:
                server_directory = canonical_child(
                    Path(profile.server_directory), ctx.config.server_root
                )
            except (ValueError, OSError) as exc:
                raise BackupError(
                    "The profile folder is no longer inside the allowed server root."
                ) from exc
            if running:
                await ctx.manager.command("save-off")
                saving_suspended = True
                if not await ctx.manager.save_world():
                    log.warning(
                        "Minecraft did not confirm the save for profile %s; archiving anyway",
                        profile.id,
                    )
            archive = await asyncio.to_thread(
                app_mod.create_backup_archive,
                profile.id,
                server_directory,
                ctx.config.data_dir,
                record.id,
                created_at,
                profile_name=profile.name,
                distribution=profile.distribution,
                minecraft_version=profile.minecraft_version,
                application_version=__version__,
                trigger="manual",
                compression=profile.backup_compression,
                exclude_caches=profile.backup_exclude_caches,
                deduplicate=profile.backup_deduplicate,
            )
        except BackupError as exc:
            failure = str(exc)
        except (app_mod.InvalidTransition, ValueError):
            failure = "The server changed state before its world could be safely backed up."
        except Exception:
            log.exception("Unexpected manual backup failure for profile %s", profile.id)
            failure = "The world archive could not be completed."
        finally:
            if saving_suspended:
                try:
                    await ctx.manager.command("save-on")
                except (app_mod.InvalidTransition, ValueError):
                    failure = (
                        f"{failure} " if failure else ""
                    ) + "Minecraft saving could not be re-enabled automatically."

        record.completed_at = datetime.now(timezone.utc)  # noqa: UP017
        record.duration_ms = round((time.monotonic() - started) * 1000)
        mirror_note: str | None = None
        if archive is not None:
            record.file_name = archive.file_name
            record.manifest_name = archive.manifest_name
            record.sha256 = archive.sha256
            record.included_paths = json.dumps(list(archive.included_paths))
            record.size_bytes = archive.size_bytes
            if profile.backup_redundancy_enabled:
                copied, failed = await asyncio.to_thread(
                    app_mod.mirror_backup_archive,
                    ctx.config.data_dir,
                    profile.id,
                    archive,
                    [Path(value) for value in ctx.configured_backup_destinations(profile)],
                )
                if failed:
                    mirror_note = (
                        f"The primary backup succeeded, but {len(failed)} approved "
                        "destination(s) were unavailable."
                    )
                elif copied:
                    label = "destination" if len(copied) == 1 else "destinations"
                    mirror_note = f"Mirrored to {len(copied)} approved {label}."
        if failure:
            record.status = "failed"
            record.result = failure
        else:
            assert archive is not None
            record.status = "completed"
            record.result = " ".join(
                part
                for part in (
                    f"Protected {', '.join(archive.included_paths)}.",
                    mirror_note,
                )
                if part
            )
            enforce_retention(db, profile, ctx.config.data_dir)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="manual_backup",
                result="failed" if failure else "success",
                safe_detail=(
                    f"Backup failed for {profile.name}: {failure}"
                    if failure
                    else f"Created manual backup for {profile.name}"
                ),
            )
        )
        db.commit()
        ctx.events.publish("backups_changed", {"profile_id": profile.id})
        if failure:
            ctx.events.publish("notifications_changed", {})
        ctx.update_wakeup.set()
        if failure:
            raise HTTPException(409, failure)
        return ctx.backup_payload(record)

    def restore_context(
        profile_id: str, backup_id: str, db: Session
    ) -> tuple[Profile, BackupRecord, Path]:
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        record = db.get(BackupRecord, backup_id)
        if record is None or record.profile_id != profile.id:
            raise HTTPException(404, "That backup was not found for this server.")
        if record.status == "expired":
            raise HTTPException(
                409, "This backup was removed by the retention policy and cannot be restored."
            )
        if record.status != "completed" or not record.file_name or not record.manifest_name:
            raise HTTPException(409, "Only a completed backup with a manifest can be restored.")
        try:
            server_directory = canonical_child(
                Path(profile.server_directory), ctx.config.server_root
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(
                409, "The profile folder is no longer inside the allowed server root."
            ) from exc
        return profile, record, server_directory

    def restore_blockers(profile: Profile, db: Session) -> list[str]:
        blockers: list[str] = []
        snapshot = ctx.manager.snapshot()
        if ctx.app.state.active_profile_id == profile.id and snapshot["state"] not in {
            "STOPPED",
            "CRASHED",
        }:
            blockers.append("Stop this server before restoring a backup.")
        if profile.id in ctx.restoring_profiles:
            blockers.append("A restore is already in progress for this server.")
        pending = db.scalar(
            select(BackupRecord).where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "in_progress",
            )
        )
        if pending is not None:
            blockers.append("Wait for the current backup to finish before restoring.")
        return blockers

    def recovery_drill_blockers(profile: Profile, db: Session) -> list[str]:
        blockers: list[str] = []
        if profile.id in ctx.restoring_profiles:
            blockers.append("A restore is already in progress for this server.")
        if profile.id in ctx.recovery_drill_profiles:
            blockers.append("A recovery drill is already in progress for this server.")
        pending = db.scalar(
            select(BackupRecord).where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "in_progress",
            )
        )
        if pending is not None:
            blockers.append("Wait for the current backup to finish before testing recovery.")
        return blockers

    @router.get("/api/v1/profiles/{profile_id}/backups/{backup_id}/restore-preview")
    def restore_preview(
        profile_id: str, backup_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.current(request, db)
        profile, record, server_directory = restore_context(profile_id, backup_id, db)
        assert record.file_name and record.manifest_name
        try:
            plan = app_mod.plan_restore(
                ctx.config.data_dir,
                profile.id,
                record.file_name,
                record.manifest_name,
                server_directory,
                record.sha256,
            )
        except RestoreError as exc:
            raise HTTPException(409, str(exc)) from exc
        blockers = restore_blockers(profile, db)
        return {
            "backup_id": record.id,
            "verified": True,
            "sha256": plan.sha256,
            "size_bytes": plan.size_bytes,
            "included_paths": list(plan.included_paths),
            "worlds_replaced": list(plan.worlds_replaced),
            "required_bytes": plan.required_bytes,
            "available_bytes": plan.available_bytes,
            "backup_created_at": plan.created_at,
            "minecraft_version": plan.minecraft_version,
            "can_restore": not blockers,
            "blockers": blockers,
        }

    @router.post("/api/v1/profiles/{profile_id}/backups/{backup_id}/recovery-drill")
    async def recovery_drill(
        profile_id: str, backup_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile, record, server_directory = restore_context(profile_id, backup_id, db)
        async with ctx.update_lock:
            if ctx.update_install_in_progress():
                raise HTTPException(
                    409,
                    "Blockstead is being updated. Run the recovery drill after it finishes.",
                )
            blockers = recovery_drill_blockers(profile, db)
            if blockers:
                raise HTTPException(409, " ".join(blockers))
            assert record.file_name and record.manifest_name
            ctx.recovery_drill_profiles.add(profile.id)
        try:
            result = await asyncio.to_thread(
                app_mod.perform_recovery_drill,
                ctx.config.data_dir,
                profile.id,
                record.file_name,
                record.manifest_name,
                server_directory,
                ctx.config.data_dir / "recovery-drills",
                record.sha256,
            )
        except RestoreError as exc:
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="backup_recovery_drill",
                    result="failed",
                    safe_detail=f"Recovery drill failed for {profile.name}: {exc}",
                )
            )
            db.commit()
            raise HTTPException(409, str(exc)) from exc
        finally:
            ctx.recovery_drill_profiles.discard(profile.id)
            ctx.update_wakeup.set()
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="backup_recovery_drill",
                result="success",
                safe_detail=(
                    f"Verified recovery staging for {profile.name}; live worlds were unchanged"
                ),
            )
        )
        db.commit()
        return {
            "backup_id": record.id,
            "verified": True,
            "staged_paths": list(result.staged_paths),
            "staged_bytes": result.staged_bytes,
            "duration_ms": result.duration_ms,
            "result": (
                f"Verified {', '.join(result.staged_paths)} in private staging. "
                "The staging copy was removed and the live world was not changed."
            ),
        }

    @router.post("/api/v1/profiles/{profile_id}/backups/{backup_id}/restore")
    async def restore_backup(
        profile_id: str, backup_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile, record, server_directory = restore_context(profile_id, backup_id, db)
        async with ctx.update_lock:
            if ctx.update_install_in_progress():
                raise HTTPException(
                    409, "Blockstead is being updated. Restore the backup after it finishes."
                )
            blockers = restore_blockers(profile, db)
            if blockers:
                raise HTTPException(409, " ".join(blockers))
            assert record.file_name and record.manifest_name
            ctx.cancel_crash_restart(profile.id)
            ctx.restoring_profiles.add(profile.id)
        try:
            result = await asyncio.to_thread(
                app_mod.perform_restore,
                ctx.config.data_dir,
                profile.id,
                record.file_name,
                record.manifest_name,
                server_directory,
                datetime.now(timezone.utc),  # noqa: UP017
                record.sha256,
            )
        except RestoreError as exc:
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="backup_restore",
                    result="failed",
                    safe_detail=f"Restore failed for {profile.name}: {exc}",
                )
            )
            db.commit()
            raise HTTPException(409, str(exc)) from exc
        finally:
            ctx.restoring_profiles.discard(profile.id)
            ctx.update_wakeup.set()
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="backup_restore",
                result="success",
                safe_detail=f"Restored a verified backup for {profile.name}",
            )
        )
        db.commit()
        return {
            "restored_paths": list(result.restored_paths),
            "preserved_paths": list(result.preserved_paths),
            "result": (
                f"Restored {', '.join(result.restored_paths)}. "
                "The replaced world folders were kept beside them "
                "until you remove them."
            ),
        }

    def policy_payload(profile: Profile) -> dict[str, object]:
        storage_dir = backup_directory(ctx.config.data_dir, profile.id)
        return {
            "keep_count": profile.backup_keep_count,
            "keep_days": profile.backup_keep_days,
            "max_total_mb": profile.backup_max_total_mb,
            "redundancy_enabled": profile.backup_redundancy_enabled,
            "destinations": ctx.configured_backup_destinations(profile),
            "compression": profile.backup_compression,
            "exclude_caches": profile.backup_exclude_caches,
            "deduplicate": profile.backup_deduplicate,
            "storage_path": str(storage_dir.resolve()) if storage_dir.is_dir() else None,
        }

    @router.get("/api/v1/profiles/{profile_id}/backup-policy")
    def read_backup_policy(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        return policy_payload(profile)

    @router.put("/api/v1/profiles/{profile_id}/backup-policy")
    def update_backup_policy(
        profile_id: str, payload: BackupPolicyRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        profile.backup_keep_count = payload.keep_count
        profile.backup_keep_days = payload.keep_days
        profile.backup_max_total_mb = payload.max_total_mb
        resolved_destinations: list[str] = []
        for raw in payload.destinations:
            path = Path(raw).expanduser()
            if not path.is_absolute():
                raise HTTPException(422, "Backup destinations must use full folder paths.")
            try:
                resolved = path.resolve(strict=True)
            except OSError as exc:
                raise HTTPException(422, f"Backup destination is unavailable: {raw}") from exc
            if not resolved.is_dir():
                raise HTTPException(422, f"Backup destination is not a folder: {raw}")
            resolved_destinations.append(str(resolved))
        if payload.redundancy_enabled and not resolved_destinations:
            raise HTTPException(422, "Add at least one approved backup destination.")
        profile.backup_redundancy_enabled = payload.redundancy_enabled
        profile.backup_destinations = json.dumps(resolved_destinations)
        profile.backup_compression = payload.compression
        profile.backup_exclude_caches = payload.exclude_caches
        profile.backup_deduplicate = payload.deduplicate
        if (
            profile_id in ctx.restoring_profiles
            or profile_id in ctx.recovery_drill_profiles
        ):
            expired = []
        else:
            expired = enforce_retention(db, profile, ctx.config.data_dir)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="backup_policy",
                result="success",
                safe_detail=f"Updated backup retention for {profile.name}",
            )
        )
        db.commit()
        ctx.events.publish("backups_changed", {"profile_id": profile.id})
        return {**policy_payload(profile), "expired_now": len(expired)}

    def destination_check_payload(record: BackupDestinationCheck) -> dict[str, object]:
        checked_at = record.checked_at
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=UTC)
        return {
            "state": record.state,
            "write_verified": record.write_verified,
            "read_verified": record.read_verified,
            "detail": record.detail,
            "checked_at": checked_at.astimezone(UTC).isoformat(),
        }

    def verified_cleanup_backup(profile: Profile, db: Session) -> BackupRecord | None:
        """Return one locally verified archive; cleanup never relies on a claim alone."""

        records = db.scalars(
            select(BackupRecord)
            .where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "completed",
            )
            .order_by(BackupRecord.created_at.desc())
        ).all()
        for record in records:
            if not record.file_name or not record.manifest_name:
                continue
            try:
                app_mod.verify_backup_archive(
                    ctx.config.data_dir,
                    profile.id,
                    record.file_name,
                    record.manifest_name,
                    record.sha256,
                )
            except RestoreError:
                continue
            return record
        return None

    def cleanup_plan_payload(
        plan: ReviewedCleanupPlan | None,
        *,
        candidates: list[CleanupTarget],
        blockers: list[str],
        recovery: list[dict[str, object]],
    ) -> dict[str, object]:
        targets = list(plan.targets) if plan is not None else candidates
        return {
            "plan_id": plan.id if plan is not None else None,
            "created_at": plan.created_at.astimezone(UTC).isoformat() if plan else None,
            "expires_at": plan.expires_at.astimezone(UTC).isoformat() if plan else None,
            "can_apply": plan is not None and not blockers and bool(plan.targets),
            "blockers": blockers,
            "targets": [
                {
                    "path": target.relative_path,
                    "label": target.label,
                    "size_bytes": target.size_bytes,
                    "reason": target.reason,
                    "recovery_effect": target.recovery_effect,
                }
                for target in targets
            ],
            "protected": [
                {
                    "label": entry["label"],
                    "detail": "Recovery copies are never included in automatic cleanup.",
                }
                for entry in recovery
            ],
        }

    @router.get("/api/v1/profiles/{profile_id}/world-care/cleanup-plan")
    def review_world_cleanup(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        """Build an exact, short-lived review for safe private-data cleanup."""

        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        now = datetime.now(UTC)
        for plan_id, expired_plan in tuple(ctx.reviewed_cleanup_plans.items()):
            if expired_plan.expires_at <= now:
                ctx.reviewed_cleanup_plans.pop(plan_id, None)
        expired = db.scalars(
            select(BackupRecord).where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "expired",
            )
        ).all()
        candidates = cleanup_candidates(
            ctx.config.data_dir,
            profile.id,
            [(record.file_name, record.manifest_name) for record in expired],
            now,
        )
        recovery = recovery_snapshot_entries(directory, ctx.config.data_dir, profile.id)
        blockers: list[str] = []
        pending = db.scalar(
            select(BackupRecord).where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "in_progress",
            )
        )
        if pending is not None:
            blockers.append("Wait for the active backup to finish before reviewing cleanup.")
        if profile.id in ctx.recovery_drill_profiles:
            blockers.append(
                "Wait for the active recovery drill to finish before reviewing cleanup."
            )
        verified = verified_cleanup_backup(profile, db)
        if verified is None:
            blockers.append("Create a locally verified backup before removing any artifact.")
        plan: ReviewedCleanupPlan | None = None
        if candidates and not blockers and verified is not None:
            plan = ReviewedCleanupPlan(
                id=secrets.token_hex(16),
                profile_id=profile.id,
                created_at=now,
                expires_at=now + timedelta(minutes=15),
                targets=tuple(candidates),
                verified_backup_id=verified.id,
            )
            ctx.reviewed_cleanup_plans[plan.id] = plan
        return cleanup_plan_payload(
            plan,
            candidates=candidates,
            blockers=blockers,
            recovery=recovery,
        )

    @router.post("/api/v1/profiles/{profile_id}/world-care/cleanup-plan/{plan_id}/apply")
    async def apply_world_cleanup(
        profile_id: str,
        plan_id: str,
        payload: CleanupApplyRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        plan = ctx.reviewed_cleanup_plans.get(plan_id)
        now = datetime.now(UTC)
        if plan is None or plan.profile_id != profile_id or plan.expires_at <= now:
            ctx.reviewed_cleanup_plans.pop(plan_id, None)
            raise HTTPException(
                409, "That cleanup review expired. Build a fresh plan before removing files."
            )
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        pending = db.scalar(
            select(BackupRecord).where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "in_progress",
            )
        )
        if pending is not None or profile.id in ctx.recovery_drill_profiles:
            raise HTTPException(
                409, "Cleanup is unavailable while a backup or recovery drill is in progress."
            )
        verified = verified_cleanup_backup(profile, db)
        if verified is None or verified.id != plan.verified_backup_id:
            raise HTTPException(
                409,
                "The verified backup changed. Build a fresh cleanup review before removing files.",
            )
        try:
            removed = await asyncio.to_thread(
                remove_cleanup_targets, ctx.config.data_dir, list(plan.targets)
            )
        except OSError as exc:
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="world_cleanup",
                    result="failed",
                    safe_detail=f"Cleanup refused for {profile.name}: {exc}",
                )
            )
            db.commit()
            raise HTTPException(409, str(exc)) from exc
        target_paths = {target.relative_path for target in plan.targets}
        for capture in db.scalars(
            select(DiagnosticCapture).where(DiagnosticCapture.profile_id == profile.id)
        ):
            if capture.output_file in target_paths:
                capture.status = "expired"
                capture.detail = (
                    "The local diagnostic transcript was removed through reviewed cleanup."
                )
        ctx.reviewed_cleanup_plans.pop(plan.id, None)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="world_cleanup",
                result="success",
                safe_detail=(
                    f"Removed {removed} reviewed incomplete or expired private artifact(s) for "
                    f"{profile.name}; worlds and recovery copies were not included"
                ),
            )
        )
        db.commit()
        return {
            "removed": removed,
            "result": (
                f"Removed {removed} reviewed private artifact(s). No world, completed backup, "
                "or recovery copy was included."
            ),
        }

    @router.post("/api/v1/profiles/{profile_id}/backup-destinations/check")
    async def check_backup_destinations(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        """Test each approved destination with a private write/read/remove nonce."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        primary = backup_directory(ctx.config.data_dir, profile.id)
        destinations: list[tuple[str, str, Path, Path]] = [
            ("Blockstead local backup storage", str(primary), primary, ctx.config.data_dir)
        ]
        for raw in ctx.configured_backup_destinations(profile):
            root = Path(raw)
            destinations.append(
                (
                    "Approved backup destination",
                    raw,
                    root / "blockstead-backups" / profile.id,
                    root,
                )
            )
        results = await asyncio.gather(
            *[
                asyncio.to_thread(check_backup_destination, target, root)
                for _, _, target, root in destinations
            ]
        )
        checked_at = datetime.now(UTC)
        payloads: list[dict[str, object]] = []
        destination_available: list[bool] = []
        for (label, configured_path, _, _), result in zip(destinations, results, strict=True):
            db.execute(
                delete(BackupDestinationCheck).where(
                    BackupDestinationCheck.profile_id == profile.id,
                    BackupDestinationCheck.destination_path == configured_path,
                )
            )
            record = BackupDestinationCheck(
                profile_id=profile.id,
                destination_path=configured_path,
                label=label,
                state=str(result["state"]),
                write_verified=bool(result["write_verified"]),
                read_verified=bool(result["read_verified"]),
                detail=str(result["detail"]),
                checked_at=checked_at,
            )
            db.add(record)
            destination_available.append(result["state"] == "available")
            payloads.append(
                {
                    "label": label,
                    "configured_path": configured_path,
                    "last_check": {
                        **result,
                        "checked_at": checked_at.isoformat(),
                    },
                }
            )
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="backup_destination_check",
                result=("success" if all(destination_available) else "warning"),
                safe_detail=(
                    f"Tested {len(payloads)} backup destination(s) with private temporary "
                    "write/read/remove evidence"
                ),
            )
        )
        db.commit()
        return {"destinations": payloads}

    @router.get("/api/v1/profiles/{profile_id}/world-care")
    def profile_world_care(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        """Return read-only world, backup, destination, and recovery evidence."""

        admin, _ = ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        properties = read_properties(directory)
        roots = backup_world_roots(directory)
        world_entries = [{"name": root.name, "size_bytes": tree_size(root)} for root in roots]
        world_bytes = strict_world_size(directory, properties)
        try:
            server_disk = disk_payload(directory)
        except OSError:
            server_disk = disk_payload(ctx.config.server_root)

        primary_backup = backup_directory(ctx.config.data_dir, profile.id)
        backup_size = tree_size(primary_backup)
        latest_checks: dict[str, BackupDestinationCheck] = {}
        for check in db.scalars(
            select(BackupDestinationCheck)
            .where(BackupDestinationCheck.profile_id == profile.id)
            .order_by(BackupDestinationCheck.checked_at.desc())
        ):
            latest_checks.setdefault(check.destination_path, check)
        destinations: list[dict[str, object]] = [
            {
                "label": "Blockstead local backup storage",
                "configured_path": str(primary_backup),
                "stored_bytes": backup_size,
                "disk": disk_payload(primary_backup),
                "last_check": (
                    destination_check_payload(latest_checks[str(primary_backup)])
                    if str(primary_backup) in latest_checks
                    else None
                ),
            }
        ]
        for raw in ctx.configured_backup_destinations(profile):
            destination = Path(raw) / "blockstead-backups" / profile.id
            destinations.append(
                {
                    "label": "Approved backup destination",
                    "configured_path": raw,
                    "stored_bytes": tree_size(destination),
                    "disk": disk_payload(destination),
                    "last_check": (
                        destination_check_payload(latest_checks[raw])
                        if raw in latest_checks
                        else None
                    ),
                }
            )

        recovery = recovery_snapshot_entries(directory, ctx.config.data_dir, profile.id)
        backups = db.scalars(
            select(BackupRecord)
            .where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "completed",
            )
            .order_by(BackupRecord.created_at.desc())
        ).all()
        latest = backups[0] if backups else None
        if admin.role == "viewer":
            server_disk["path"] = ""
            for destination_payload in destinations:
                destination_payload["configured_path"] = ""
                destination_payload["disk"] = {
                    **cast(dict[str, object], destination_payload["disk"]),
                    "path": "",
                }
        return {
            "worlds": world_entries,
            "world_size_bytes": world_bytes,
            "disk": server_disk,
            "last_verified_backup": (
                ctx.backup_payload(latest, viewer=admin.role == "viewer") if latest else None
            ),
            "backup_destinations": destinations,
            "recovery": {
                "entries": recovery,
                "total_bytes": sum(
                    size for entry in recovery if isinstance((size := entry.get("size_bytes")), int)
                ),
            },
            "cleanup": {
                "available": True,
                "detail": (
                    "Build a reviewed cleanup plan to inspect exact stale private artifacts. "
                    "Worlds, completed backups, and recovery copies are never included."
                ),
            },
        }

    return router
