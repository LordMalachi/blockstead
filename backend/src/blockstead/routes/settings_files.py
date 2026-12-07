"""Server settings, overview, files workspace, diagnostics captures, and troubleshooting routes."""

import asyncio
import logging
import re
import secrets
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, cast

import psutil
from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import app as app_mod
from ..app_context import AppContext
from ..daily_summary import build_daily_summary
from ..diagnostic_captures import DiagnosticCaptureError, resolve_capture_path, write_transcript
from ..distributions import DISTRIBUTIONS, LaunchPlanError, launch_arguments
from ..file_paths import CATEGORIES as FILE_CATEGORIES
from ..file_paths import FileCategory, FilePathError
from ..java_runtime import find_java
from ..models import (
    AuditEvent,
    AutomationEvent,
    BackupRecord,
    DiagnosticCapture,
    MetricSample,
    PerformanceSample,
    Profile,
    Schedule,
)
from ..overview import join_details, minecraft_status_probe, read_properties
from ..performance import (
    PERFORMANCE_SAMPLING_PERIOD_SECONDS,
    PERFORMANCE_SOURCE,
    performance_capable,
)
from ..process import InvalidTransition
from ..scheduler import next_executions
from ..schemas import (
    DiagnosticCaptureRequest,
    FileEditRequest,
    FileRenameRequest,
    PlayerActionRequest,
    RawSettingsUpdateRequest,
    SettingsUpdateRequest,
)
from ..server_files import (
    STOPPED_REQUIRED_CATEGORIES,
    FileConflictError,
    apply_file_edit,
    delete_file,
    extract_archive_into,
    list_category,
    preview_file_edit,
    read_file_content,
    read_players,
    read_settings,
    rename_file,
    resolve_download_path,
    resolve_upload_target,
)
from ..server_settings import (
    SettingsConflictError,
    SettingsValidationError,
    apply_raw_settings,
    apply_settings_update,
    preview_raw_settings,
    preview_settings_update,
    read_raw_settings,
)
from ..troubleshooting import (
    TroubleshootingContext,
    TroubleshootingRepairRequest,
    TroubleshootingRequest,
)
from ..troubleshooting import assess as assess_troubleshooting
from ..troubleshooting import catalog as troubleshooting_catalog


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/profiles/{profile_id}/settings")
    def profile_settings(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return read_settings(ctx.profile_directory(profile_id, db)).model_dump()

    @router.post("/api/v1/profiles/{profile_id}/settings/preview")
    def preview_profile_settings(
        profile_id: str, payload: SettingsUpdateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        requested = {change.key: change.value for change in payload.changes}
        try:
            preview = preview_settings_update(
                ctx.profile_directory(profile_id, db), payload.revision, requested
            )
        except SettingsConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SettingsValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        return preview.model_dump()

    @router.put("/api/v1/profiles/{profile_id}/settings")
    def update_profile_settings(
        profile_id: str, payload: SettingsUpdateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        requested = {change.key: change.value for change in payload.changes}
        try:
            result = apply_settings_update(
                ctx.profile_directory(profile_id, db),
                ctx.config.data_dir,
                profile_id,
                payload.revision,
                requested,
            )
        except SettingsConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SettingsValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                409,
                "Blockstead could not snapshot and safely replace server.properties.",
            ) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="settings_update",
                result="success",
                safe_detail=(
                    f"Updated {len(result.changes)} settings for profile {profile_id}; "
                    f"recovery snapshot {result.snapshot_name}"
                ),
            )
        )
        db.commit()
        return result.model_dump()

    @router.get("/api/v1/profiles/{profile_id}/settings/raw")
    def profile_settings_raw(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return read_raw_settings(ctx.profile_directory(profile_id, db)).model_dump()

    @router.post("/api/v1/profiles/{profile_id}/settings/raw/preview")
    def preview_profile_settings_raw(
        profile_id: str, payload: RawSettingsUpdateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        try:
            preview = preview_raw_settings(
                ctx.profile_directory(profile_id, db), payload.revision, payload.content
            )
        except SettingsConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SettingsValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        return preview.model_dump()

    @router.put("/api/v1/profiles/{profile_id}/settings/raw")
    def update_profile_settings_raw(
        profile_id: str, payload: RawSettingsUpdateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        try:
            result = apply_raw_settings(
                ctx.profile_directory(profile_id, db),
                ctx.config.data_dir,
                profile_id,
                payload.revision,
                payload.content,
            )
        except SettingsConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SettingsValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                409,
                "Blockstead could not snapshot and safely replace server.properties.",
            ) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="settings_raw_update",
                result="success",
                safe_detail=(
                    f"Replaced server.properties for profile {profile_id} through the "
                    f"advanced editor; recovery snapshot {result.snapshot_name}"
                ),
            )
        )
        db.commit()
        return result.model_dump()

    def file_category(value: str) -> FileCategory:
        if value not in FILE_CATEGORIES:
            raise HTTPException(404, "That file category is not recognized.")
        return cast(FileCategory, value)

    def file_context(profile_id: str, db: Session) -> tuple[Profile, Path]:
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        return profile, ctx.profile_directory(profile_id, db)

    def require_stopped_for(category: FileCategory) -> None:
        if category in STOPPED_REQUIRED_CATEGORIES:
            ctx.require_server_stopped()

    @router.get("/api/v1/profiles/{profile_id}/files/{category}")
    def list_profile_files(
        profile_id: str, category: str, request: Request, db: Db, path: str = ""
    ) -> dict[str, object]:
        ctx.current(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        try:
            listing = list_category(
                directory,
                profile.distribution,
                kind,
                path,
                data_dir=ctx.config.data_dir,
                profile_id=profile.id,
                display_roots=ctx.display_roots(),
            )
        except FilePathError as exc:
            raise HTTPException(404, str(exc)) from exc
        return listing.model_dump()

    @router.get("/api/v1/profiles/{profile_id}/files/{category}/content")
    def profile_file_content(
        profile_id: str, category: str, path: str, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.current(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        try:
            content = read_file_content(
                directory,
                profile.distribution,
                kind,
                path,
                data_dir=ctx.config.data_dir,
                profile_id=profile.id,
                display_roots=ctx.display_roots(),
            )
        except FilePathError as exc:
            raise HTTPException(404, str(exc)) from exc
        return content.model_dump()

    @router.get("/api/v1/profiles/{profile_id}/files/{category}/download")
    def download_profile_file(
        profile_id: str, category: str, path: str, request: Request, db: Db
    ) -> FileResponse:
        admin, _ = ctx.current(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        try:
            target = resolve_download_path(
                directory,
                profile.distribution,
                kind,
                path,
                data_dir=ctx.config.data_dir,
                profile_id=profile.id,
            )
        except FilePathError as exc:
            raise HTTPException(404, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="file_download",
                result="success",
                safe_detail=f"Downloaded {kind}/{path}",
            )
        )
        db.commit()
        return FileResponse(target, filename=target.name)

    @router.post("/api/v1/profiles/{profile_id}/files/{category}/content/preview")
    def preview_profile_file_edit(
        profile_id: str, category: str, payload: FileEditRequest, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        try:
            preview = preview_file_edit(
                directory,
                profile.distribution,
                kind,
                payload.path,
                payload.revision,
                payload.content,
                data_dir=ctx.config.data_dir,
                profile_id=profile.id,
            )
        except FileConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except FilePathError as exc:
            raise HTTPException(409, str(exc)) from exc
        return preview.model_dump()

    @router.put("/api/v1/profiles/{profile_id}/files/{category}/content")
    def apply_profile_file_edit(
        profile_id: str, category: str, payload: FileEditRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        require_stopped_for(kind)
        try:
            result = apply_file_edit(
                directory,
                profile.distribution,
                kind,
                payload.path,
                payload.revision,
                payload.content,
                ctx.config.data_dir,
                profile.id,
                data_dir=ctx.config.data_dir,
            )
        except FileConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except FilePathError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="file_edit",
                result="success",
                safe_detail=(
                    f"Edited {kind}/{payload.path}; recovery snapshot {result.snapshot_name}"
                ),
            )
        )
        db.commit()
        return result.model_dump()

    @router.post("/api/v1/profiles/{profile_id}/files/{category}/rename")
    def rename_profile_file(
        profile_id: str, category: str, payload: FileRenameRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        require_stopped_for(kind)
        try:
            result = rename_file(
                directory,
                profile.distribution,
                kind,
                payload.path,
                payload.new_name,
                data_dir=ctx.config.data_dir,
                profile_id=profile.id,
            )
        except FilePathError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="file_rename",
                result="success",
                safe_detail=f"Renamed {kind}/{payload.path} to {result.path}",
            )
        )
        db.commit()
        return result.model_dump()

    @router.delete("/api/v1/profiles/{profile_id}/files/{category}")
    def delete_profile_file(
        profile_id: str, category: str, path: str, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        require_stopped_for(kind)
        try:
            result = delete_file(
                directory,
                profile.distribution,
                kind,
                path,
                ctx.config.data_dir,
                profile.id,
                datetime.now(timezone.utc),  # noqa: UP017
                data_dir=ctx.config.data_dir,
            )
        except FilePathError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="file_delete",
                result="success",
                safe_detail=(
                    f"Deleted {kind}/{path}; "
                    + (
                        f"recovery snapshot {result.snapshot_name}"
                        if result.snapshot_name
                        else f"preserved as {result.preserved_name}"
                    )
                ),
            )
        )
        db.commit()
        return result.model_dump()

    @router.post("/api/v1/profiles/{profile_id}/files/{category}/upload")
    async def upload_profile_files(
        profile_id: str,
        category: str,
        files: list[UploadFile],
        request: Request,
        db: Db,
        path: str = Form(""),
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        require_stopped_for(kind)
        if len(files) > 100:
            raise HTTPException(400, "Send the upload in smaller batches of files.")
        free_margin = 1 << 30
        budget = psutil.disk_usage(str(directory)).free - free_margin
        written = 0
        uploaded: list[str] = []
        for file in files:
            try:
                target = resolve_upload_target(
                    directory,
                    profile.distribution,
                    kind,
                    path,
                    file.filename or "",
                    data_dir=ctx.config.data_dir,
                    profile_id=profile.id,
                )
            except FilePathError as exc:
                raise HTTPException(409, str(exc)) from exc
            staging = target.with_name(f".{target.name}.{secrets.token_hex(8)}.part")
            try:
                with staging.open("wb") as output:
                    while chunk := await file.read(1 << 20):
                        written += len(chunk)
                        if written > budget:
                            raise HTTPException(
                                409,
                                "The computer does not have enough free disk space "
                                "for this upload. Free some space and try again.",
                            )
                        output.write(chunk)
                staging.replace(target)
            except OSError as exc:
                raise HTTPException(409, "The uploaded file could not be written.") from exc
            finally:
                staging.unlink(missing_ok=True)
            uploaded.append(file.filename or target.name)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="file_upload",
                result="success",
                safe_detail=f"Uploaded {len(uploaded)} file(s) to {kind}/{path}",
            )
        )
        db.commit()
        return {"uploaded": uploaded, "received_bytes": written}

    @router.post("/api/v1/profiles/{profile_id}/files/{category}/archive/extract")
    async def extract_profile_archive(
        profile_id: str,
        category: str,
        file: UploadFile,
        request: Request,
        db: Db,
        path: str = Form(""),
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        kind = file_category(category)
        profile, directory = file_context(profile_id, db)
        require_stopped_for(kind)
        if profile.id in ctx.extracting_profiles:
            raise HTTPException(
                409, "An archive extraction is already in progress for this server."
            )
        tmp_dir = ctx.config.data_dir / "file-uploads-tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        archive_path = tmp_dir / f"{profile.id}-{secrets.token_hex(8)}.zip"
        free_margin = 1 << 30
        budget = psutil.disk_usage(str(directory)).free - free_margin
        written = 0
        ctx.extracting_profiles.add(profile.id)
        try:
            with archive_path.open("wb") as output:
                while chunk := await file.read(1 << 20):
                    written += len(chunk)
                    if written > budget:
                        raise HTTPException(
                            409,
                            "The computer does not have enough free disk space "
                            "for this archive. Free some space and try again.",
                        )
                    output.write(chunk)
            try:
                result = await asyncio.to_thread(
                    extract_archive_into,
                    directory,
                    profile.distribution,
                    kind,
                    path,
                    archive_path,
                    datetime.now(timezone.utc),  # noqa: UP017
                    data_dir=ctx.config.data_dir,
                    profile_id=profile.id,
                )
            except FilePathError as exc:
                raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "The uploaded archive could not be written.") from exc
        finally:
            archive_path.unlink(missing_ok=True)
            ctx.extracting_profiles.discard(profile.id)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="file_archive_extract",
                result="success",
                safe_detail=(
                    f"Extracted archive into {kind}/{path}: "
                    f"{len(result.promoted)} item(s) added"
                    + (f", {len(result.preserved)} preserved" if result.preserved else "")
                ),
            )
        )
        db.commit()
        return result.model_dump()

    @router.get("/api/v1/profiles/{profile_id}/overview")
    async def profile_overview(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        admin, _ = ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        properties = read_properties(directory)
        active = ctx.app.state.active_profile_id == profile.id
        snapshot = ctx.manager.snapshot()
        state = str(snapshot["state"]) if active else "STOPPED"
        if state.startswith("ProcessState."):
            state = state.removeprefix("ProcessState.")

        latest_sample = db.scalar(
            select(MetricSample)
            .where(MetricSample.profile_id == profile.id)
            .order_by(MetricSample.created_at.desc())
            .limit(1)
        )
        now_utc = datetime.now(timezone.utc)  # noqa: UP017
        latest_at = latest_sample.created_at if latest_sample else None
        if latest_at is not None and latest_at.tzinfo is None:
            latest_at = latest_at.replace(tzinfo=timezone.utc)  # noqa: UP017
        if latest_at is None or now_utc - latest_at >= timedelta(seconds=50):
            sample = await asyncio.to_thread(
                ctx.collect_metric_sample, profile, include_process=active
            )
            db.add(sample)
            db.commit()

        samples = list(
            reversed(
                db.scalars(
                    select(MetricSample)
                    .where(MetricSample.profile_id == profile.id)
                    .order_by(MetricSample.created_at.desc())
                    .limit(72)
                ).all()
            )
        )

        def sample_payload(sample: MetricSample) -> dict[str, object]:
            created = sample.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)  # noqa: UP017
            return {
                "at": created.astimezone(timezone.utc).isoformat(),  # noqa: UP017
                "cpu_percent": sample.cpu_percent,
                "memory_percent": sample.memory_percent,
                "disk_percent": sample.disk_percent,
                "process_memory_bytes": sample.process_memory_bytes,
                "world_size_bytes": sample.world_size_bytes,
            }

        live_sample = samples[-1]
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(ctx.config.data_dir))
        uptime: float | None = None
        if active and ctx.manager.started_at is not None:
            uptime = max(0.0, (now_utc - ctx.manager.started_at).total_seconds())

        public_ip = await ctx.app.state.public_ip_discovery.discover()
        join = join_details(properties, public_ip)
        status_probe = (
            await minecraft_status_probe(properties) if active and state == "RUNNING" else None
        )
        if status_probe is not None:
            ctx.remember_status_probe(profile.id, cast(dict[str, object], status_probe))
        status = status_probe["status"] if status_probe is not None else None
        if active and state == "RUNNING":
            await ctx.sample_performance(profile)
        latest_performance = db.scalar(
            select(PerformanceSample)
            .where(PerformanceSample.profile_id == profile.id)
            .order_by(PerformanceSample.created_at.desc())
            .limit(1)
        )
        configured_max = 20
        try:
            possible_max = int(properties.get("max-players", "20"))
            if 1 <= possible_max <= 1000:
                configured_max = possible_max
        except ValueError:
            pass
        players = status or {"online": None, "max": configured_max, "sample": []}
        players["available"] = status is not None
        players["status_outcome"] = (
            status_probe["outcome"] if status_probe is not None else "not_running"
        )
        players["status_detail"] = (
            status_probe["detail"]
            if status_probe is not None
            else "Player and server-list status is checked while this server is running."
        )

        backup = db.scalar(
            select(BackupRecord)
            .where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "completed",
            )
            .order_by(BackupRecord.created_at.desc())
            .limit(1)
        )
        schedule = db.scalar(select(Schedule).where(Schedule.profile_id == profile.id))
        pending_events = db.scalars(
            select(AutomationEvent).where(
                AutomationEvent.profile_id == profile.id,
                AutomationEvent.completed_at.is_(None),
            )
        ).all()
        upcoming = next_executions(schedule, pending_events, datetime.now().astimezone(), limit=1)
        next_operation = (
            {"label": upcoming[0]["label"], "at": upcoming[0]["at"]} if upcoming else None
        )

        warnings: list[dict[str, str]] = []
        if state == "RUNNING" and latest_performance is not None:
            low_tps = (
                latest_performance.tps_one_minute is not None
                and latest_performance.tps_one_minute < 19.0
            )
            high_mspt = (
                latest_performance.mspt_five_seconds is not None
                and latest_performance.mspt_five_seconds > 50.0
            )
            if low_tps or high_mspt:
                warnings.append(
                    {
                        "code": "performance-evidence",
                        "title": "Tick performance needs a closer look",
                        "detail": (
                            "Recent Paper tick evidence crossed the normal 20 TPS / 50 MSPT "
                            "threshold. Capture a bounded local Spark profile before "
                            "changing settings."
                        ),
                        "to": f"/servers/{profile.id}/overview#performance-heading",
                        "severity": "warning",
                    }
                )
        if state in {"CRASHED", "DEGRADED"}:
            warnings.append(
                {
                    "code": "server-state",
                    "title": "Server needs attention",
                    "detail": str(snapshot["reason"]),
                    "to": f"/servers/{profile.id}/console",
                    "severity": "danger",
                }
            )
        if status_probe is not None and status_probe["outcome"] in {
            "timeout",
            "unreachable",
            "invalid_bind",
            "invalid_response",
        }:
            warnings.append(
                {
                    "code": "local-status",
                    "title": "Minecraft's local status check needs attention",
                    "detail": status_probe["detail"],
                    "to": f"/help?profile={profile.id}#server-troubleshooter",
                    "severity": "warning",
                }
            )
        if disk.percent >= 90:
            warnings.append(
                {
                    "code": "disk-space",
                    "title": "Storage is running low",
                    "detail": f"The Blockstead data disk is {disk.percent:.0f}% full.",
                    "to": "/system",
                    "severity": "danger" if disk.percent >= 95 else "warning",
                }
            )
        if backup is None:
            warnings.append(
                {
                    "code": "backup-missing",
                    "title": "This world has not been backed up",
                    "detail": "Create a verified backup before making important changes.",
                    "to": f"/servers/{profile.id}/backups",
                    "severity": "warning",
                }
            )
        else:
            backup_at = backup.created_at
            if backup_at.tzinfo is None:
                backup_at = backup_at.replace(tzinfo=timezone.utc)  # noqa: UP017
            if now_utc - backup_at > timedelta(days=7):
                warnings.append(
                    {
                        "code": "backup-stale",
                        "title": "The latest backup is over a week old",
                        "detail": "Create a fresh backup to keep recovery current.",
                        "to": f"/servers/{profile.id}/backups",
                        "severity": "warning",
                    }
                )
        if join["local_only"]:
            warnings.append(
                {
                    "code": "local-bind",
                    "title": "Only this computer can join",
                    "detail": "The server is bound to a loopback address in server.properties.",
                    "to": f"/servers/{profile.id}/settings",
                    "severity": "warning",
                }
            )
        if join["public"]["state"] == "unavailable":
            warnings.append(
                {
                    "code": "public-address-unavailable",
                    "title": "Public Minecraft address could not be detected",
                    "detail": "Blockstead is not showing a guessed public address.",
                    "to": f"/servers/{profile.id}/overview#connection-help",
                    "severity": "warning",
                }
            )

        info = DISTRIBUTIONS.get(profile.distribution, DISTRIBUTIONS["unknown"])
        required = (
            None
            if profile.is_fixture
            else app_mod.required_java_major(profile.minecraft_version)
        )
        runtimes = [] if profile.is_fixture else app_mod.discover_java_runtimes()
        selected = find_java(required, runtimes)
        launch_problem: str | None = None
        if not profile.is_fixture:
            if profile.distribution == "unknown":
                launch_problem = "The server distribution was not recognized."
            else:
                try:
                    launch_arguments(profile.distribution, directory)
                except LaunchPlanError as exc:
                    launch_problem = str(exc)
        if launch_problem:
            warnings.append(
                {
                    "code": "launch-files",
                    "title": "Launcher needs attention",
                    "detail": launch_problem,
                    "to": f"/servers/{profile.id}/overview#readiness",
                    "severity": "warning",
                }
            )
        if not profile.is_fixture and selected is None:
            warnings.append(
                {
                    "code": "java-runtime",
                    "title": f"Java {required or 'runtime'} is needed",
                    "detail": "Install a compatible Java runtime before starting this server.",
                    "to": f"/servers/{profile.id}/overview#readiness",
                    "severity": "warning",
                }
            )
        if not profile.is_fixture and not ctx.eula_accepted(directory):
            warnings.append(
                {
                    "code": "eula",
                    "title": "Minecraft EULA acceptance is required",
                    "detail": "Review and accept the EULA before the first launch.",
                    "to": f"/servers/{profile.id}/overview#readiness",
                    "severity": "warning",
                }
            )

        category_links = {
            "manual_backup": "backups",
            "backup_restore": "backups",
            "backup_recovery_drill": "backups",
            "backup_destination_check": "world-care",
            "world_cleanup": "world-care",
            "diagnostic_capture": "overview",
            "backup_policy": "backups",
            "server_start": "console",
            "server_restart": "console",
            "console_command": "console",
            "player_action": "players",
            "settings_update": "settings",
            "settings_raw_update": "settings",
            "schedule_update": "schedule",
            "extension_install": "mods",
            "extension_toggle": "mods",
            "extension_remove": "mods",
            "extension_upload": "mods",
            "shared_map_profile": "mods",
            "mod_config_update": "mods",
        }
        activity: list[dict[str, str]] = []
        events = db.scalars(select(AuditEvent).order_by(AuditEvent.created_at.desc()).limit(50))
        for event in events:
            if event.profile_id != profile.id and (
                event.profile_id is not None
                or (profile.id not in event.safe_detail and profile.name not in event.safe_detail)
            ):
                continue
            created = event.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)  # noqa: UP017
            section = category_links.get(event.category, "overview")
            activity.append(
                {
                    "id": event.id,
                    "category": event.category,
                    "result": event.result,
                    "detail": event.safe_detail,
                    "created_at": created.astimezone(timezone.utc).isoformat(),  # noqa: UP017
                    "to": f"/servers/{profile.id}/{section}",
                }
            )
            if len(activity) == 5:
                break

        backup_payload_value = (
            ctx.backup_payload(backup, viewer=admin.role == "viewer") if backup else None
        )
        performance_supported = performance_capable(profile.distribution)
        performance_sampled_at: str | None = None
        if latest_performance is not None:
            sampled_at = latest_performance.created_at
            if sampled_at.tzinfo is None:
                sampled_at = sampled_at.replace(tzinfo=timezone.utc)  # noqa: UP017
            performance_sampled_at = sampled_at.astimezone(timezone.utc).isoformat()  # noqa: UP017
        if not performance_supported:
            performance_detail = (
                f"{info.label} does not expose a supported Blockstead TPS/MSPT source. "
                "These values are omitted rather than guessed."
            )
            performance_state = "unsupported"
        elif state != "RUNNING":
            performance_detail = (
                "Performance sampling is available while this Paper server is running. "
                "No current value is being claimed while it is stopped."
            )
            performance_state = "not_running"
        elif latest_performance is None:
            performance_detail = "Waiting for the first bounded Paper performance response."
            performance_state = "waiting"
        else:
            performance_detail = latest_performance.detail
            performance_values = (
                latest_performance.tps_one_minute is not None
                and latest_performance.mspt_five_seconds is not None
            )
            performance_state = "available" if performance_values else "partial"
        current_metrics: dict[str, object] = sample_payload(live_sample)
        current_metrics.update(
            {
                "memory_used_bytes": memory.used,
                "memory_total_bytes": memory.total,
                "disk_used_bytes": disk.used,
                "disk_total_bytes": disk.total,
            }
        )
        state_payload = {
            "value": state,
            "reason": snapshot["reason"] if active else "This server is not running.",
            "uptime_seconds": uptime,
        }
        daily_summary = build_daily_summary(
            profile={"id": profile.id, "name": profile.name},
            state=state_payload,
            join=join,
            players=players,
            backup=backup_payload_value,
            next_operation=next_operation,
            warnings=warnings,
        )
        return {
            "state": state_payload,
            "join": join,
            "players": players,
            "metrics": {
                "current": current_metrics,
                "history": [sample_payload(sample) for sample in samples],
            },
            "last_backup": backup_payload_value,
            "next_operation": next_operation,
            "warnings": warnings,
            "activity": activity,
            "performance": {
                "state": performance_state,
                "available": performance_state == "available",
                "source": PERFORMANCE_SOURCE if performance_supported else None,
                "sampling_period_seconds": (
                    PERFORMANCE_SAMPLING_PERIOD_SECONDS if performance_supported else None
                ),
                "sampled_at": performance_sampled_at,
                "tps": (
                    {
                        "one_minute": latest_performance.tps_one_minute,
                        "five_minutes": latest_performance.tps_five_minutes,
                        "fifteen_minutes": latest_performance.tps_fifteen_minutes,
                    }
                    if latest_performance is not None
                    and performance_state in {"available", "partial"}
                    else None
                ),
                "mspt": (
                    {
                        "five_seconds": latest_performance.mspt_five_seconds,
                        "ten_seconds": latest_performance.mspt_ten_seconds,
                        "sixty_seconds": latest_performance.mspt_sixty_seconds,
                    }
                    if latest_performance is not None
                    and performance_state in {"available", "partial"}
                    else None
                ),
                "detail": performance_detail,
            },
            "capabilities": {
                "tps": performance_supported,
                "mspt": performance_supported,
                "distribution_label": info.label,
            },
            "daily_summary": daily_summary,
        }

    def diagnostic_capture_payload(record: DiagnosticCapture) -> dict[str, object]:
        def timestamp(value: datetime | None) -> str | None:
            if value is None:
                return None
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            return value.astimezone(UTC).isoformat()

        output_available = False
        if record.output_file:
            try:
                resolve_capture_path(ctx.config.data_dir, record.profile_id, record.output_file)
                output_available = True
            except DiagnosticCaptureError:
                pass
        return {
            "id": record.id,
            "profile_id": record.profile_id,
            "source": record.source,
            "kind": record.kind,
            "duration_seconds": record.duration_seconds,
            "status": record.status,
            "size_bytes": record.size_bytes,
            "detail": record.detail,
            "created_at": timestamp(record.created_at),
            "completed_at": timestamp(record.completed_at),
            "output_available": output_available,
            "download_url": (
                f"/api/v1/profiles/{record.profile_id}/diagnostic-captures/{record.id}/download"
                if output_available
                else None
            ),
        }

    async def log_lines_after(
        profile_id: str, after_sequence: int, timeout_seconds: float
    ) -> list[str]:
        deadline = time.monotonic() + timeout_seconds
        lines: list[str] = []
        seen: set[int] = set()
        while True:
            for event in ctx.manager.logs():
                if (
                    event.sequence > after_sequence
                    and event.sequence not in seen
                    and event.profile_id == profile_id
                ):
                    seen.add(event.sequence)
                    lines.append(event.line)
            if time.monotonic() >= deadline:
                return lines
            await asyncio.sleep(0.05)

    def profiler_is_confirmed_idle(lines: list[str]) -> bool:
        joined = "\n".join(lines).casefold()
        return bool(
            re.search(r"(?:no|not)\s+(?:spark\s+)?profiler.*(?:active|running)", joined)
            or re.search(r"(?:profiler).*(?:not\s+running|inactive)", joined)
        )

    @router.get("/api/v1/profiles/{profile_id}/diagnostic-captures")
    def list_diagnostic_captures(
        profile_id: str, request: Request, db: Db
    ) -> list[dict[str, object]]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        captures = db.scalars(
            select(DiagnosticCapture)
            .where(DiagnosticCapture.profile_id == profile.id)
            .order_by(DiagnosticCapture.created_at.desc())
            .limit(20)
        ).all()
        return [diagnostic_capture_payload(capture) for capture in captures]

    @router.get("/api/v1/profiles/{profile_id}/diagnostic-captures/{capture_id}/download")
    def download_diagnostic_capture(
        profile_id: str, capture_id: str, request: Request, db: Db
    ) -> FileResponse:
        ctx.current(request, db)
        capture = db.get(DiagnosticCapture, capture_id)
        if capture is None or capture.profile_id != profile_id or not capture.output_file:
            raise HTTPException(404, "That local diagnostic capture was not found.")
        try:
            output = resolve_capture_path(ctx.config.data_dir, profile_id, capture.output_file)
        except DiagnosticCaptureError as exc:
            raise HTTPException(404, str(exc)) from exc
        return FileResponse(
            output,
            filename=f"blockstead-spark-profile-{capture.id[:8]}.txt",
            media_type="text/plain; charset=utf-8",
        )

    @router.post("/api/v1/profiles/{profile_id}/diagnostic-captures", status_code=201)
    async def create_diagnostic_capture(
        profile_id: str,
        payload: DiagnosticCaptureRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        """Run a bounded Spark profiler and retain only local owner evidence."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        if not performance_capable(profile.distribution):
            raise HTTPException(
                409,
                "This profile does not expose Blockstead's supported Spark profiler capability.",
            )
        snapshot = ctx.manager.snapshot()
        if ctx.app.state.active_profile_id != profile.id or snapshot["state"] != "RUNNING":
            raise HTTPException(
                409, "Start this Paper server before capturing a performance profile."
            )
        if profile.id in ctx.diagnostic_capture_profiles:
            raise HTTPException(409, "A diagnostic capture is already in progress for this server.")

        capture = DiagnosticCapture(
            profile_id=profile.id,
            source="Paper bundled spark profiler",
            kind="spark_profiler",
            duration_seconds=payload.duration_seconds,
            status="in_progress",
            detail="Checking whether Spark is idle before starting a bounded local profile.",
            created_at=datetime.now(UTC),
        )
        db.add(capture)
        db.commit()
        ctx.diagnostic_capture_profiles.add(profile.id)
        profiler_started = False
        try:
            async with ctx.performance_lock:
                before_info = ctx.manager.logs()[-1].sequence if ctx.manager.logs() else 0
                await ctx.manager.command("spark profiler info")
                info_lines = await log_lines_after(profile.id, before_info, 1.0)
                if not profiler_is_confirmed_idle(info_lines):
                    raise ValueError(
                        "Blockstead could not confirm that Spark's profiler is idle. "
                        "Stop or cancel any existing Spark profile first."
                    )

                before_profile = (
                    ctx.manager.logs()[-1].sequence if ctx.manager.logs() else before_info
                )
                await ctx.manager.command("spark profiler start")
                profiler_started = True
                start_lines = await log_lines_after(profile.id, before_profile, 1.0)
                start_text = "\n".join(start_lines).casefold()
                if "already running" in start_text or "could not start" in start_text:
                    raise ValueError("Spark did not start a new profiler for this capture.")

                await asyncio.sleep(payload.duration_seconds)
                before_stop = (
                    ctx.manager.logs()[-1].sequence if ctx.manager.logs() else before_profile
                )
                await ctx.manager.command("spark profiler stop --save-to-file")
                profiler_started = False
                stop_lines = await log_lines_after(profile.id, before_stop, 2.0)
                raw_lines = [*info_lines, *start_lines, *stop_lines][-500:]
                transcript = "\n".join(
                    [
                        "Blockstead local Spark profiler capture",
                        f"Profile: {profile.name}",
                        f"Duration: {payload.duration_seconds} seconds",
                        "Spark was stopped with --save-to-file; no viewer upload was requested.",
                        "",
                        *raw_lines,
                        "",
                    ]
                )
                output_file, size_bytes = await asyncio.to_thread(
                    write_transcript,
                    ctx.config.data_dir,
                    profile.id,
                    capture.id,
                    transcript,
                )
                capture.status = "completed"
                capture.output_file = output_file
                capture.size_bytes = size_bytes
                capture.detail = (
                    "Spark was profiled for the selected duration and stopped with a local "
                    "save request. The raw console transcript stays private until download."
                )
                capture.completed_at = datetime.now(UTC)
                db.add(
                    AuditEvent(
                        admin_id=admin.id,
                        profile_id=profile.id,
                        category="diagnostic_capture",
                        result="success",
                        safe_detail=(
                            f"Captured a {payload.duration_seconds}-second local Spark profile for "
                            f"{profile.name}; output was not uploaded"
                        ),
                    )
                )
                db.commit()
                return diagnostic_capture_payload(capture)
        except asyncio.CancelledError:
            if profiler_started:
                try:
                    await asyncio.shield(ctx.manager.command("spark profiler cancel"))
                except (InvalidTransition, ValueError):
                    pass
            capture.status = "failed"
            capture.detail = "The local Spark diagnostic capture was cancelled before completion."
            capture.completed_at = datetime.now(UTC)
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="diagnostic_capture",
                    result="failed",
                    safe_detail=f"Local Spark diagnostic capture was cancelled for {profile.name}",
                )
            )
            db.commit()
            raise
        except (DiagnosticCaptureError, InvalidTransition, ValueError) as exc:
            if profiler_started:
                try:
                    await ctx.manager.command("spark profiler cancel")
                except (InvalidTransition, ValueError):
                    pass
            capture.status = "failed"
            capture.detail = str(exc)
            capture.completed_at = datetime.now(UTC)
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="diagnostic_capture",
                    result="failed",
                    safe_detail=(
                        f"Local Spark diagnostic capture failed for {profile.name}: {exc}"
                    ),
                )
            )
            db.commit()
            raise HTTPException(409, str(exc)) from exc
        finally:
            ctx.diagnostic_capture_profiles.discard(profile.id)

    @router.get("/api/v1/troubleshooting/problems")
    def troubleshooting_problems(request: Request, db: Db) -> dict[str, object]:
        """Return the versioned, non-executable troubleshooting catalog."""

        ctx.current(request, db)
        return troubleshooting_catalog().model_dump()

    @router.post("/api/v1/profiles/{profile_id}/troubleshooting/assess")
    async def troubleshoot_profile(
        profile_id: str,
        payload: TroubleshootingRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        """Run bounded read-only checks for one selected troubleshooting playbook."""

        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        properties = read_properties(directory)
        active = ctx.app.state.active_profile_id == profile.id
        snapshot = ctx.manager.snapshot()
        state = str(snapshot["state"]) if active else "STOPPED"
        if state.startswith("ProcessState."):
            state = state.removeprefix("ProcessState.")
        status_probe = (
            await minecraft_status_probe(properties)
            if active and state in {"RUNNING", "DEGRADED"}
            else None
        )
        if status_probe is not None:
            ctx.remember_status_probe(profile.id, cast(dict[str, object], status_probe))
        status = status_probe["status"] if status_probe is not None else None
        public_ip = (
            await ctx.app.state.public_ip_discovery.discover()
            if payload.problem_id == "public_connection"
            else {
                "available": False,
                "ip": None,
                "detail": "Public-IP discovery was not needed for this playbook.",
            }
        )
        join = join_details(properties, public_ip)

        required: int | None = None
        compatible_java: bool | None = True
        eula: bool | None = None
        launch_problem: str | None = None
        if not profile.is_fixture and payload.problem_id == "server_wont_start":
            required = app_mod.required_java_major(profile.minecraft_version)
            runtimes = app_mod.discover_java_runtimes()
            compatible_java = (
                find_java(required, runtimes) is not None if required is not None else None
            )
            eula = ctx.eula_accepted(directory)
            if profile.distribution == "unknown":
                launch_problem = "The distribution of this server folder was not recognized."
            else:
                try:
                    launch_arguments(profile.distribution, directory)
                except LaunchPlanError as exc:
                    launch_problem = str(exc)

        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(ctx.config.data_dir))
        errors = [
            str(entry["message"])
            for entry in reversed(ctx.diagnostics.tail(6, logging.WARNING))
        ]
        assessment = assess_troubleshooting(
            payload,
            TroubleshootingContext(
                profile_id=profile.id,
                profile_name=profile.name,
                distribution=profile.distribution,
                minecraft_version=profile.minecraft_version,
                state=state,
                selected_server_active=active,
                state_reason=str(snapshot["reason"]) if active else "This server is stopped.",
                properties=properties,
                players=read_players(directory),
                local_status_responded=(status is not None)
                if active and state in {"RUNNING", "DEGRADED"}
                else None,
                local_status_outcome=(
                    str(status_probe["outcome"]) if status_probe is not None else None
                ),
                join=cast(dict[str, object], join),
                eula_accepted=eula,
                required_java_major=required,
                compatible_java_found=compatible_java,
                launch_problem=launch_problem,
                disk_percent=float(disk.percent),
                memory_percent=float(memory.percent),
                cpu_percent=float(psutil.cpu_percent(interval=None)),
                recent_errors=errors,
            ),
        )
        return assessment.model_dump()

    @router.post("/api/v1/profiles/{profile_id}/connection/enable-lan")
    def enable_profile_lan_connections(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        """Safely clear a loopback-only bind after an explicit owner request."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        snapshot = ctx.manager.snapshot()
        if ctx.app.state.active_profile_id == profile.id and snapshot["state"] in {
            "RUNNING",
            "STARTING",
            "STOPPING",
            "DEGRADED",
        }:
            raise HTTPException(
                409,
                "Stop this Minecraft server before changing its network bind address.",
            )
        directory = ctx.profile_directory(profile_id, db)
        bind = read_properties(directory).get("server-ip", "").strip()
        if bind not in {"127.0.0.1", "::1", "localhost"}:
            raise HTTPException(
                409,
                "This repair is only available when server.properties uses a loopback address.",
            )
        view = read_settings(directory)
        if view.revision is None:
            raise HTTPException(409, "No editable server.properties file was found.")
        try:
            result = apply_settings_update(
                directory,
                ctx.config.data_dir,
                profile_id,
                view.revision,
                {"server-ip": ""},
            )
        except SettingsConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except SettingsValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                409,
                "Blockstead could not snapshot and safely replace server.properties.",
            ) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="connection_repair",
                result="success",
                safe_detail=(
                    "Cleared the loopback server bind for profile "
                    f"{profile_id}; recovery snapshot {result.snapshot_name}"
                ),
            )
        )
        db.commit()
        return {
            "detail": "Local-network listening is enabled. Restart Minecraft before testing it.",
            "snapshot_name": result.snapshot_name,
        }

    @router.post("/api/v1/profiles/{profile_id}/troubleshooting/repair")
    async def repair_troubleshooting_problem(
        profile_id: str,
        payload: TroubleshootingRepairRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        """Execute one registered repair after rechecking its applicability."""

        if payload.action_id == "enable_lan":
            return enable_profile_lan_connections(profile_id, request, db)

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        snapshot = ctx.manager.snapshot()
        state = str(snapshot["state"])
        if state.startswith("ProcessState."):
            state = state.removeprefix("ProcessState.")
        if ctx.app.state.active_profile_id != profile.id or state != "RUNNING":
            raise HTTPException(
                409,
                "This repair is only available while the selected server is running.",
            )
        assert payload.player_name is not None
        directory = ctx.profile_directory(profile_id, db)
        players = read_players(directory)
        normalized = payload.player_name.casefold()
        if payload.action_id == "allowlist_add":
            whitelist_enabled = (
                read_properties(directory).get("white-list", "false").strip().casefold() == "true"
            )
            if not whitelist_enabled:
                raise HTTPException(409, "The allowlist is no longer enabled for this server.")
            if not players.allowlist.readable:
                raise HTTPException(409, "The server allowlist could not be read safely.")
            if normalized in {entry.name.casefold() for entry in players.allowlist.players}:
                raise HTTPException(409, "That player is already on the allowlist.")
            player_request = PlayerActionRequest(
                action="whitelist_add", player=payload.player_name
            )
            detail = f"Requested allowlist access for {payload.player_name}"
        else:
            if not players.bans.readable:
                raise HTTPException(409, "The banned-player list could not be read safely.")
            if normalized not in {entry.name.casefold() for entry in players.bans.players}:
                raise HTTPException(409, "That player is no longer banned.")
            player_request = PlayerActionRequest(action="pardon", player=payload.player_name)
            detail = f"Requested pardon for {payload.player_name}"
        try:
            await ctx.manager.command(player_request.console_command)
        except (InvalidTransition, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="troubleshooting_repair",
                result="accepted",
                safe_detail=f"{detail} on {profile.name} through Server Troubleshooting",
            )
        )
        db.commit()
        return {
            "status": "accepted",
            "detail": (
                f"Minecraft accepted the repair command for {payload.player_name}. "
                "Blockstead will check the evidence again."
            ),
        }

    @router.post("/api/v1/profiles/{profile_id}/connection/refresh")
    async def refresh_profile_connection(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        """Retry the bounded public-IP lookup at the owner's request."""

        ctx.mutation(request, db)
        properties = read_properties(ctx.profile_directory(profile_id, db))
        public_ip = await ctx.app.state.public_ip_discovery.discover(force=True)
        return cast(dict[str, object], join_details(properties, public_ip))

    return router
