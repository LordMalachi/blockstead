"""Provisioning, loader migration, server upgrades, and maintenance preflight routes."""

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, cast

import psutil
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import app as app_mod
from ..app_context import AppContext
from ..backups import RestoreError
from ..distributions import DISTRIBUTIONS, LaunchPlanError, launch_arguments
from ..extensions import read_extensions
from ..java_runtime import find_java
from ..loader_migration import (
    MigrationApplyRequest,
    MigrationReviewRequest,
    classify_extensions,
    discover_world_roots,
    review_fingerprint,
    safe_level_name,
    world_copy_operations,
)
from ..loader_migration import world_roots as migration_world_roots
from ..maintenance import (
    BACKUP_OVERHEAD_BYTES,
    FRESH_PROTECTION_HOURS,
    BackupPoint,
    MaintenanceContext,
    MaintenancePlan,
    MaintenanceRequest,
    MaintenanceScheduleRequest,
)
from ..maintenance import assess as assess_maintenance
from ..maintenance import audit_detail as maintenance_audit_detail
from ..maintenance import catalog as maintenance_catalog
from ..models import AuditEvent, AutomationEvent, BackupRecord, Profile, Schedule
from ..overview import minecraft_status_probe, read_properties, strict_world_size
from ..paper_builds import PaperBuildError, match_paper_build
from ..provisioning import ProvisionError
from ..scheduler import next_executions
from ..schemas import ProvisionRequest, ServerUpgradeRequest
from ..security import require_role
from ..server_upgrades import UpgradeCandidate, UpgradeContext, UpgradeReview
from ..server_upgrades import review as review_upgrades
from ..upgrade_ops import (
    UpgradeOperationError,
    active_launch_file,
    create_upgrade_staging,
    list_available_launch_recoveries,
    promote_launch_upgrade,
    restore_newer_launch_after_failed_recovery,
    rollback_launch_upgrade,
)
from ..validation import (
    FieldError,
    FieldValidationError,
    ReasonCode,
    suggest_available_directory_name,
)
from ..world_care import tree_size


async def build_loader_migration_review(
    ctx: AppContext, profile: Profile, target_distribution: str, db: Session
) -> dict[str, object]:
    source = ctx.profile_directory(profile.id, db)
    ctx.refresh_profile_facts([profile], db)
    if profile.distribution not in DISTRIBUTIONS or profile.distribution == "unknown":
        raise HTTPException(409, "Blockstead does not recognize this server's current loader.")
    if not profile.minecraft_version:
        raise HTTPException(
            409, "Blockstead could not determine this server's Minecraft version."
        )
    try:
        provision_plan = await app_mod.resolve_plan(
            ctx.http_client, target_distribution, profile.minecraft_version, None
        )
    except ProvisionError as exc:
        raise HTTPException(400, str(exc)) from exc

    properties = read_properties(source)
    level_name, roots = discover_world_roots(
        source, safe_level_name(properties.get("level-name"))
    )
    view = read_extensions(source, profile.distribution)
    extensions = classify_extensions(view.entries, profile.distribution, target_distribution)
    required_java = app_mod.required_java_major(profile.minecraft_version)
    runtime = (
        find_java(required_java, app_mod.discover_java_runtimes())
        if required_java is not None
        else None
    )

    newest_backup = db.scalar(
        select(BackupRecord)
        .where(
            BackupRecord.profile_id == profile.id,
            BackupRecord.status == "completed",
        )
        .order_by(BackupRecord.created_at.desc())
        .limit(1)
    )
    backup_id: str | None = None
    backup_detail = "Create a verified backup before migrating this world."
    backup_age_hours: float | None = None
    backup_verified = False
    if newest_backup is not None and newest_backup.file_name and newest_backup.manifest_name:
        try:
            await asyncio.to_thread(
                app_mod.verify_backup_archive,
                ctx.config.data_dir,
                profile.id,
                newest_backup.file_name,
                newest_backup.manifest_name,
                newest_backup.sha256,
            )
            created = newest_backup.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)  # noqa: UP017
            backup_age_hours = max(
                0.0,
                (datetime.now(timezone.utc) - created).total_seconds() / 3600,  # noqa: UP017
            )
            backup_verified = backup_age_hours <= FRESH_PROTECTION_HOURS
            backup_id = newest_backup.id
            backup_detail = (
                f"Verified backup {newest_backup.id} is {backup_age_hours:.1f} hours old."
                if backup_verified
                else "The newest verified backup is older than 24 hours."
            )
        except RestoreError as exc:
            backup_detail = str(exc)

    if backup_verified and newest_backup is not None:
        try:
            protected_paths = set(json.loads(newest_backup.included_paths or "[]"))
        except (TypeError, json.JSONDecodeError):
            protected_paths = set()
        missing_paths = [root.name for root in roots if root.name not in protected_paths]
        if missing_paths:
            backup_verified = False
            backup_detail = (
                "The newest verified backup does not contain the reviewed world folder"
                f"{'s' if len(missing_paths) != 1 else ''}: {', '.join(missing_paths)}."
            )

    measured_roots = [tree_size(root.source) for root in roots]
    measured_world = (
        sum(size for size in measured_roots if size is not None)
        if roots and all(size is not None for size in measured_roots)
        else None
    )
    disk_free = int(psutil.disk_usage(str(ctx.config.server_root)).free)
    required_space = (
        measured_world + BACKUP_OVERHEAD_BYTES if measured_world is not None else None
    )
    stopped = ctx.manager.state.value in {"STOPPED", "CRASHED"}
    blockers: list[str] = []
    if not stopped:
        blockers.append("Stop the active Minecraft server before creating a modded copy.")
    if not roots:
        blockers.append(
            "Blockstead could not identify one unambiguous generated world to copy."
        )
    if not backup_verified:
        blockers.append("Create a fresh verified backup before migrating.")
    if required_java is not None and runtime is None:
        blockers.append(
            f"Install Java {required_java} before creating this {target_distribution} server."
        )
    if required_space is None:
        blockers.append("Blockstead could not measure the world safely.")
    elif disk_free < required_space:
        blockers.append("The server disk does not have enough free space for a safe copy.")

    review_id = review_fingerprint(
        profile_id=profile.id,
        source_distribution=profile.distribution,
        minecraft_version=profile.minecraft_version,
        target_distribution=target_distribution,
        loader_version=provision_plan.loader_version,
        level_name=level_name,
        roots=roots,
        entries=view.entries,
        backup_id=backup_id,
    )
    operations = world_copy_operations(
        roots,
        level_name,
        profile.distribution,
        target_distribution,
        profile.minecraft_version,
    )
    return {
        "review_id": review_id,
        "profile_id": profile.id,
        "source_distribution": profile.distribution,
        "target_distribution": target_distribution,
        "minecraft_version": profile.minecraft_version,
        "loader_version": provision_plan.loader_version,
        "level_name": level_name,
        "worlds": [root.name for root in roots],
        "source_directory": str(source),
        "destination_root": str(ctx.config.server_root.resolve()),
        "world_copy_operations": [operation.__dict__ for operation in operations],
        "world_size_bytes": measured_world,
        "disk_free_bytes": disk_free,
        "required_java_major": required_java,
        "java_ready": required_java is None or runtime is not None,
        "stopped": stopped,
        "protection": {
            "verified": backup_verified,
            "backup_id": backup_id,
            "age_hours": backup_age_hours,
            "detail": backup_detail,
        },
        "extensions": [entry.model_dump() for entry in extensions],
        "modded_world_warning": bool(view.entries) or profile.distribution != "vanilla",
        "blockers": blockers,
        "ready": not blockers,
    }


