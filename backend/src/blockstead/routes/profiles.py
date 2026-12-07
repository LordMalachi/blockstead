"""Profile import, lifecycle, removal, and saved-setup routes."""

import asyncio
import hashlib
import json
import logging
import secrets
import shutil
from datetime import UTC, datetime, timezone
from pathlib import Path
from typing import Annotated, cast

import psutil
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import app as app_mod
from ..app_context import AppContext
from ..backups import RestoreError, backup_directory
from ..backups import world_roots as backup_world_roots
from ..import_scan import (
    UPLOAD_PREFIX,
    canonical_child,
    promote_staging,
    purge_stale_uploads,
    safe_relative_path,
)
from ..java_runtime import find_java
from ..loader_migration import world_roots as migration_world_roots
from ..models import (
    AuditEvent,
    BackupRecord,
    DiscordConnection,
    Profile,
    SavedSetup,
    SavedSetupVariant,
)
from ..overview import read_properties
from ..process import GRACEFUL_STOP_TIMEOUT, InvalidTransition
from ..provisioning import ProvisionError
from ..schemas import (
    EulaRequest,
    ImportRequest,
    ImportUploadFinish,
    ImportUploadStart,
    MinecraftVersionRequest,
    ProfileCreate,
    ProfileDeleteRequest,
    RuntimeSettingsRequest,
    SavedSetupCreateRequest,
    SavedSetupSwitchRequest,
    SavedSetupSwitchReviewRequest,
    SavedSetupVariantApplyRequest,
    SavedSetupVariantReviewRequest,
)
from ..security import require_role
from ..validation import (
    FieldError,
    FieldValidationError,
    ReasonCode,
    describe_directory_name,
    suggest_available_directory_name,
)
from ..world_care import tree_size
from .maintenance import build_loader_migration_review

log = logging.getLogger("blockstead.api")


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    def scan_error(exc: Exception) -> HTTPException:
        """Turn folder-scan failures into plain-language guidance, never raw errno text."""
        if isinstance(exc, PermissionError):
            return HTTPException(
                400,
                "Blockstead is not allowed to read that folder — home folders are "
                "private to your Linux account. Use the Import section's "
                "'From this computer' option to upload the folder instead.",
            )
        if isinstance(exc, FileNotFoundError):
            return HTTPException(
                400,
                "That folder was not found on this computer. Check the spelling, or "
                "use the Import section's 'From this computer' option to upload it.",
            )
        if isinstance(exc, ValueError):
            return HTTPException(400, str(exc))
        return HTTPException(400, "That folder could not be read.")

    @router.post("/api/v1/imports/scan")
    def import_scan(payload: ImportRequest, request: Request, db: Db) -> dict[str, object]:
        ctx.mutation(request, db)
        try:
            return app_mod.scan_server(Path(payload.path), ctx.config.server_root).model_dump()
        except (ValueError, OSError) as exc:
            raise scan_error(exc) from exc

    def upload_staging(upload_id: str) -> Path:
        staging = ctx.config.server_root / f"{UPLOAD_PREFIX}{upload_id}"
        if len(upload_id) != 32 or not upload_id.isalnum() or not staging.is_dir():
            raise HTTPException(404, "That upload was not found or has expired.")
        return staging

    def abandon_upload(staging: Path) -> None:
        shutil.rmtree(staging, ignore_errors=True)

    @router.post("/api/v1/imports/uploads", status_code=201)
    def import_upload_start(
        payload: ImportUploadStart, request: Request, db: Db
    ) -> dict[str, str]:
        ctx.mutation(request, db)
        purge_stale_uploads(ctx.config.server_root)
        name_error = describe_directory_name(payload.directory_name)
        if name_error is not None:
            raise FieldValidationError(400, name_error.message, fields=[name_error])
        if (ctx.config.server_root / payload.directory_name).exists():
            suggestion = suggest_available_directory_name(
                payload.directory_name,
                lambda candidate: (ctx.config.server_root / candidate).exists(),
            )
            message = (
                f"A server folder named {payload.directory_name} already exists. "
                "Choose a different name."
            )
            raise FieldValidationError(
                409,
                message,
                fields=[
                    FieldError(
                        field="directory_name",
                        reason=ReasonCode.ALREADY_EXISTS,
                        message=f"A server folder named {payload.directory_name} already exists.",
                        rule=None,
                        suggestion=suggestion,
                    )
                ],
            )
        token = secrets.token_hex(16)
        (ctx.config.server_root / f"{UPLOAD_PREFIX}{token}").mkdir(mode=0o755, parents=True)
        return {"upload_id": token}

    @router.post("/api/v1/imports/uploads/{upload_id}/files")
    async def import_upload_files(
        upload_id: str, files: list[UploadFile], request: Request, db: Db
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        staging = upload_staging(upload_id)
        if len(files) > 1000:
            raise HTTPException(400, "Send the upload in smaller batches of files.")
        free_margin = 1 << 30
        budget = psutil.disk_usage(str(ctx.config.server_root)).free - free_margin
        written = 0
        try:
            for file in files:
                destination = staging / safe_relative_path(file.filename or "")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("wb") as output:
                    while chunk := await file.read(1 << 20):
                        written += len(chunk)
                        if written > budget:
                            raise HTTPException(
                                409,
                                "The computer does not have enough free disk space "
                                "for this server folder. Free some space and start "
                                "the import again.",
                            )
                        output.write(chunk)
        except HTTPException:
            abandon_upload(staging)
            raise
        except ValueError as exc:
            abandon_upload(staging)
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            abandon_upload(staging)
            raise HTTPException(
                409, "The uploaded files could not be written. Start the import again."
            ) from exc
        return {"upload_id": upload_id, "received_files": len(files), "received_bytes": written}

    @router.post("/api/v1/imports/uploads/{upload_id}/finish", status_code=201)
    def import_upload_finish(
        upload_id: str, payload: ImportUploadFinish, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        staging = upload_staging(upload_id)
        name_error = describe_directory_name(payload.directory_name)
        if name_error is not None:
            abandon_upload(staging)
            raise FieldValidationError(400, name_error.message, fields=[name_error])
        if not any(staging.iterdir()):
            abandon_upload(staging)
            raise HTTPException(400, "The upload contained no files, so nothing was imported.")
        target = ctx.config.server_root / payload.directory_name
        if target.exists():
            abandon_upload(staging)
            suggestion = suggest_available_directory_name(
                payload.directory_name,
                lambda candidate: (ctx.config.server_root / candidate).exists(),
            )
            message = f"A server folder named {payload.directory_name} already exists."
            raise FieldValidationError(
                409,
                message,
                fields=[
                    FieldError(
                        field="directory_name",
                        reason=ReasonCode.ALREADY_EXISTS,
                        message=message,
                        rule=None,
                        suggestion=suggestion,
                    )
                ],
            )
        try:
            promote_staging(staging, target)
        except ValueError as exc:
            abandon_upload(staging)
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            abandon_upload(staging)
            raise HTTPException(
                409, "The imported folder could not be moved into place. Try again."
            ) from exc
        result = app_mod.scan_server(target, ctx.config.server_root)
        profile = Profile(
            name=payload.name.strip(),
            server_directory=result.canonical_path,
            distribution=result.distribution,
            minecraft_version=result.minecraft_version,
            loader_version=None,
            is_fixture=result.is_fixture,
        )
        db.add(profile)
        db.flush()
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="profile_import",
                result="success",
                safe_detail=f"Imported an uploaded {result.distribution} server folder",
            )
        )
        db.commit()
        ctx.events.publish("profiles_changed", {})
        return {"id": profile.id, "name": profile.name, **result.model_dump()}

    @router.delete("/api/v1/imports/uploads/{upload_id}", status_code=204)
    def import_upload_cancel(upload_id: str, request: Request, db: Db) -> None:
        ctx.mutation(request, db)
        abandon_upload(upload_staging(upload_id))

    @router.get("/api/v1/profiles")
    def list_profiles(request: Request, db: Db) -> list[dict[str, object]]:
        admin, _ = ctx.current(request, db)
        ctx.refresh_profile_facts(list(db.scalars(select(Profile)).all()), db)
        return [
            {
                "id": p.id,
                "name": p.name,
                "server_directory": p.server_directory if admin.role == "owner" else "",
                "distribution": p.distribution,
                "minecraft_version": p.minecraft_version,
                "loader_version": p.loader_version,
                "paper_build": p.paper_build,
                "is_fixture": p.is_fixture,
            }
            for p in db.scalars(select(Profile).order_by(Profile.created_at)).all()
        ]

    def profile_removal_payload(profile: Profile, db: Session) -> dict[str, object]:
        """Show the exact local data affected by record-only or permanent removal."""

        blockers: list[str] = []
        if ctx.app.state.active_profile_id == profile.id:
            blockers.append("Stop this server before removing it.")
        pending_backup = db.scalar(
            select(BackupRecord).where(
                BackupRecord.profile_id == profile.id,
                BackupRecord.status == "in_progress",
            )
        )
        if pending_backup is not None:
            blockers.append("Wait for the current backup to finish before removing it.")

        delete_files_blockers = list(blockers)
        worlds: list[dict[str, object]] = []
        try:
            directory = canonical_child(Path(profile.server_directory), ctx.config.server_root)
        except (ValueError, OSError):
            directory = Path(profile.server_directory).resolve(strict=False)
            delete_files_blockers.append(
                "The recorded server folder is not a safe individual folder inside the "
                "managed server root. Only remove the Blockstead record."
            )
        else:
            if ctx.overlapping_profiles(directory, db, exclude_profile_id=profile.id):
                delete_files_blockers.append(
                    "This server folder overlaps another managed profile. Only remove the "
                    "Blockstead record so shared files are not deleted."
                )
            worlds = [
                {
                    "name": root.name,
                    "path": str(root),
                    "size_bytes": tree_size(root),
                }
                for root in backup_world_roots(directory)
            ]

        local_backups = backup_directory(ctx.config.data_dir, profile.id).resolve(strict=False)
        external_backups = [
            str((Path(root) / "blockstead-backups" / profile.id).resolve(strict=False))
            for root in ctx.configured_backup_destinations(profile)
        ]
        return {
            "id": profile.id,
            "name": profile.name,
            "server_directory": str(directory),
            "worlds": worlds,
            "local_backup_directory": str(local_backups),
            "local_backups_present": local_backups.is_dir(),
            "external_backup_directories": external_backups,
            "can_remove_record": not blockers,
            "can_delete_files": not delete_files_blockers,
            "blockers": blockers,
            "delete_files_blockers": delete_files_blockers,
        }

    @router.get("/api/v1/profiles/{profile_id}/removal-review")
    def profile_removal_review(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That server was not found.")
        return profile_removal_payload(profile, db)

    @router.delete("/api/v1/profiles/{profile_id}")
    async def remove_profile(
        profile_id: str, payload: ProfileDeleteRequest, request: Request, db: Db
    ) -> dict[str, object]:
        """Remove one stopped profile, optionally including its local data."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That server was not found.")
        removal = profile_removal_payload(profile, db)
        if payload.confirm_name.strip() != profile.name:
            raise HTTPException(422, "Type this server's exact name to confirm removal.")
        blockers = cast(list[str], removal["blockers"])
        if blockers:
            raise HTTPException(409, blockers[0])

        discord_connection = db.scalar(
            select(DiscordConnection).where(DiscordConnection.profile_id == profile.id)
        )
        if discord_connection is not None:
            try:
                active_connector = getattr(ctx.app.state, "relay_connector", None)
                if (
                    active_connector is not None
                    and active_connector.connected
                    and discord_connection.relay_connection_id
                ):
                    await active_connector.send_profile_binding_unavailable(
                        discord_connection.relay_connection_id,
                        profile.id,
                        application_id=discord_connection.application_id,
                        guild_id=discord_connection.guild_id,
                        channel_id=discord_connection.channel_id,
                        reason="profile_deleted",
                    )
                else:
                    active_client = getattr(ctx.app.state, "relay_client", None)
                    if active_client is not None and discord_connection.relay_connection_id:
                        active_client.revoke_connection(discord_connection.relay_connection_id)
            except Exception:
                log.warning("Could not revoke the Discord binding before profile removal")

        if payload.delete_files:
            delete_blockers = cast(list[str], removal["delete_files_blockers"])
            if delete_blockers:
                raise HTTPException(409, delete_blockers[0])
            try:
                directory = canonical_child(Path(profile.server_directory), ctx.config.server_root)
            except (ValueError, OSError) as exc:
                raise HTTPException(
                    409, "The server folder is no longer inside the allowed server root."
                ) from exc
            if ctx.overlapping_profiles(directory, db, exclude_profile_id=profile.id):
                raise HTTPException(
                    409,
                    (
                        "The server files were not deleted because this profile folder overlaps "
                        "another managed server. Remove only the Blockstead profile record and "
                        "keep the files."
                    ),
                )
            try:
                shutil.rmtree(directory, onexc=app_mod.remove_readonly)
                local_backups = backup_directory(ctx.config.data_dir, profile.id)
                if local_backups.exists():
                    shutil.rmtree(local_backups, onexc=app_mod.remove_readonly)
            except OSError as exc:
                raise HTTPException(
                    409,
                    "The server folder or local backup folder could not be fully deleted. The "
                    "profile record was kept; inspect both reviewed paths before retrying.",
                ) from exc

        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="profile_remove",
                result="success",
                safe_detail=(
                    f"Permanently removed {profile.name} and its local server files"
                    if payload.delete_files
                    else f"Removed {profile.name} from Blockstead while keeping its files"
                ),
            )
        )
        ctx.cancel_crash_restart(profile.id)
        db.delete(profile)
        try:
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            detail = (
                "The server files were deleted, but Blockstead could not remove the profile "
                "record. Retry Remove from Blockstead without file deletion."
                if payload.delete_files
                else "Blockstead could not remove the profile record; nothing on disk changed."
            )
            raise HTTPException(409, detail) from exc
        ctx.events.publish("profiles_changed", {})
        server_directory = cast(str, removal["server_directory"])
        local_backup_directory = cast(str, removal["local_backup_directory"])
        external_backup_directories = cast(list[str], removal["external_backup_directories"])
        external_note = (
            " Separate backup copies were kept at " + ", ".join(external_backup_directories) + "."
            if external_backup_directories
            else ""
        )
        return {
            "id": profile_id,
            "name": profile.name,
            "files_deleted": payload.delete_files,
            "server_directory": server_directory,
            "local_backup_directory": local_backup_directory,
            "external_backup_directories": external_backup_directories,
            "detail": (
                f"Permanently deleted the server folder at {server_directory}, including its "
                f"world data, and local backups at {local_backup_directory}." + external_note
                if payload.delete_files
                else (
                    f"Removed the profile from Blockstead. The server folder was kept at "
                    f"{server_directory}, and local backup archives were kept at "
                    f"{local_backup_directory}. Their dashboard history was removed, so retained "
                    "archives are not automatically attached if the server is imported again."
                    + external_note
                )
            ),
        }

    @router.post("/api/v1/profiles", status_code=201)
    def create_profile(payload: ProfileCreate, request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        try:
            result = app_mod.scan_server(
                canonical_child(Path(payload.path), ctx.config.server_root),
                ctx.config.server_root,
            )
        except (ValueError, OSError) as exc:
            raise scan_error(exc) from exc
        ctx.refuse_profile_overlap(Path(result.canonical_path), db)
        profile = Profile(
            name=payload.name.strip(),
            server_directory=result.canonical_path,
            distribution=result.distribution,
            minecraft_version=result.minecraft_version,
            loader_version=None,
            is_fixture=result.is_fixture,
        )
        db.add(profile)
        db.flush()
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="profile_import",
                result="success",
                safe_detail=f"Imported {result.distribution} server profile {profile.name}",
            )
        )
        db.commit()
        ctx.events.publish("profiles_changed", {})
        return {"id": profile.id, "name": profile.name, **result.model_dump()}

    @router.post("/api/v1/profiles/{profile_id}/eula")
    def accept_eula(
        profile_id: str, payload: EulaRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        if not payload.accept:
            raise HTTPException(422, "The EULA can only be recorded as explicitly accepted.")
        directory = ctx.profile_directory(profile_id, db)
        eula_path = directory / "eula.txt"
        staging = directory / ".eula.txt.tmp"
        try:
            staging.write_text(
                "# Accepted through the Blockstead dashboard.\n"
                "# By changing this you agree to the Minecraft EULA "
                "(https://aka.ms/MinecraftEULA).\neula=true\n",
                encoding="utf-8",
            )
            staging.replace(eula_path)
        except OSError as exc:
            raise HTTPException(
                409, "Blockstead could not write eula.txt in the profile folder."
            ) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="eula_accept",
                result="success",
                safe_detail=f"Recorded EULA acceptance for profile {profile_id}",
            )
        )
        db.commit()
        return {"profile_id": profile_id, "eula_accepted": True}

    @router.put("/api/v1/profiles/{profile_id}/minecraft-version")
    def set_minecraft_version(
        profile_id: str, payload: MinecraftVersionRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        previous = profile.minecraft_version
        profile.minecraft_version = payload.minecraft_version
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="profile_version",
                result="success",
                safe_detail=(
                    f"Recorded Minecraft version {payload.minecraft_version} "
                    f"(was {previous or 'unknown'})"
                ),
            )
        )
        db.commit()
        ctx.events.publish("profiles_changed", {})
        return {
            "id": profile.id,
            "name": profile.name,
            "distribution": profile.distribution,
            "minecraft_version": profile.minecraft_version,
        }

    def setup_variant_payload(variant: SavedSetupVariant, db: Session) -> dict[str, object]:
        profile = db.get(Profile, variant.profile_id)
        if profile is None:
            return {"id": variant.id, "profile_id": variant.profile_id, "missing": True}
        protection = (
            db.get(BackupRecord, variant.protection_backup_id)
            if variant.protection_backup_id
            else None
        )
        protection_verified = bool(
            protection is not None
            and protection.status == "completed"
            and protection.file_name
            and (
                ctx.config.data_dir / "backups" / protection.profile_id / protection.file_name
            ).is_file()
        )
        return {
            "id": variant.id,
            "profile_id": profile.id,
            "name": profile.name,
            "distribution": profile.distribution,
            "minecraft_version": profile.minecraft_version,
            "loader_version": profile.loader_version,
            "paper_build": profile.paper_build,
            "source_profile_id": variant.source_profile_id,
            "protection_backup_id": variant.protection_backup_id,
            "protection_status": "verified" if protection_verified else "missing",
            "copied_paths": json.loads(variant.copied_paths or "[]"),
            "created_at": variant.created_at.astimezone(UTC).isoformat(),
            "active": ctx.app.state.active_profile_id == profile.id,
        }

    @router.get("/api/v1/saved-setups")
    def list_saved_setups(request: Request, db: Db) -> list[dict[str, object]]:
        require_role(ctx.current(request, db)[0])
        result: list[dict[str, object]] = []
        for setup in db.scalars(select(SavedSetup).order_by(SavedSetup.created_at)).all():
            variants = db.scalars(
                select(SavedSetupVariant)
                .where(SavedSetupVariant.setup_id == setup.id)
                .order_by(SavedSetupVariant.created_at)
            ).all()
            result.append(
                {
                    "id": setup.id,
                    "name": setup.name,
                    "created_at": setup.created_at.astimezone(UTC).isoformat(),
                    "updated_at": setup.updated_at.astimezone(UTC).isoformat(),
                    "variants": [setup_variant_payload(item, db) for item in variants],
                }
            )
        return result

    @router.post("/api/v1/saved-setups", status_code=201)
    def create_saved_setup(
        payload: SavedSetupCreateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, payload.profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        enrolled = db.scalar(
            select(SavedSetupVariant).where(SavedSetupVariant.profile_id == profile.id)
        )
        if enrolled is not None:
            raise HTTPException(409, "That profile already belongs to a saved setup.")
        now = datetime.now(timezone.utc)  # noqa: UP017
        setup = SavedSetup(
            name=payload.name.strip(),
            created_by_admin_id=admin.id,
            created_at=now,
            updated_at=now,
        )
        db.add(setup)
        db.flush()
        variant = SavedSetupVariant(
            setup_id=setup.id,
            profile_id=profile.id,
            copied_paths=json.dumps(["existing profile retained"]),
            created_at=now,
        )
        db.add(variant)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="saved_setup",
                result="success",
                safe_detail=f"Created saved setup {setup.name} around profile {profile.name}",
            )
        )
        db.commit()
        return {
            "id": setup.id,
            "name": setup.name,
            "variants": [setup_variant_payload(variant, db)],
        }

    def saved_variant_review_id(
        setup_id: str, source_review_id: str, name: str, directory_name: str
    ) -> str:
        return hashlib.sha256(
            f"{setup_id}|{source_review_id}|{name.strip()}|{directory_name}".encode()
        ).hexdigest()[:16]

    @router.post("/api/v1/saved-setups/{setup_id}/variants/review")
    async def saved_variant_review(
        setup_id: str,
        payload: SavedSetupVariantReviewRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        setup = db.get(SavedSetup, setup_id)
        source = db.get(Profile, payload.source_profile_id)
        if setup is None or source is None:
            raise HTTPException(404, "That saved setup or source profile was not found.")
        existing = db.scalar(
            select(SavedSetupVariant).where(SavedSetupVariant.profile_id == source.id)
        )
        if existing is not None and existing.setup_id != setup.id:
            raise HTTPException(409, "The source profile belongs to another saved setup.")
        fresh = await build_loader_migration_review(ctx, source, payload.target_distribution, db)
        review_id = saved_variant_review_id(
            setup.id,
            str(fresh["review_id"]),
            payload.name,
            payload.directory_name,
        )
        return {
            "review_id": review_id,
            "setup_id": setup.id,
            "source_profile_id": source.id,
            "name": payload.name.strip(),
            "directory_name": payload.directory_name,
            "target_distribution": payload.target_distribution,
            "loader_version": fresh["loader_version"],
            "world_copy_operations": fresh["world_copy_operations"],
            "world_size_bytes": fresh["world_size_bytes"],
            "disk_free_bytes": fresh["disk_free_bytes"],
            "protection": fresh["protection"],
            "java_ready": fresh["java_ready"],
            "stopped": fresh["stopped"],
            "blockers": fresh["blockers"],
            "modded_world_warning": fresh["modded_world_warning"],
            "ready": bool(fresh["ready"]),
        }

    @router.post("/api/v1/saved-setups/{setup_id}/variants", status_code=201)
    async def create_saved_variant(
        setup_id: str,
        payload: SavedSetupVariantApplyRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        setup = db.get(SavedSetup, setup_id)
        source = db.get(Profile, payload.source_profile_id)
        if setup is None or source is None:
            raise HTTPException(404, "That saved setup or source profile was not found.")
        fresh = await build_loader_migration_review(ctx, source, payload.target_distribution, db)
        expected_review = saved_variant_review_id(
            setup.id,
            str(fresh["review_id"]),
            payload.name,
            payload.directory_name,
        )
        if expected_review != payload.review_id:
            raise HTTPException(409, "This setup changed after its review. Review it again.")
        blockers = cast(list[str], fresh["blockers"])
        if blockers:
            raise HTTPException(409, blockers[0])
        protection = cast(dict[str, object], fresh["protection"])
        if protection.get("backup_id") != payload.backup_id:
            raise HTTPException(409, "Choose the fresh verified backup from this review.")
        if fresh["modded_world_warning"] and not payload.acknowledge_modded_world:
            raise HTTPException(
                422,
                "Acknowledge that the copied world may contain loader-specific content.",
            )
        if payload.loader_version not in {None, fresh["loader_version"]}:
            raise HTTPException(
                409,
                "The recommended loader version changed. Review the setup again.",
            )
        source_directory = ctx.profile_directory(source.id, db)
        reviewed_worlds = cast(list[str], fresh["worlds"])
        roots = tuple(
            root
            for root in migration_world_roots(source_directory, cast(str, fresh["level_name"]))
            if root.name in reviewed_worlds
        )
        if [root.name for root in roots] != reviewed_worlds:
            raise HTTPException(409, "The reviewed world folders changed. Review the setup again.")
        required_java = cast(int | None, fresh["required_java_major"])
        runtime = (
            find_java(required_java, app_mod.discover_java_runtimes())
            if required_java is not None
            else None
        )
        java_executable = (
            runtime.path
            if runtime is not None and payload.target_distribution in {"forge", "quilt", "neoforge"}
            else None
        )
        try:
            provisioned = await app_mod.provision_profile(
                ctx.http_client,
                ctx.config.server_root,
                payload.directory_name,
                payload.target_distribution,
                cast(str, fresh["minecraft_version"]),
                cast(str | None, fresh["loader_version"]),
                java_executable,
            )
            target = Path(provisioned.directory)
            copied = await asyncio.to_thread(
                app_mod.copy_worlds,
                roots,
                target,
                cast(str, fresh["level_name"]),
                source.distribution,
                payload.target_distribution,
                cast(str, fresh["minecraft_version"]),
            )
        except (ProvisionError, OSError, ValueError) as exc:
            target_path = locals().get("target")
            cleanup_detail = "no partial folder was created"
            if isinstance(target_path, Path):
                removed = await app_mod.cleanup_partial_profile_directory(target_path)
                cleanup_detail = (
                    "the incomplete target was removed"
                    if removed
                    else f"the incomplete target remains at {target_path} and must be "
                    "inspected manually"
                )
            raise HTTPException(
                409,
                f"The saved setup could not be created; {cleanup_detail} and the source was "
                "not changed.",
            ) from exc
        profile = Profile(
            name=payload.name.strip(),
            server_directory=str(target),
            distribution=payload.target_distribution,
            minecraft_version=cast(str, fresh["minecraft_version"]),
            loader_version=provisioned.plan.loader_version,
            paper_build=provisioned.plan.paper_build,
            is_fixture=False,
        )
        now = datetime.now(timezone.utc)  # noqa: UP017
        variant = SavedSetupVariant(
            setup_id=setup.id,
            profile_id=profile.id,
            source_profile_id=source.id,
            protection_backup_id=payload.backup_id,
            copied_paths=json.dumps(copied),
            created_at=now,
        )
        try:
            db.add(profile)
            db.flush()
            variant.profile_id = profile.id
            db.add(variant)
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="saved_setup",
                    result="success",
                    safe_detail=(
                        f"Created protected saved setup variant {profile.name}; source retained"
                    ),
                )
            )
            setup.updated_at = now
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            await app_mod.cleanup_partial_profile_directory(target)
            raise HTTPException(
                409,
                "The saved setup could not be registered; the source was not changed.",
            ) from exc
        ctx.events.publish("profiles_changed", {})
        return {
            "id": profile.id,
            "name": profile.name,
            "distribution": profile.distribution,
            "minecraft_version": profile.minecraft_version,
            "loader_version": profile.loader_version,
            "paper_build": profile.paper_build,
            "source_profile_id": source.id,
            "copied_paths": copied,
            "source_unchanged": True,
            "eula_accepted": False,
        }

    async def saved_switch_review(
        setup_id: str,
        target_profile_id: str,
        db: Session,
    ) -> dict[str, object]:
        setup = db.get(SavedSetup, setup_id)
        target = db.get(Profile, target_profile_id)
        membership = db.scalar(
            select(SavedSetupVariant).where(
                SavedSetupVariant.setup_id == setup_id,
                SavedSetupVariant.profile_id == target_profile_id,
            )
        )
        if setup is None or target is None or membership is None:
            raise HTTPException(404, "That saved setup variant was not found.")
        current_id = (
            ctx.app.state.active_profile_id
            if ctx.manager.snapshot()["state"] in {"RUNNING", "STARTING", "DEGRADED"}
            else None
        )
        if current_id == target.id:
            raise HTTPException(409, "That saved setup is already running.")
        current_profile = db.get(Profile, current_id) if current_id else None
        current_backup: BackupRecord | None = None
        current_backup_verified = False
        blockers: list[str] = []
        if current_profile is not None:
            current_backup = db.scalar(
                select(BackupRecord)
                .where(
                    BackupRecord.profile_id == current_profile.id,
                    BackupRecord.status == "completed",
                )
                .order_by(BackupRecord.created_at.desc())
                .limit(1)
            )
            if (
                current_backup is None
                or not current_backup.file_name
                or not current_backup.manifest_name
            ):
                blockers.append("Create a verified backup of the running profile before switching.")
            else:
                try:
                    app_mod.verify_backup_archive(
                        ctx.config.data_dir,
                        current_profile.id,
                        current_backup.file_name,
                        current_backup.manifest_name,
                        current_backup.sha256,
                    )
                    current_backup_verified = True
                except RestoreError:
                    blockers.append(
                        "The latest backup of the running profile could not be verified."
                    )
        eula_ready = False
        java_ready = False
        try:
            target_directory = ctx.profile_directory(target.id, db)
            eula_ready = target.is_fixture or ctx.eula_accepted(target_directory)
            required_java = app_mod.required_java_major(target.minecraft_version)
            java_ready = target.is_fixture or (
                find_java(required_java, app_mod.discover_java_runtimes()) is not None
            )
            ctx.launch_spec(target, "normal")
        except HTTPException as exc:
            blockers.append(str(exc.detail))
            target_directory = Path(target.server_directory).resolve(strict=False)
        target_port = read_properties(target_directory).get("server-port", "25565")
        review_id = hashlib.sha256(
            (
                f"{setup.id}|{target.id}|{current_id or ''}|"
                f"{current_backup.id if current_backup else ''}|{target_port}"
            ).encode()
        ).hexdigest()[:16]
        return {
            "review_id": review_id,
            "setup_id": setup.id,
            "target_profile_id": target.id,
            "target_name": target.name,
            "target_distribution": target.distribution,
            "target_port": target_port,
            "current_profile_id": current_id,
            "current_profile_name": current_profile.name if current_profile else None,
            "current_backup_id": current_backup.id if current_backup else None,
            "current_backup_verified": current_backup_verified,
            "downtime_expected": current_id is not None,
            "eula_ready": eula_ready,
            "java_ready": java_ready,
            "launch_ready": not blockers,
            "blockers": blockers,
            "ready": not blockers,
        }

    @router.post("/api/v1/saved-setups/{setup_id}/switch/review")
    async def saved_switch_review_route(
        setup_id: str,
        payload: SavedSetupSwitchReviewRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        return await saved_switch_review(setup_id, payload.target_profile_id, db)

    @router.post("/api/v1/saved-setups/{setup_id}/switch")
    async def saved_switch(
        setup_id: str,
        payload: SavedSetupSwitchRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        fresh = await saved_switch_review(setup_id, payload.target_profile_id, db)
        if fresh["review_id"] != payload.review_id:
            raise HTTPException(409, "This saved setup changed after its review. Review it again.")
        blockers = cast(list[str], fresh["blockers"])
        if blockers:
            raise HTTPException(409, blockers[0])
        if fresh["current_backup_id"] != payload.backup_id:
            raise HTTPException(409, "Choose the verified backup named by this review.")
        target = db.get(Profile, payload.target_profile_id)
        if target is None:
            raise HTTPException(404, "That saved setup variant was not found.")
        async with ctx.update_lock:
            if ctx.manager.snapshot()["state"] in {"RUNNING", "STARTING", "DEGRADED"}:
                if not await ctx.manager.stop(GRACEFUL_STOP_TIMEOUT):
                    raise HTTPException(
                        409,
                        "The current server did not stop before the timeout; "
                        "the target was not started.",
                    )
                ctx.app.state.active_profile_id = None
            try:
                ctx.cancel_crash_restart(target.id)
                await ctx.start_profile(target, "normal")
            except (InvalidTransition, HTTPException) as exc:
                db.add(
                    AuditEvent(
                        admin_id=admin.id,
                        profile_id=target.id,
                        category="saved_setup",
                        result="failed",
                        safe_detail=(
                            f"Saved setup activation failed for {target.name}; "
                            "both profiles remain stopped"
                        ),
                    )
                )
                db.commit()
                reason = (
                    str(exc.detail)
                    if isinstance(exc, HTTPException)
                    else "The target process could not be started."
                )
                raise HTTPException(
                    409,
                    "Saved setup activation failed; both profiles remain stopped. "
                    "Recovery: review target readiness and start either profile from "
                    f"its workspace. {reason}",
                ) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=target.id,
                category="saved_setup",
                result="success",
                safe_detail=f"Activated saved setup variant {target.name}",
            )
        )
        db.commit()
        return {
            **ctx.manager.snapshot(),
            "profile_id": target.id,
            "detail": f"Started {target.name}.",
        }

    def runtime_payload(profile: Profile, db: Session) -> dict[str, object]:
        required_java = app_mod.required_java_major(profile.minecraft_version)
        runtimes = app_mod.discover_java_runtimes()
        auto_runtime = find_java(required_java, runtimes)
        total_ram_mb = max(512, int(psutil.virtual_memory().total // (1024 * 1024)))
        safe_max_memory_mb = max(512, min(total_ram_mb - 1024, int(total_ram_mb * 0.85)))
        pending_restart, pending_detail = ctx.pending_restart_for(profile, db)
        return {
            "profile_id": profile.id,
            "jvm_min_memory_mb": profile.jvm_min_memory_mb,
            "jvm_max_memory_mb": profile.jvm_max_memory_mb,
            "jvm_gc_preset": profile.jvm_gc_preset,
            "java_executable": profile.java_executable,
            "auto_restart_on_crash": profile.auto_restart_on_crash,
            "auto_restart_max_retries": profile.auto_restart_max_retries,
            "required_java_major": required_java,
            "recommended_java_executable": auto_runtime.path if auto_runtime else None,
            "available_java_runtimes": [
                {"path": rt.path, "version": rt.version, "major": rt.major}
                for rt in runtimes
            ],
            "host_total_memory_mb": total_ram_mb,
            "safe_max_memory_mb": safe_max_memory_mb,
            "restart_required": pending_restart,
            "restart_detail": pending_detail,
        }

    @router.get("/api/v1/profiles/{profile_id}/runtime")
    def get_profile_runtime(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        return runtime_payload(profile, db)

    @router.put("/api/v1/profiles/{profile_id}/runtime")
    def update_profile_runtime(
        profile_id: str, payload: RuntimeSettingsRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        if (
            payload.jvm_min_memory_mb is not None
            and payload.jvm_max_memory_mb is not None
            and payload.jvm_min_memory_mb > payload.jvm_max_memory_mb
        ):
            raise HTTPException(409, "Minimum heap memory cannot exceed maximum heap memory.")
        total_ram_mb = max(512, int(psutil.virtual_memory().total // (1024 * 1024)))
        safe_max_mb = max(512, min(total_ram_mb - 1024, int(total_ram_mb * 0.85)))
        for requested in (payload.jvm_min_memory_mb, payload.jvm_max_memory_mb):
            if requested is not None and requested > safe_max_mb:
                raise HTTPException(
                    409,
                    f"Requested heap memory ({requested} MB) exceeds the safe host limit "
                    f"({safe_max_mb} MB on this host with {total_ram_mb} MB RAM).",
                )
        if payload.java_executable is not None:
            runtimes = app_mod.discover_java_runtimes()
            matched = next(
                (rt for rt in runtimes if rt.path == payload.java_executable),
                None,
            )
            if matched is None:
                raise HTTPException(
                    409,
                    "Choose a Java runtime detected by Blockstead on this host.",
                )
            required_java = app_mod.required_java_major(profile.minecraft_version)
            if required_java is not None and matched.major < required_java:
                raise HTTPException(
                    409,
                    f"Minecraft {profile.minecraft_version or 'this version'} requires Java "
                    f"{required_java} or newer (selected Java {matched.major}).",
                )
        profile.jvm_min_memory_mb = payload.jvm_min_memory_mb
        profile.jvm_max_memory_mb = payload.jvm_max_memory_mb
        profile.jvm_gc_preset = payload.jvm_gc_preset
        profile.java_executable = payload.java_executable
        profile.auto_restart_on_crash = payload.auto_restart_on_crash
        profile.auto_restart_max_retries = payload.auto_restart_max_retries
        ctx.cancel_crash_restart(profile.id)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="runtime_settings",
                result="success",
                safe_detail=f"Updated runtime settings for {profile.name}",
            )
        )
        db.commit()
        ctx.events.publish("profiles_changed", {"profile_id": profile.id})
        return runtime_payload(profile, db)

    return router