async def upgrade_review_for(ctx: AppContext, profile: Profile, db: Session) -> UpgradeReview:
    """Read the published release list for one profile's distribution."""

    published: tuple[str, ...] | None = None
    problem: str | None = None
    if not profile.is_fixture:
        try:
            published = tuple(await app_mod.list_versions(ctx.http_client, profile.distribution))
        except ProvisionError as exc:
            problem = str(exc)
    paper_builds = None
    current_paper_build: int | None = None
    current_paper_channel: str | None = None
    paper_build_detail = ""
    paper_current_sha256: str | None = None
    fabric_stable_loaders: tuple[str, ...] | None = None
    fabric_loader_detail = ""
    current_loader_version = (
        profile.loader_version if profile.distribution == "fabric" else None
    )
    if not profile.is_fixture and profile.distribution == "paper":
        if profile.minecraft_version is None:
            paper_build_detail = (
                "This Paper profile has no recorded Minecraft version, so Blockstead "
                "cannot identify its active build."
            )
        else:
            try:
                paper_builds = await app_mod.list_paper_builds(
                    ctx.http_client, profile.minecraft_version
                )
            except PaperBuildError as exc:
                paper_build_detail = str(exc)
            try:
                directory = ctx.profile_directory(profile.id, db)
                active = active_launch_file("paper", directory)
                paper_current_sha256 = await asyncio.to_thread(app_mod._file_sha256, active)
                if paper_builds is not None:
                    matched = await asyncio.to_thread(match_paper_build, active, paper_builds)
                    if matched is not None:
                        current_paper_build = matched.id
                        current_paper_channel = matched.channel
                        paper_build_detail = (
                            f"The active jar matches Paper build {matched.id} "
                            f"({matched.channel}) by its published SHA-256."
                        )
                    else:
                        paper_build_detail = (
                            paper_build_detail
                            or "The active Paper jar did not match a build in the "
                            "official catalog by SHA-256."
                        )
                    if profile.paper_build != current_paper_build:
                        profile.paper_build = current_paper_build
                        db.commit()
            except (HTTPException, OSError, UpgradeOperationError) as exc:
                paper_build_detail = paper_build_detail or str(exc)
    if not profile.is_fixture and profile.distribution == "fabric":
        if profile.minecraft_version is None:
            fabric_loader_detail = (
                "This Fabric profile has no recorded Minecraft version, so Blockstead "
                "cannot read its stable loader catalog."
            )
        else:
            try:
                fabric_stable_loaders = await app_mod.list_fabric_stable_loaders(
                    ctx.http_client, profile.minecraft_version
                )
            except ProvisionError as exc:
                fabric_loader_detail = str(exc)
    java_majors = frozenset(
        runtime.major
        for runtime in ([] if profile.is_fixture else app_mod.discover_java_runtimes())
    )
    return review_upgrades(
        UpgradeContext(
            distribution=profile.distribution,
            current_version=profile.minecraft_version,
            is_fixture=profile.is_fixture,
            published=published,
            source_problem=problem,
            java_majors=java_majors,
            paper_builds=paper_builds,
            current_paper_build=current_paper_build,
            current_paper_channel=current_paper_channel,
            paper_build_detail=paper_build_detail,
            paper_current_sha256=paper_current_sha256,
            current_loader_version=current_loader_version,
            fabric_stable_loaders=fabric_stable_loaders,
            fabric_loader_detail=fabric_loader_detail,
        )
    )


def selected_upgrade_candidate(
    review: UpgradeReview,
    requested_version: str | None,
    requested_paper_build: int | None = None,
    requested_loader_version: str | None = None,
) -> UpgradeCandidate | None:
    if requested_paper_build is not None and review.distribution != "paper":
        raise HTTPException(
            422,
            "paper_build can only be used for a Paper server upgrade.",
        )
    if requested_loader_version is not None and review.distribution != "fabric":
        raise HTTPException(
            422,
            "loader_version can only be used for a Fabric server upgrade.",
        )
    if (
        requested_version is None
        and requested_paper_build is None
        and requested_loader_version is None
    ):
        return review.candidates[0] if review.candidates else None
    if review.source != "available":
        raise HTTPException(
            409,
            f"Blockstead could not verify Minecraft {requested_version} because the "
            f"{review.distribution_label} release source is {review.source}: "
            f"{review.source_detail}",
        )
    candidate = next(
        (
            item
            for item in review.candidates
            if (requested_version is None or item.minecraft_version == requested_version)
            and (
                requested_paper_build is None
                or item.paper_build == requested_paper_build
                or (
                    item.paper_build is None
                    and requested_version is not None
                    and requested_version != review.current_version
                )
            )
            and (
                requested_loader_version is None
                or item.loader_version == requested_loader_version
                or (
                    item.loader_version is None
                    and requested_version is not None
                    and requested_version != review.current_version
                )
            )
        ),
        None,
    )
    if candidate is None:
        target = (
            f"Minecraft {requested_version}"
            if requested_version is not None
            else (
                "the requested Fabric loader"
                if requested_loader_version is not None
                else "the requested Paper build"
            )
        )
        raise HTTPException(
            409,
            f"{target} is not a currently published newer "
            f"{review.distribution_label} upgrade target for this server."
            + (
                f" Paper build {requested_paper_build} is not a published stable "
                "build for that target."
                if requested_paper_build is not None
                else ""
            )
            + (
                f" Fabric loader {requested_loader_version} is not a published "
                "stable loader for that target."
                if requested_loader_version is not None
                else ""
            ),
        )
    return candidate


async def build_maintenance_plan(
    ctx: AppContext, profile: Profile, payload: MaintenanceRequest, db: Session
) -> MaintenancePlan:
    """Gather current evidence and review one change against it."""

    if payload.paper_build is not None and profile.distribution != "paper":
        raise HTTPException(
            422,
            "paper_build can only be used for a Paper server upgrade.",
        )
    if payload.loader_version is not None and profile.distribution != "fabric":
        raise HTTPException(
            422,
            "loader_version can only be used for a Fabric server upgrade.",
        )

    profile_id = profile.id
    directory = ctx.profile_directory(profile_id, db)
    properties = read_properties(directory)

    active = ctx.app.state.active_profile_id == profile.id
    snapshot = ctx.manager.snapshot()
    raw_state = str(snapshot["state"])
    if raw_state.startswith("ProcessState."):
        raw_state = raw_state.removeprefix("ProcessState.")
    state = raw_state if active else "STOPPED"
    occupant: str | None = None
    if not active and raw_state in {"STARTING", "RUNNING", "STOPPING", "DEGRADED"}:
        holder_id = snapshot["profile_id"]
        holder = db.get(Profile, str(holder_id)) if holder_id else None
        occupant = holder.name if holder else "Another server"

    status_probe = (
        await minecraft_status_probe(properties)
        if active and state in {"RUNNING", "DEGRADED"}
        else None
    )
    if status_probe is not None:
        ctx.remember_status_probe(profile.id, cast(dict[str, object], status_probe))
    status = status_probe["status"] if status_probe is not None else None
    configured_max = 20
    try:
        possible_max = int(properties.get("max-players", "20"))
        if 1 <= possible_max <= 1000:
            configured_max = possible_max
    except ValueError:
        pass
    online: int | None = None
    if status is not None:
        reported = status.get("online")
        if isinstance(reported, int):
            online = reported

    newest_backup = db.scalar(
        select(BackupRecord)
        .where(BackupRecord.profile_id == profile.id, BackupRecord.status == "completed")
        .order_by(BackupRecord.created_at.desc())
        .limit(1)
    )
    backup: BackupPoint | None = None
    if newest_backup is not None:
        backup_at = newest_backup.created_at
        if backup_at.tzinfo is None:
            backup_at = backup_at.replace(tzinfo=timezone.utc)  # noqa: UP017
        if newest_backup.file_name and newest_backup.manifest_name:
            backup = await asyncio.to_thread(
                ctx.verify_protection_point,
                profile.id,
                newest_backup.id,
                backup_at,
                newest_backup.file_name,
                newest_backup.manifest_name,
                newest_backup.sha256,
                newest_backup.size_bytes,
            )
        else:
            backup = BackupPoint(
                id=newest_backup.id,
                created_at=backup_at,
                verified=False,
                problem="This backup has no stored manifest, so it cannot be verified.",
                size_bytes=newest_backup.size_bytes,
            )
    disk = psutil.disk_usage(str(ctx.config.data_dir))

    extensions_view = read_extensions(directory, profile.distribution)
    signature = tuple(
        sorted(
            f"{entry.file_name}@{entry.version or 'unknown'}"
            for entry in extensions_view.entries
        )
    )
    warnings = tuple(warning.message for warning in extensions_view.warnings)

    required = (
        None if profile.is_fixture else app_mod.required_java_major(profile.minecraft_version)
    )
    compatible_java: bool | None = None
    launch_problem: str | None = None
    if not profile.is_fixture:
        runtimes = app_mod.discover_java_runtimes()
        compatible_java = find_java(required, runtimes) is not None if required else None
        if profile.distribution == "unknown":
            launch_problem = "Blockstead did not recognize this server folder's distribution."
        else:
            try:
                launch_arguments(profile.distribution, directory)
            except LaunchPlanError as exc:
                launch_problem = str(exc)

    schedule = db.scalar(select(Schedule).where(Schedule.profile_id == profile.id))
    pending_events = db.scalars(
        select(AutomationEvent).where(
            AutomationEvent.profile_id == profile.id,
            AutomationEvent.completed_at.is_(None),
        )
    ).all()
    now_local = datetime.now().astimezone()
    upcoming = next_executions(schedule, pending_events, now_local, limit=1)
    next_label: str | None = None
    next_at: datetime | None = None
    if upcoming:
        next_label = str(upcoming[0]["label"])
        try:
            next_at = datetime.fromisoformat(str(upcoming[0]["at"]))
        except ValueError:
            next_at = None

    restart_pending, restart_detail = ctx.pending_restart_for(profile, db)
    info = DISTRIBUTIONS.get(profile.distribution, DISTRIBUTIONS["unknown"])
    upgrade = (
        await upgrade_review_for(ctx, profile, db)
        if payload.change_id == "server_upgrade"
        else None
    )
    selected = (
        selected_upgrade_candidate(
            upgrade,
            payload.minecraft_version,
            payload.paper_build,
            payload.loader_version,
        )
        if upgrade is not None
        else None
    )
    if payload.change_id == "server_upgrade" and selected is not None:
        required = selected.required_java_major
        compatible_java = selected.java_available
    upgrade_source_available = upgrade is not None and upgrade.source == "available"
    upgrade_source_detail = upgrade.source_detail if upgrade else ""
    upgrade_up_to_date = upgrade.up_to_date if upgrade else None
    upgrade_target = selected.minecraft_version if selected else None
    upgrade_installable = bool(selected and selected.installable)
    upgrade_distribution_supported = bool(upgrade and upgrade.installable_here)
    upgrade_detail = (
        selected.detail
        if selected
        else (
            upgrade.paper_build_detail
            if upgrade is not None
            and profile.distribution == "paper"
            and upgrade.up_to_date is None
            else (
                upgrade.loader_version_detail
                if upgrade is not None
                and profile.distribution == "fabric"
                and upgrade.up_to_date is None
                else (upgrade.install_detail if upgrade else "")
            )
        )
    )
    upgrade_paper_build: int | None = None
    upgrade_paper_sha256: str | None = None
    upgrade_current_paper_sha256: str | None = None
    upgrade_loader_version: str | None = None
    upgrade_loader_artifact: str | None = None
    upgrade_current_loader_sha256: str | None = None
    upgrade_current_loader_version: str | None = (
        profile.loader_version if profile.distribution == "fabric" else None
    )
    if upgrade is not None and profile.distribution == "paper":
        try:
            active_paper = active_launch_file("paper", directory)
            upgrade_current_paper_sha256 = await asyncio.to_thread(
                app_mod._file_sha256, active_paper
            )
        except (OSError, UpgradeOperationError):
            pass
    if upgrade is not None and profile.distribution == "fabric":
        try:
            active_fabric = active_launch_file("fabric", directory)
            upgrade_current_loader_sha256 = await asyncio.to_thread(
                app_mod._file_sha256, active_fabric
            )
        except (OSError, UpgradeOperationError):
            pass
    if selected is not None and selected.installable and profile.distribution == "paper":
        if upgrade_current_paper_sha256 is None:
            upgrade_installable = False
            upgrade_detail = (
                "Blockstead could not read the active Paper jar, so it cannot "
                "safely verify the file this upgrade would replace."
            )
        else:
            requested_paper_build = (
                payload.paper_build
                if payload.paper_build is not None
                else selected.paper_build
            )
            try:
                paper_plan = await app_mod.resolve_plan(
                    ctx.http_client,
                    "paper",
                    selected.minecraft_version,
                    paper_build=requested_paper_build,
                )
                if (
                    paper_plan.distribution != "paper"
                    or paper_plan.minecraft_version != selected.minecraft_version
                    or paper_plan.paper_build is None
                    or (
                        requested_paper_build is not None
                        and paper_plan.paper_build != requested_paper_build
                    )
                    or paper_plan.checksum_algorithm != "sha256"
                    or not paper_plan.checksum
                ):
                    raise ProvisionError(
                        "Paper's resolver did not return the reviewed stable build and "
                        "its required SHA-256 digest."
                    )
            except (ProvisionError, TypeError) as exc:
                upgrade_installable = False
                upgrade_detail = f"Paper build metadata could not be pinned safely: {exc}"
            else:
                upgrade_paper_build = paper_plan.paper_build
                upgrade_paper_sha256 = paper_plan.checksum.lower()
                upgrade_detail = (
                    f"{selected.detail} Pinned stable Paper build "
                    f"{upgrade_paper_build} with SHA-256 {upgrade_paper_sha256}."
                )
    if selected is not None and selected.installable and profile.distribution == "fabric":
        if upgrade_current_loader_sha256 is None:
            upgrade_installable = False
            upgrade_detail = (
                "Blockstead could not read the active Fabric launcher, so it cannot "
                "pin a safe stale-plan check."
            )
        else:
            try:
                requested_loader = payload.loader_version or selected.loader_version
                fabric_plan = await app_mod.resolve_plan(
                    ctx.http_client,
                    "fabric",
                    selected.minecraft_version,
                    loader_version=requested_loader,
                )
                if (
                    fabric_plan.distribution != "fabric"
                    or fabric_plan.minecraft_version != selected.minecraft_version
                    or not fabric_plan.loader_version
                    or (
                        selected.loader_version is not None
                        and fabric_plan.loader_version != selected.loader_version
                    )
                    or (
                        requested_loader is not None
                        and fabric_plan.loader_version != requested_loader
                    )
                    or not fabric_plan.url
                    or not fabric_plan.file_name
                ):
                    raise ProvisionError(
                        "Fabric's resolver did not return the reviewed stable loader "
                        "and launcher artifact."
                    )
            except (ProvisionError, TypeError) as exc:
                upgrade_installable = False
                upgrade_detail = f"Fabric loader metadata could not be pinned safely: {exc}"
            else:
                upgrade_loader_version = fabric_plan.loader_version
                upgrade_loader_artifact = f"{fabric_plan.url}\x1f{fabric_plan.file_name}"
                upgrade_detail = (
                    f"{selected.detail} Pinned stable Fabric loader "
                    f"{upgrade_loader_version}; the launcher artifact is checked "
                    "again before promotion."
                )
    return assess_maintenance(
        MaintenanceContext(
            profile_id=profile.id,
            profile_name=profile.name,
            distribution=profile.distribution,
            distribution_label=info.label,
            minecraft_version=profile.minecraft_version,
            is_fixture=profile.is_fixture,
            state=state,
            selected_server_active=active,
            state_reason=str(snapshot["reason"]) if active else "This server is stopped.",
            online_players=online,
            max_players=configured_max,
            last_backup=backup,
            disk_free_bytes=int(disk.free),
            disk_total_bytes=int(disk.total),
            world_size_bytes=strict_world_size(directory, properties),
            extension_signature=signature,
            extension_warnings=warnings,
            required_java_major=required,
            compatible_java_found=compatible_java,
            launch_problem=launch_problem,
            pending_restart=restart_pending,
            pending_restart_detail=restart_detail,
            next_operation_label=next_label,
            next_operation_at=next_at,
            occupied_by=occupant,
            now=now_local,
            upgrade_source_available=upgrade_source_available,
            upgrade_source_detail=upgrade_source_detail,
            upgrade_up_to_date=upgrade_up_to_date,
            upgrade_target=upgrade_target,
            upgrade_paper_build=upgrade_paper_build,
            upgrade_paper_sha256=upgrade_paper_sha256,
            upgrade_loader_version=upgrade_loader_version,
            upgrade_current_paper_build=(upgrade.current_paper_build if upgrade else None),
            upgrade_current_paper_sha256=upgrade_current_paper_sha256,
            upgrade_current_loader_sha256=upgrade_current_loader_sha256,
            upgrade_current_loader_version=upgrade_current_loader_version,
            upgrade_loader_artifact=upgrade_loader_artifact,
            upgrade_installable=upgrade_installable,
            upgrade_distribution_supported=upgrade_distribution_supported,
            upgrade_detail=upgrade_detail,
        ),
        payload,
    )


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/provision/versions/{distribution}")
    async def provision_versions(distribution: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        try:
            versions = await app_mod.list_versions(ctx.http_client, distribution)
        except ProvisionError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"distribution": distribution, "versions": versions}

    @router.post("/api/v1/provision", status_code=201)
    async def provision(payload: ProvisionRequest, request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        java_executable: str | None = None
        if payload.distribution in {"forge", "quilt", "neoforge"}:
            runtime = find_java(
                app_mod.required_java_major(payload.minecraft_version),
                app_mod.discover_java_runtimes(),
            )
            if runtime is None:
                raise HTTPException(
                    409,
                    "That loader uses an official Java installer, but no compatible Java "
                    "runtime was found on this computer.",
                )
            java_executable = runtime.path
        try:
            result = await app_mod.provision_profile(
                ctx.http_client,
                ctx.config.server_root,
                payload.directory_name,
                payload.distribution,
                payload.minecraft_version,
                payload.loader_version,
                java_executable,
            )
        except ProvisionError as exc:
            if "already exists" in str(exc):
                suggestion = suggest_available_directory_name(
                    payload.directory_name,
                    lambda candidate: (ctx.config.server_root / candidate).exists(),
                )
                raise FieldValidationError(
                    409,
                    str(exc),
                    fields=[
                        FieldError(
                            field="directory_name",
                            reason=ReasonCode.ALREADY_EXISTS,
                            message="That server folder name is already taken.",
                            rule=None,
                            suggestion=suggestion,
                        )
                    ],
                ) from exc
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "The new server folder could not be created.") from exc
        profile = Profile(
            name=payload.name.strip(),
            server_directory=result.directory,
            distribution=payload.distribution,
            minecraft_version=payload.minecraft_version,
            loader_version=result.plan.loader_version,
            paper_build=result.plan.paper_build,
            is_fixture=False,
        )
        db.add(profile)
        db.flush()
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="profile_provision",
                result="success",
                safe_detail=(
                    f"Downloaded {payload.distribution} {payload.minecraft_version} "
                    f"(sha256 {result.sha256})"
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
            "loader_version": profile.loader_version,
            "paper_build": profile.paper_build,
            "directory": result.directory,
            "sha256": result.sha256,
            "notes": result.plan.notes,
            "eula_accepted": False,
        }

    @router.post("/api/v1/profiles/{profile_id}/loader-migration/review")
    async def loader_migration_review(
        profile_id: str,
        payload: MigrationReviewRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        return await build_loader_migration_review(ctx, profile, payload.target_distribution, db)

    @router.post("/api/v1/profiles/{profile_id}/loader-migration/apply", status_code=201)
    async def loader_migration_apply(
        profile_id: str,
        payload: MigrationApplyRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        fresh = await build_loader_migration_review(ctx, profile, payload.target_distribution, db)
        if fresh["review_id"] != payload.review_id:
            raise HTTPException(
                409, "This server changed after the migration review. Review it again."
            )
        blockers = cast(list[str], fresh["blockers"])
        if blockers:
            raise HTTPException(409, blockers[0])
        protection = cast(dict[str, object], fresh["protection"])
        if protection.get("backup_id") != payload.backup_id:
            raise HTTPException(409, "Choose the fresh verified backup from this review.")
        if fresh["modded_world_warning"] and not payload.acknowledge_modded_world:
            raise HTTPException(
                422,
                "Acknowledge that unavailable source mods may leave custom world content "
                "unreadable in the new loader.",
            )
        if payload.loader_version != fresh["loader_version"]:
            raise HTTPException(
                409, "The recommended loader version changed. Review the migration again."
            )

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
        source = ctx.profile_directory(profile.id, db)
        reviewed_worlds = cast(list[str], fresh["worlds"])
        roots = tuple(
            root
            for root in migration_world_roots(source, cast(str, fresh["level_name"]))
            if root.name in reviewed_worlds
        )
        if [root.name for root in roots] != reviewed_worlds:
            raise HTTPException(
                409, "The reviewed world folders changed. Review the migration again."
            )
        try:
            provisioned = await app_mod.provision_profile(
                ctx.http_client,
                ctx.config.server_root,
                payload.directory_name,
                payload.target_distribution,
                cast(str, fresh["minecraft_version"]),
                payload.loader_version,
                java_executable,
            )
        except ProvisionError as exc:
            if "already exists" in str(exc):
                suggestion = suggest_available_directory_name(
                    payload.directory_name,
                    lambda candidate: (ctx.config.server_root / candidate).exists(),
                )
                raise FieldValidationError(
                    409,
                    str(exc),
                    fields=[
                        FieldError(
                            field="directory_name",
                            reason=ReasonCode.ALREADY_EXISTS,
                            message="That server folder name is already taken.",
                            rule=None,
                            suggestion=suggestion,
                        )
                    ],
                ) from exc
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "The new server folder could not be created.") from exc

        target = Path(provisioned.directory)
        try:
            copied = await asyncio.to_thread(
                app_mod.copy_worlds,
                roots,
                target,
                cast(str, fresh["level_name"]),
                profile.distribution,
                payload.target_distribution,
                cast(str, fresh["minecraft_version"]),
            )
        except (OSError, ValueError) as exc:
            removed = await app_mod.cleanup_partial_profile_directory(target)
            cleanup_detail = (
                "The incomplete target was removed"
                if removed
                else f"The incomplete target remains at {target} and must be inspected manually"
            )
            raise HTTPException(
                409,
                f"The world copy did not complete. {cleanup_detail}; the source was not changed.",
            ) from exc

        created = Profile(
            name=payload.name.strip(),
            server_directory=provisioned.directory,
            distribution=payload.target_distribution,
            minecraft_version=cast(str, fresh["minecraft_version"]),
            loader_version=provisioned.plan.loader_version,
            paper_build=provisioned.plan.paper_build,
            is_fixture=False,
        )
        try:
            db.add(created)
            db.flush()
            db.add_all(
                [
                    AuditEvent(
                        admin_id=admin.id,
                        profile_id=profile.id,
                        category="loader_migration",
                        result="source_retained",
                        safe_detail=(
                            f"Created protected {payload.target_distribution} copy "
                            f"{created.name}; source profile retained"
                        ),
                    ),
                    AuditEvent(
                        admin_id=admin.id,
                        profile_id=created.id,
                        category="loader_migration",
                        result="success",
                        safe_detail=(
                            f"Copied {', '.join(copied)} from {profile.name} using verified "
                            f"backup {payload.backup_id}"
                        ),
                    ),
                ]
            )
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            removed = await app_mod.cleanup_partial_profile_directory(target)
            cleanup_detail = (
                "The new folder was removed"
                if removed
                else f"The unregistered new folder remains at {target} and must be inspected"
            )
            raise HTTPException(
                409,
                f"The copied world could not be registered. {cleanup_detail}; the source was "
                "not changed.",
            ) from exc
        ctx.events.publish("profiles_changed", {})
        return {
            "id": created.id,
            "name": created.name,
            "distribution": created.distribution,
            "minecraft_version": created.minecraft_version,
            "loader_version": created.loader_version,
            "paper_build": created.paper_build,
            "worlds_copied": copied,
            "source_directory": str(source),
            "destination_directory": str(target),
            "world_copy_operations": fresh["world_copy_operations"],
            "source_profile_id": profile.id,
            "source_unchanged": True,
            "extensions": fresh["extensions"],
            "next_route": f"/servers/{created.id}/mods?migration=1",
            "eula_accepted": False,
        }

    @router.get("/api/v1/maintenance/changes")
    def maintenance_changes(request: Request, db: Db) -> dict[str, object]:
        """Return the versioned catalog of reviewable maintenance changes."""

        ctx.current(request, db)
        return maintenance_catalog().model_dump()

    @router.get("/api/v1/profiles/{profile_id}/maintenance/upgrades")
    async def maintenance_upgrades(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        """Report published server releases and whether Blockstead can install one."""

        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        return (await upgrade_review_for(ctx, profile, db)).model_dump()

    @router.get("/api/v1/profiles/{profile_id}/maintenance/upgrades/recoveries")
    def maintenance_upgrade_recoveries(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        require_role(ctx.current(request, db)[0])
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        return {
            "recoveries": list_available_launch_recoveries(
                server_directory=ctx.profile_directory(profile.id, db),
                recovery_root=ctx.config.data_dir,
                profile_id=profile.id,
                distribution=profile.distribution,
            )
        }

    @router.post("/api/v1/profiles/{profile_id}/maintenance/upgrades/apply")
    async def apply_server_upgrade(
        profile_id: str,
        payload: ServerUpgradeRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        """Apply one reviewed direct-artifact upgrade to a stopped server."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        ctx.require_server_stopped()
        fresh = await build_maintenance_plan(
            ctx,
            profile,
            MaintenanceRequest(
                change_id="server_upgrade",
                minecraft_version=payload.minecraft_version,
                paper_build=payload.paper_build,
                loader_version=payload.loader_version,
            ),
            db,
        )
        if fresh.plan_id != payload.plan_id:
            raise HTTPException(
                409,
                "This server or its published upgrade target changed since the review. "
                "Run the preflight again before applying an upgrade.",
            )
        if fresh.readiness in {"blocked", "not_applicable"}:
            raise HTTPException(409, fresh.detail)
        if (
            not fresh.protection.verified
            or fresh.protection.age_hours is None
            or fresh.protection.age_hours > FRESH_PROTECTION_HOURS
        ):
            raise HTTPException(
                409,
                "Create a fresh verified backup, then run the upgrade preflight again.",
            )
        if profile.distribution == "paper" and (
            payload.paper_build is None or payload.paper_build != fresh.upgrade_paper_build
        ):
            raise HTTPException(
                409,
                "This Paper upgrade is not pinned to the exact stable build reviewed. "
                "Run the preflight again and submit its paper_build.",
            )
        if profile.distribution == "fabric" and (
            payload.loader_version is None
            or payload.loader_version != fresh.upgrade_loader_version
        ):
            raise HTTPException(
                409,
                "This Fabric upgrade is not pinned to the exact stable loader reviewed. "
                "Run the preflight again and submit its loader_version.",
            )
        upgrade_review = await upgrade_review_for(ctx, profile, db)
        target = selected_upgrade_candidate(
            upgrade_review,
            payload.minecraft_version,
            payload.paper_build,
            payload.loader_version,
        )
        if target is None or not target.installable:
            raise HTTPException(
                409,
                "That release is no longer the reviewed installable upgrade. "
                "Read the current release list and run the preflight again.",
            )

        directory = ctx.profile_directory(profile.id, db)
        staging: Path | None = None
        recovery_id: str | None = None
        try:
            async with ctx.update_lock:
                if ctx.update_install_in_progress():
                    raise HTTPException(
                        409,
                        "Blockstead itself is being updated. Upgrade the Minecraft server "
                        "after that finishes.",
                    )
                if profile.id in ctx.restoring_profiles:
                    raise HTTPException(
                        409, "A restore is in progress for this server. Wait for it to finish."
                    )
                pending_backup = db.scalar(
                    select(BackupRecord).where(
                        BackupRecord.profile_id == profile.id,
                        BackupRecord.status == "in_progress",
                    )
                )
                if pending_backup is not None:
                    raise HTTPException(
                        409, "A backup is still in progress. Wait for it to finish."
                    )
                ctx.require_server_stopped()
                active = active_launch_file(profile.distribution, directory)
                if profile.distribution == "paper":
                    try:
                        active_sha256 = await asyncio.to_thread(app_mod._file_sha256, active)
                    except OSError as exc:
                        raise HTTPException(
                            409,
                            "Blockstead could not read the active Paper jar. Run the "
                            "upgrade preflight again after checking the server folder.",
                        ) from exc
                    if (
                        fresh.upgrade_current_paper_sha256 is None
                        or active_sha256 != fresh.upgrade_current_paper_sha256
                    ):
                        raise HTTPException(
                            409,
                            "The active Paper jar changed since the review. Run the "
                            "upgrade preflight again before applying it.",
                        )
                    plan = await app_mod.resolve_plan(
                        ctx.http_client,
                        "paper",
                        payload.minecraft_version,
                        paper_build=payload.paper_build,
                    )
                elif profile.distribution == "fabric":
                    try:
                        active_sha256 = await asyncio.to_thread(app_mod._file_sha256, active)
                    except OSError as exc:
                        raise HTTPException(
                            409,
                            "Blockstead could not read the active Fabric launcher. Run "
                            "the upgrade preflight again after checking the server folder.",
                        ) from exc
                    if (
                        fresh.upgrade_current_loader_sha256 is None
                        or active_sha256 != fresh.upgrade_current_loader_sha256
                    ):
                        raise HTTPException(
                            409,
                            "The active Fabric launcher changed since the review. Run the "
                            "upgrade preflight again before applying it.",
                        )
                    plan = await app_mod.resolve_plan(
                        ctx.http_client,
                        "fabric",
                        payload.minecraft_version,
                        loader_version=payload.loader_version,
                    )
                else:
                    plan = await app_mod.resolve_plan(
                        ctx.http_client, profile.distribution, payload.minecraft_version
                    )
                if plan.minecraft_version != payload.minecraft_version:
                    raise HTTPException(
                        409,
                        "The official resolver returned a different Minecraft release than "
                        "the reviewed target. Run the preflight again.",
                    )
                if profile.distribution == "paper" and (
                    plan.paper_build != fresh.upgrade_paper_build
                    or plan.paper_build != payload.paper_build
                    or plan.checksum_algorithm != "sha256"
                    or not plan.checksum
                    or plan.checksum.casefold()
                    != (fresh.upgrade_paper_sha256 or "").casefold()
                ):
                    raise HTTPException(
                        409,
                        "Paper's published build or SHA-256 changed since the review. "
                        "Run the upgrade preflight again.",
                    )
                if profile.distribution == "fabric" and (
                    plan.loader_version != fresh.upgrade_loader_version
                    or plan.loader_version != payload.loader_version
                    or fresh.upgrade_loader_artifact
                    != f"{plan.url}\x1f{plan.file_name}"
                ):
                    raise HTTPException(
                        409,
                        "Fabric's stable loader or launcher artifact changed since the "
                        "review. Run the upgrade preflight again.",
                    )
                if profile.distribution in {"vanilla", "paper"} and (
                    not plan.checksum_algorithm or not plan.checksum
                ):
                    raise HTTPException(
                        409,
                        "The official release did not provide the checksum Blockstead "
                        "requires for an automatic server upgrade.",
                    )
                staging = create_upgrade_staging(directory)
                await app_mod.download_verified_file(
                    ctx.http_client,
                    plan.url,
                    staging,
                    active.name,
                    plan.checksum_algorithm,
                    plan.checksum,
                )
                if profile.distribution == "paper":
                    try:
                        latest_active_sha256 = await asyncio.to_thread(
                            app_mod._file_sha256, active
                        )
                    except OSError as exc:
                        raise HTTPException(
                            409,
                            "Blockstead could not recheck the active Paper jar; the "
                            "staged download was discarded.",
                        ) from exc
                    if (
                        fresh.upgrade_current_paper_sha256 is None
                        or latest_active_sha256 != fresh.upgrade_current_paper_sha256
                    ):
                        raise HTTPException(
                            409,
                            "The active Paper jar changed while the upgrade was being "
                            "prepared. The staged download was discarded; review again.",
                        )
                if profile.distribution == "fabric":
                    try:
                        latest_active_sha256 = await asyncio.to_thread(
                            app_mod._file_sha256, active
                        )
                    except OSError as exc:
                        raise HTTPException(
                            409,
                            "Blockstead could not recheck the active Fabric launcher; the "
                            "staged download was discarded.",
                        ) from exc
                    if (
                        fresh.upgrade_current_loader_sha256 is None
                        or latest_active_sha256 != fresh.upgrade_current_loader_sha256
                    ):
                        raise HTTPException(
                            409,
                            "The active Fabric launcher changed while the upgrade was being "
                            "prepared. The staged download was discarded; review again.",
                        )
                recovery = promote_launch_upgrade(
                    server_directory=directory,
                    distribution=profile.distribution,
                    staged_file=staging / active.name,
                    recovery_root=ctx.config.data_dir,
                    profile_id=profile.id,
                    previous_version=profile.minecraft_version,
                    new_version=plan.minecraft_version,
                    previous_loader_version=profile.loader_version,
                    new_loader_version=plan.loader_version,
                    previous_paper_build=profile.paper_build,
                    new_paper_build=plan.paper_build,
                )
                recovery_id = recovery.recovery_id
                profile.minecraft_version = plan.minecraft_version
                if plan.loader_version is not None:
                    profile.loader_version = plan.loader_version
                if profile.distribution == "paper":
                    profile.paper_build = plan.paper_build
                db.add(
                    AuditEvent(
                        admin_id=admin.id,
                        profile_id=profile.id,
                        category="server_upgrade",
                        result="success",
                        safe_detail=(
                            f"Upgraded {profile.name} to {plan.minecraft_version}; "
                            + (
                                f"Paper build {plan.paper_build} "
                                f"(SHA-256 {plan.checksum}); "
                                if profile.distribution == "paper"
                                else (
                                    f"Fabric loader {plan.loader_version}; "
                                    if profile.distribution == "fabric"
                                    else ""
                                )
                            )
                            + f"preserved launch recovery {recovery.recovery_id}; "
                            "world data was not rolled back"
                        ),
                    )
                )
                db.commit()
        except ProvisionError as exc:
            db.rollback()
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="server_upgrade",
                    result="failed",
                    safe_detail=f"Server upgrade failed before activation: {exc}",
                )
            )
            db.commit()
            raise HTTPException(409, str(exc)) from exc
        except UpgradeOperationError as exc:
            db.rollback()
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="server_upgrade",
                    result="failed",
                    safe_detail=f"Server upgrade was not activated: {exc}",
                )
            )
            db.commit()
            raise HTTPException(409, str(exc)) from exc
        except SQLAlchemyError as exc:
            db.rollback()
            recovery_problem: str | None = None
            if recovery_id is not None:
                try:
                    rollback_launch_upgrade(
                        server_directory=directory,
                        recovery_root=ctx.config.data_dir,
                        profile_id=profile_id,
                        recovery_id=recovery_id,
                        distribution=profile.distribution,
                    )
                except UpgradeOperationError as recovery_exc:
                    recovery_problem = str(recovery_exc)
            if recovery_problem:
                raise HTTPException(
                    500,
                    "The launch file changed, but Blockstead could not save the new "
                    "profile version or restore the prior launch file. Leave the server "
                    f"stopped and inspect its recovery record: {recovery_problem}",
                ) from exc
            raise HTTPException(
                500,
                "Blockstead could not save the upgraded profile, so the prior launch "
                "file was restored.",
            ) from exc
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

        assert recovery_id is not None
        ctx.events.publish("profiles_changed", {})
        return {
            "minecraft_version": profile.minecraft_version,
            "loader_version": profile.loader_version,
            "paper_build": profile.paper_build if profile.distribution == "paper" else None,
            "recovery_id": recovery_id,
            "restart_required": True,
            "detail": (
                f"{profile.name} now uses {profile.minecraft_version}. The previous "
                "launch file is preserved for an explicit rollback. Start the server "
                "when ready and check its console; Blockstead never rolls a world back "
                "automatically."
            ),
        }

    @router.post("/api/v1/profiles/{profile_id}/maintenance/upgrades/recovery/{recovery_id}")
    async def rollback_server_upgrade(
        profile_id: str,
        recovery_id: str,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        """Explicitly restore a preserved launch file, never the world."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        async with ctx.update_lock:
            if ctx.update_install_in_progress():
                raise HTTPException(
                    409,
                    "Blockstead itself is being updated. Restore the Minecraft server "
                    "after that finishes.",
                )
            ctx.require_server_stopped()
            try:
                recovered = rollback_launch_upgrade(
                    server_directory=ctx.profile_directory(profile.id, db),
                    recovery_root=ctx.config.data_dir,
                    profile_id=profile.id,
                    recovery_id=recovery_id,
                    distribution=profile.distribution,
                )
            except UpgradeOperationError as exc:
                raise HTTPException(409, str(exc)) from exc
            previous_version = recovered.get("previous_version")
            previous_loader = recovered.get("previous_loader_version")
            previous_paper_build = recovered.get("previous_paper_build")
            profile.minecraft_version = (
                previous_version if isinstance(previous_version, str) else None
            )
            profile.loader_version = previous_loader if isinstance(previous_loader, str) else None
            profile.paper_build = (
                previous_paper_build
                if isinstance(previous_paper_build, int)
                and not isinstance(previous_paper_build, bool)
                and previous_paper_build > 0
                else None
            )
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="server_upgrade",
                    result="recovered",
                    safe_detail=(
                        f"Restored the prior launch file for {profile.name} from "
                        f"recovery {recovery_id}; world data was not changed"
                    ),
                )
            )
            try:
                db.commit()
            except SQLAlchemyError as exc:
                db.rollback()
                try:
                    restore_newer_launch_after_failed_recovery(
                        server_directory=ctx.profile_directory(profile.id, db),
                        recovery_root=ctx.config.data_dir,
                        profile_id=profile.id,
                        recovery_id=recovery_id,
                        distribution=profile.distribution,
                    )
                except UpgradeOperationError as recovery_exc:
                    raise HTTPException(
                        500,
                        "The previous launch file was restored, but Blockstead could "
                        "not save its version metadata or return to the newer launch "
                        "file. Leave the server stopped and inspect its recovery record: "
                        f"{recovery_exc}",
                    ) from exc
                raise HTTPException(
                    500,
                    "Blockstead could not save the restored version metadata, so the "
                    "newer launch file was put back. The verified rollback remains "
                    "available.",
                ) from exc
        recovered_paper_build = profile.paper_build
        if (
            profile.distribution == "paper"
            and profile.minecraft_version is not None
            and recovered_paper_build is None
        ):
            try:
                recovered_paper_build = (
                    await upgrade_review_for(ctx, profile, db)
                ).current_paper_build
            except (PaperBuildError, ProvisionError):
                recovered_paper_build = None
        ctx.events.publish("profiles_changed", {})
        return {
            "minecraft_version": profile.minecraft_version,
            "loader_version": profile.loader_version,
            "paper_build": recovered_paper_build,
            "restart_required": True,
            "detail": (
                "The previous launch file was restored"
                + (
                    f" (Paper build {recovered_paper_build})"
                    if recovered_paper_build is not None
                    else ""
                )
                + ". The world was not rolled back; review the distribution's "
                "downgrade guidance before starting."
            ),
        }

    @router.post("/api/v1/profiles/{profile_id}/maintenance/preflight")
    async def maintenance_preflight(
        profile_id: str,
        payload: MaintenanceRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        """Review one maintenance change against current evidence. Changes nothing."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        plan = await build_maintenance_plan(ctx, profile, payload, db)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="maintenance_preflight",
                result="reviewed",
                safe_detail=maintenance_audit_detail(plan, profile.name),
            )
        )
        db.commit()
        return plan.model_dump()

    @router.post(
        "/api/v1/profiles/{profile_id}/maintenance/schedule",
        status_code=201,
        response_model=None,
    )
    async def schedule_reviewed_plan(
        profile_id: str,
        payload: MaintenanceScheduleRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object] | JSONResponse:
        """Book a one-time maintenance window for a plan the owner just reviewed."""

        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        run_at_dt = datetime.strptime(payload.run_at, "%Y-%m-%dT%H:%M")
        if run_at_dt <= datetime.now().replace(second=0, microsecond=0):
            raise HTTPException(422, "Choose a maintenance time in the future.")

        fresh = await build_maintenance_plan(
            ctx,
            profile,
            MaintenanceRequest(
                change_id=payload.change_id,
                minecraft_version=payload.minecraft_version,
                paper_build=payload.paper_build,
                loader_version=payload.loader_version,
            ),
            db,
        )
        if fresh.plan_id != payload.plan_id:
            db.add(
                AuditEvent(
                    admin_id=admin.id,
                    profile_id=profile.id,
                    category="maintenance_schedule",
                    result="refused",
                    safe_detail=(
                        f"Refused to schedule a stale plan for {profile.name}: reviewed "
                        f"{payload.plan_id}, current evidence is {fresh.plan_id}"
                    ),
                )
            )
            db.commit()
            return JSONResponse(
                status_code=409,
                content={
                    "error": {
                        "code": "stale_plan",
                        "message": (
                            "This server has changed since you reviewed that plan, so "
                            "Blockstead did not schedule it. Review the current plan below."
                        ),
                    },
                    "plan": fresh.model_dump(),
                },
            )
        if fresh.readiness == "blocked":
            raise HTTPException(
                409, "This plan is blocked right now, so Blockstead will not schedule it."
            )
        if fresh.readiness == "not_applicable":
            raise HTTPException(
                409, "There is nothing to change, so there is nothing to schedule."
            )

        pending_count = db.scalar(
            select(func.count())
            .select_from(AutomationEvent)
            .where(
                AutomationEvent.profile_id == profile_id,
                AutomationEvent.completed_at.is_(None),
            )
        )
        if pending_count is not None and pending_count >= 20:
            raise HTTPException(409, "This server already has 20 pending maintenance events.")
        if db.scalar(select(Schedule).where(Schedule.profile_id == profile_id)) is None:
            db.add(Schedule(profile_id=profile_id, enabled=False))
        event = AutomationEvent(
            profile_id=profile_id,
            run_at=payload.run_at,
            backup_before_stop=True,
            power_off_after_stop=False,
            only_when_empty=payload.only_when_empty,
        )
        db.add(event)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="maintenance_schedule",
                result="success",
                safe_detail=(
                    f"Scheduled “{fresh.change.title}” on {profile.name} for "
                    f"{payload.run_at} from reviewed plan {fresh.plan_id}"
                    + (
                        f"; Paper build {fresh.upgrade_paper_build} "
                        f"(SHA-256 {fresh.upgrade_paper_sha256})"
                        if fresh.upgrade_paper_build is not None
                        else (
                            f"; Fabric loader {fresh.upgrade_loader_version}"
                            if fresh.upgrade_loader_version is not None
                            else ""
                        )
                    )
                ),
            )
        )
        db.commit()
        return {
            "id": event.id,
            "profile_id": profile_id,
            "run_at": payload.run_at,
            "plan_id": fresh.plan_id,
            "change_id": payload.change_id,
            "minecraft_version": fresh.upgrade_target,
            "paper_build": fresh.upgrade_paper_build,
            "paper_sha256": fresh.upgrade_paper_sha256,
            "loader_version": fresh.upgrade_loader_version,
            "only_when_empty": payload.only_when_empty,
            "backup_before_stop": True,
            "detail": (
                f"Blockstead will stop {profile.name} at {payload.run_at} after a "
                "verified backup. Applying the change itself is still yours to do."
            ),
        }

    return router
