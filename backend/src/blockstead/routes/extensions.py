"""Extensions, catalogs, manual imports, loadout validation, modpacks, and mod configs routes."""

import asyncio
import hashlib
import re
import secrets
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .. import app as app_mod
from ..app_context import CURSEFORGE_KEY_NAME, AppContext
from ..catalog import CatalogError, PlannedFile
from ..curseforge import PROJECT_ID_PATTERN as CURSEFORGE_PROJECT_PATTERN
from ..curseforge import list_categories as curseforge_categories
from ..curseforge import list_project_versions as curseforge_versions
from ..curseforge import plan_install as curseforge_plan_install
from ..distributions import DISTRIBUTIONS, LaunchPlanError, launch_arguments
from ..extension_command_packs import ExtensionRecommendation, recommendation_payload
from ..extension_ops import (
    MAX_UPLOAD_BYTES,
    SUPPORTED_CHECKSUMS,
    ExtensionOpsError,
    checksum_matches,
    create_manual_staging_directory,
    create_staging_directory,
    disabled_directory,
    ensure_managed_directory,
    place_upload,
    promote_staged_files,
    set_all_enabled,
    set_enabled,
    stage_uploaded_jar,
    validate_jar_archive,
)
from ..extension_ops import remove as remove_extension
from ..extension_origins import (
    OriginRegistryError,
    forget_origin,
    load_origin_map,
    record_catalog_files,
    record_existing_origin,
    record_local_files,
)
from ..extension_updates import (
    ExtensionRecoveryError,
    ExtensionUpdateReview,
    list_available_extension_recoveries,
)
from ..extension_updates import build_review as build_extension_update_review
from ..extension_updates import discard_recovery as discard_extension_recovery
from ..extension_updates import finalize_recovery as finalize_extension_recovery
from ..extension_updates import prepare_recovery as prepare_extension_recovery
from ..extension_updates import rollback_update as rollback_extension_update
from ..extensions import (
    ExtensionEntry,
    ExtensionsView,
    dependency_version_satisfied,
    inspect_extension_jar,
    read_extensions,
)
from ..hangar import PROJECT_PATH_PATTERN as HANGAR_PROJECT_PATTERN
from ..hangar import list_categories as hangar_categories
from ..hangar import list_project_versions as hangar_versions
from ..java_runtime import find_java
from ..loadout_lockfiles import (
    MAX_LOCKFILE_BYTES,
    OriginMap,
    build_loadout_lockfile,
    review_loadout_lockfile,
    serialize_loadout_lockfile,
)
from ..maintenance import FRESH_PROTECTION_HOURS, MaintenanceRequest
from ..manual_imports import (
    MAX_IMPORT_FILES,
    ManualImportApplyRequest,
    cleanup_expired,
    load_manifest,
    save_manifest,
)
from ..mod_configs import ModConfigError, list_mod_configs, read_mod_config, write_mod_config
from ..models import AppSecret, AuditEvent, Profile
from ..modpacks import MAX_MRPACK_BYTES, ModpackError, search_modpacks
from ..modrinth import ModrinthError
from ..player_pack_exports import (
    PlayerPackExportError,
    PlayerPackExportResult,
    build_player_mrpack,
)
from ..provisioning import ProvisionError
from ..safe_start import (
    SafeStartError,
    cleanup_reviewed_batches,
    cleanup_validation_workspaces,
    delete_reviewed_batch,
    identify_reviewed_batch,
    load_reviewed_batch,
    plan_safe_test_start,
    run_safe_test_start,
    save_reviewed_batch,
)
from ..schemas import (
    PROJECT_ID_PATTERN,
    CurseForgeKeyRequest,
    InstallRequest,
    ModConfigUpdateRequest,
    ModpackInstallRequest,
    SafeTestStartRequest,
    ToggleAllRequest,
    ToggleRequest,
    UpdateRequest,
    UpdateReviewRequest,
)
from ..security import require_role
from ..shared_map import (
    SharedMapError,
    apply_low_resource_profile,
    local_health_url,
    read_shared_map,
)
from .maintenance import build_maintenance_plan


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/profiles/{profile_id}/extensions")
    def profile_extensions(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        info = DISTRIBUTIONS.get(profile.distribution, DISTRIBUTIONS["unknown"])
        if info.extension_directory is not None:
            cleanup_expired(directory / info.extension_directory)
        return read_extensions(directory, profile.distribution).model_dump()

    @router.get("/api/v1/profiles/{profile_id}/shared-map")
    async def profile_shared_map(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        view = read_shared_map(directory, profile.distribution)
        snapshot = ctx.manager.snapshot()
        running = (
            ctx.app.state.active_profile_id == profile.id and snapshot["state"] == "RUNNING"
        )
        if not running:
            health = {
                "state": "not_running",
                "detail": "Start this server before checking its map web service.",
                "checked_at": None,
            }
        else:
            url, unavailable = local_health_url(view)
            if url is None:
                health = {
                    "state": "unavailable",
                    "detail": unavailable or "Map health is unavailable.",
                    "checked_at": datetime.now(UTC).isoformat(),
                }
            else:
                try:
                    response = await ctx.http_client.get(
                        url,
                        headers={"Range": "bytes=0-1024"},
                        timeout=httpx.Timeout(2.0),
                        follow_redirects=False,
                    )
                    health = {
                        "state": "available" if response.status_code < 500 else "unhealthy",
                        "detail": (
                            "The local squaremap web service responded with HTTP "
                            f"{response.status_code}."
                        ),
                        "checked_at": datetime.now(UTC).isoformat(),
                    }
                except httpx.HTTPError:
                    health = {
                        "state": "unreachable",
                        "detail": (
                            "The local squaremap web service did not respond on its "
                            "configured port."
                        ),
                        "checked_at": datetime.now(UTC).isoformat(),
                    }
        return {**view.model_dump(), "health": health}

    @router.post("/api/v1/profiles/{profile_id}/shared-map/low-resource")
    async def apply_shared_map_low_resource_profile(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        snapshot = ctx.manager.snapshot()
        if ctx.app.state.active_profile_id == profile.id and snapshot["state"] not in {
            "STOPPED",
            "CRASHED",
        }:
            raise HTTPException(
                409, "Stop this server before changing squaremap's render profile."
            )
        try:
            result = await asyncio.to_thread(
                apply_low_resource_profile,
                ctx.profile_directory(profile_id, db),
                profile.distribution,
            )
        except SharedMapError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="shared_map_profile",
                result="success",
                safe_detail=(
                    "Applied squaremap's low-resource profile; both render pools are capped at "
                    f"one thread, with backup {result.backup_path}"
                ),
            )
        )
        db.commit()
        return {
            **result.model_dump(),
            "detail": (
                "Capped squaremap's normal and background render pools at one thread. "
                "The previous config was kept in Blockstead's server configuration backups."
            ),
        }

    def extension_context(profile_id: str, db: Session) -> tuple[Profile, Path]:
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
        info = DISTRIBUTIONS.get(profile.distribution, DISTRIBUTIONS["unknown"])
        if info.extension_directory is None:
            raise HTTPException(409, "This server distribution does not load plugins or mods.")
        return profile, directory / info.extension_directory

    def require_published_checksums(planned: list[PlannedFile]) -> None:
        if not planned:
            raise HTTPException(409, "The catalog did not provide any extension files to install.")
        missing = [
            item.file_name for item in planned if not item.checksum_algorithm or not item.checksum
        ]
        if missing:
            raise HTTPException(
                409,
                "Blockstead will not automatically install files without a published "
                f"checksum: {', '.join(missing)}.",
            )
        invalid = [
            item.file_name
            for item in planned
            if item.checksum_algorithm is None
            or item.checksum_algorithm not in SUPPORTED_CHECKSUMS
            or not isinstance(item.checksum, str)
            or not re.fullmatch(r"[0-9a-fA-F]+", item.checksum)
            or len(item.checksum) != hashlib.new(item.checksum_algorithm).digest_size * 2
        ]
        if invalid:
            raise HTTPException(
                409,
                "Blockstead will not automatically install files with an unsupported "
                f"or invalid published checksum: {', '.join(invalid)}.",
            )

    async def stage_extension_install(
        extension_dir: Path,
        planned: list[PlannedFile],
        *,
        retire_names: frozenset[str] = frozenset(),
        expected_retired_checksums: dict[str, tuple[str, str]] | None = None,
    ) -> tuple[list[dict[str, object]], list[str]]:
        require_published_checksums(planned)
        names = [item.file_name for item in planned]
        if len({name.casefold() for name in names}) != len(names):
            raise HTTPException(409, "The catalog returned duplicate extension file names.")
        staging: Path | None = None
        staged: list[tuple[PlannedFile, str]] = []
        skipped: list[str] = []
        try:
            directory = ensure_managed_directory(extension_dir, create=True)
            disabled = ensure_managed_directory(disabled_directory(directory))
            staging = create_staging_directory(directory)
            for planned_file in planned:
                target = directory / planned_file.file_name
                disabled_target = disabled / planned_file.file_name
                if disabled_target.exists() or disabled_target.is_symlink():
                    raise HTTPException(
                        409,
                        f"A disabled extension already uses the name {planned_file.file_name}. "
                        "Enable or remove it before installing another file with that name.",
                    )
                if target.exists() or target.is_symlink():
                    if planned_file.file_name not in retire_names:
                        assert planned_file.checksum_algorithm is not None
                        assert planned_file.checksum is not None
                        if checksum_matches(
                            target, planned_file.checksum_algorithm, planned_file.checksum
                        ):
                            skipped.append(planned_file.file_name)
                            continue
                        raise HTTPException(
                            409,
                            f"A file named {planned_file.file_name} already exists with a "
                            "different checksum. Nothing was replaced.",
                        )
                try:
                    sha256 = await app_mod.download_verified_file(
                        ctx.http_client,
                        planned_file.url,
                        staging,
                        planned_file.file_name,
                        planned_file.checksum_algorithm,
                        planned_file.checksum,
                    )
                except ProvisionError as exc:
                    raise HTTPException(400, str(exc)) from exc
                try:
                    validate_jar_archive(staging / planned_file.file_name)
                except ExtensionOpsError as exc:
                    raise HTTPException(400, str(exc)) from exc
                staged.append((planned_file, sha256))

            if staged:
                promote_staged_files(
                    directory,
                    staging,
                    [item.file_name for item, _ in staged],
                    retire_names=retire_names,
                    expected_retired_checksums=expected_retired_checksums,
                )
        except ExtensionOpsError as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
        return (
            [
                {
                    "file_name": item.file_name,
                    "version_number": item.version_number,
                    "required_by": item.required_by,
                    "sha256": sha256,
                }
                for item, sha256 in staged
            ],
            skipped,
        )

    def persist_reviewed_batch(
        extension_dir: Path,
        file_names: list[str],
        *,
        review_id: str | None = None,
    ) -> tuple[str | None, str | None]:
        if not file_names:
            return None, None
        if len(file_names) > 20:
            return None, "This install is too large to quarantine as one reviewed batch."
        identity = review_id or secrets.token_hex(8)
        try:
            entries = [inspect_extension_jar(extension_dir / name) for name in file_names]
            batch = identify_reviewed_batch(extension_dir, identity, entries)
            save_reviewed_batch(extension_dir, batch)
        except SafeStartError as exc:
            return None, str(exc)
        return identity, None

    def missing_paper_dependencies(
        directory: Path, profile: Profile, planned: list[PlannedFile]
    ) -> list[str]:
        installed = {
            entry.identifier.casefold()
            for entry in read_extensions(directory, profile.distribution).entries
            if entry.identifier
        }
        required = {
            name
            for item in planned
            for name in item.required_plugins
            if name.casefold() not in installed
        }
        return sorted(required, key=str.casefold)

    def catalog_project_pattern(source: str) -> re.Pattern[str]:
        if source == "hangar":
            return HANGAR_PROJECT_PATTERN
        if source == "curseforge":
            return CURSEFORGE_PROJECT_PATTERN
        if source == "modrinth":
            return PROJECT_ID_PATTERN
        raise HTTPException(422, "That catalog is not one Blockstead knows.")

    def curseforge_key(db: Session) -> str | None:
        row = db.get(AppSecret, CURSEFORGE_KEY_NAME)
        return row.value if row else None

    @router.get("/api/v1/settings/curseforge")
    def curseforge_settings(request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return {"configured": curseforge_key(db) is not None}

    @router.put("/api/v1/settings/curseforge")
    def curseforge_settings_update(
        payload: CurseForgeKeyRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        row = db.get(AppSecret, CURSEFORGE_KEY_NAME)
        if row is None:
            db.add(AppSecret(key=CURSEFORGE_KEY_NAME, value=payload.api_key))
        else:
            row.value = payload.api_key
        db.add(
            AuditEvent(
                admin_id=admin.id,
                category="settings_change",
                result="success",
                safe_detail="Stored a CurseForge API key",
            )
        )
        db.commit()
        return {"configured": True}

    @router.delete("/api/v1/settings/curseforge")
    def curseforge_settings_clear(request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        row = db.get(AppSecret, CURSEFORGE_KEY_NAME)
        if row is not None:
            db.delete(row)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                category="settings_change",
                result="success",
                safe_detail="Removed the CurseForge API key",
            )
        )
        db.commit()
        return {"configured": False}

    @router.get("/api/v1/profiles/{profile_id}/catalog/search")
    async def extension_search(
        profile_id: str,
        query: str,
        request: Request,
        db: Db,
        source: str = "modrinth",
        categories: str = "",
        sort: str = "relevance",
        offset: int = 0,
    ) -> dict[str, object]:
        ctx.current(request, db)
        profile, _ = extension_context(profile_id, db)
        catalog_project_pattern(source)
        if len(query) > 100 or (
            not query.strip() and not categories.strip() and sort == "relevance"
        ):
            raise HTTPException(422, "Enter a search of at most 100 characters.")
        if len(categories) > 300:
            raise HTTPException(422, "That category filter is too long.")
        chosen_categories = [item for item in categories.split(",") if item]
        try:
            if source == "curseforge":
                page = await app_mod.curseforge_search(
                    ctx.http_client,
                    curseforge_key(db),
                    profile.distribution,
                    profile.minecraft_version,
                    query.strip(),
                    categories=chosen_categories,
                    sort=sort,
                    offset=max(0, offset),
                )
            else:
                search_catalog = (
                    app_mod.hangar_search if source == "hangar" else app_mod.modrinth_search
                )
                page = await search_catalog(
                    ctx.http_client,
                    profile.distribution,
                    profile.minecraft_version,
                    query.strip(),
                    categories=chosen_categories,
                    sort=sort,
                    offset=max(0, offset),
                )
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "minecraft_version": profile.minecraft_version,
            "source": source,
            "projects": [project.model_dump() for project in page.projects],
            "total": page.total,
            "offset": page.offset,
            "limit": page.limit,
        }

    @router.get("/api/v1/profiles/{profile_id}/catalog/categories")
    async def extension_categories(
        profile_id: str, request: Request, db: Db, source: str = "modrinth"
    ) -> dict[str, object]:
        ctx.current(request, db)
        profile, _ = extension_context(profile_id, db)
        catalog_project_pattern(source)
        try:
            if source == "curseforge":
                names = await curseforge_categories(
                    ctx.http_client, curseforge_key(db), profile.distribution
                )
            else:
                list_catalog_categories = (
                    hangar_categories if source == "hangar" else app_mod.modrinth_categories
                )
                names = await list_catalog_categories(ctx.http_client, profile.distribution)
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"source": source, "categories": names}

    async def recommendation_status(
        profile: Profile,
        recommendation: ExtensionRecommendation,
        active: set[str],
        states: dict[str, tuple[bool, bool]],
    ) -> dict[str, object]:
        active_state, disabled_state = states[recommendation.id]
        missing_dependencies = [
            dependency for dependency in recommendation.dependencies if dependency not in active
        ]
        version: object | None = None
        availability = "unknown"
        detail = "Compatibility could not be checked right now."

        if recommendation.runtime_mode == "paper-capability":
            availability = "bundled" if active_state else "unavailable"
            detail = (
                "Paper supplies the spark command family for this profile."
                if active_state
                else "This server distribution does not provide the bundled capability."
            )
        else:
            try:
                if recommendation.source == "hangar":
                    versions = await hangar_versions(
                        ctx.http_client,
                        profile.distribution,
                        profile.minecraft_version,
                        recommendation.project_id,
                    )
                else:
                    versions = await app_mod.modrinth_versions(
                        ctx.http_client,
                        profile.distribution,
                        profile.minecraft_version,
                        recommendation.project_id,
                    )
                chosen = next(
                    (item for item in versions if item.version_type == "release"),
                    versions[0] if versions else None,
                )
                if chosen is not None:
                    version = chosen.model_dump()
                    availability = "available"
                    detail = "A compatible release is available from the curated catalog."
                else:
                    availability = "unavailable"
                    detail = "No compatible release is listed for this server."
            except CatalogError:
                availability = "unknown"
                detail = "Could not check compatible releases right now."

        if availability == "bundled" and active_state:
            state = "bundled"
        elif active_state and not missing_dependencies:
            state = "active"
        elif disabled_state:
            state = "disabled"
        elif missing_dependencies:
            state = "needs-dependency"
        else:
            state = availability
        return {
            "id": recommendation.id,
            "project_id": recommendation.project_id,
            "source": recommendation.source,
            "title": recommendation.title,
            "purpose": recommendation.purpose,
            "state": state,
            "availability": availability,
            "detail": detail,
            "active": active_state and not missing_dependencies,
            "installed": active_state or disabled_state,
            "disabled": disabled_state,
            "dependencies": list(recommendation.dependencies),
            "missing_dependencies": missing_dependencies,
            "conflict_group": recommendation.conflict_group,
            "command_pack_id": recommendation.command_pack_id,
            "latest_version": version,
            "project_url": (
                f"https://hangar.papermc.io/{recommendation.project_id}"
                if recommendation.source == "hangar"
                else (
                    "https://modrinth.com/"
                    f"{'plugin' if profile.distribution == 'paper' else 'mod'}/"
                    f"{recommendation.project_id}"
                )
            ),
        }

    @router.get("/api/v1/profiles/{profile_id}/extensions/recommendations")
    async def extension_recommendations(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        info = DISTRIBUTIONS.get(profile.distribution, DISTRIBUTIONS["unknown"])
        if info.extension_directory is None:
            return {
                "distribution": profile.distribution,
                "minecraft_version": profile.minecraft_version,
                "recommendations": [],
            }
        profile, view, origin_project_ids = ctx.command_provider_context(profile_id, db)
        candidates, active, states = recommendation_payload(
            profile.distribution,
            view.entries,
            view.disabled_entries,
            profile.minecraft_version,
            origin_project_ids,
        )
        catalog_limit = asyncio.Semaphore(4)

        async def bounded_status(item: ExtensionRecommendation) -> dict[str, object]:
            async with catalog_limit:
                return await recommendation_status(profile, item, active, states)

        statuses = await asyncio.gather(*(bounded_status(item) for item in candidates))
        return {
            "distribution": profile.distribution,
            "minecraft_version": profile.minecraft_version,
            "recommendations": list(statuses),
        }

    @router.get("/api/v1/profiles/{profile_id}/catalog/versions")
    async def extension_versions(
        profile_id: str, project_id: str, request: Request, db: Db, source: str = "modrinth"
    ) -> dict[str, object]:
        ctx.current(request, db)
        profile, _ = extension_context(profile_id, db)
        if not catalog_project_pattern(source).match(project_id):
            raise HTTPException(422, "That project id is not one Blockstead accepts.")
        try:
            if source == "curseforge":
                versions = await curseforge_versions(
                    ctx.http_client,
                    curseforge_key(db),
                    profile.distribution,
                    profile.minecraft_version,
                    project_id,
                )
            else:
                list_catalog_versions = (
                    hangar_versions if source == "hangar" else app_mod.modrinth_versions
                )
                versions = await list_catalog_versions(
                    ctx.http_client,
                    profile.distribution,
                    profile.minecraft_version,
                    project_id,
                )
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"source": source, "versions": [version.model_dump() for version in versions]}

    @router.post("/api/v1/profiles/{profile_id}/extensions/install", status_code=201)
    async def extension_install(
        profile_id: str, payload: InstallRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir = extension_context(profile_id, db)
        if not catalog_project_pattern(payload.source).match(payload.project_id):
            raise HTTPException(422, "That project id is not one Blockstead accepts.")
        try:
            if payload.source == "curseforge":
                planned = await curseforge_plan_install(
                    ctx.http_client,
                    curseforge_key(db),
                    profile.distribution,
                    profile.minecraft_version,
                    payload.project_id,
                    payload.version_id,
                )
            else:
                plan_catalog_install = (
                    app_mod.hangar_plan_install
                    if payload.source == "hangar"
                    else app_mod.plan_install
                )
                planned = await plan_catalog_install(
                    ctx.http_client,
                    profile.distribution,
                    profile.minecraft_version,
                    payload.project_id,
                    payload.version_id,
                )
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        if payload.source == "hangar":
            missing = missing_paper_dependencies(extension_dir.parent, profile, planned)
            if missing:
                raise HTTPException(
                    409,
                    "This Paper plugin requires installed plugins that Blockstead cannot "
                    f"safely resolve from Hangar: {', '.join(missing)}.",
                )
        installed, skipped = await stage_extension_install(extension_dir, planned)
        batch_id, batch_warning = persist_reviewed_batch(
            extension_dir, [str(item["file_name"]) for item in installed]
        )
        origin_warning: str | None = None
        try:
            record_catalog_files(extension_dir, payload.source, planned)
        except OriginRegistryError as exc:
            origin_warning = str(exc)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="extension_install",
                result="success",
                safe_detail=(
                    f"Installed {len(installed)} file(s) from "
                    f"{payload.source} project {payload.project_id}"
                ),
            )
        )
        db.commit()
        return {
            "installed": installed,
            "skipped": skipped,
            "restart_required": True,
            "batch_id": batch_id,
            "warnings": [
                warning for warning in (origin_warning, batch_warning) if warning is not None
            ],
        }

    @router.post("/api/v1/profiles/{profile_id}/extensions/toggle")
    def extension_toggle(
        profile_id: str, payload: ToggleRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        _, extension_dir = extension_context(profile_id, db)
        try:
            set_enabled(extension_dir, payload.file_name, payload.enabled)
        except ExtensionOpsError as exc:
            raise HTTPException(409, str(exc)) from exc
        state = "enabled" if payload.enabled else "disabled"
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="extension_toggle",
                result="success",
                safe_detail=f"Marked {payload.file_name} as {state}",
            )
        )
        db.commit()
        return {
            "file_name": payload.file_name,
            "enabled": payload.enabled,
            "restart_required": True,
        }

    @router.get("/api/v1/profiles/{profile_id}/extensions/updates")
    async def extension_updates(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile, _ = extension_context(profile_id, db)
        view = read_extensions(ctx.profile_directory(profile_id, db), profile.distribution)
        entries = [entry for entry in view.entries if entry.sha512]
        try:
            found = await app_mod.modrinth_check_updates(
                ctx.http_client,
                profile.distribution,
                profile.minecraft_version,
                [entry.sha512 for entry in entries if entry.sha512],
            )
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        updates_list: list[dict[str, object]] = []
        unknown: list[str] = []
        up_to_date = 0
        for entry in entries:
            if entry.sha512 not in found:
                unknown.append(entry.file_name)
                continue
            planned = found[entry.sha512]
            if planned is None:
                up_to_date += 1
                continue
            updates_list.append(
                {
                    "file_name": entry.file_name,
                    "installed_version": entry.version,
                    "new_version_number": planned.version_number,
                    "new_file_name": planned.file_name,
                    "project_id": planned.project_id,
                    "version_id": planned.version_id,
                }
            )
        return {
            "updates": updates_list,
            "up_to_date": up_to_date,
            "unknown": sorted(unknown),
            "checked": len(entries),
        }

    async def reviewed_extension_update(
        profile: Profile,
        extension_dir: Path,
        entry: ExtensionEntry,
    ) -> tuple[list[PlannedFile], ExtensionUpdateReview]:
        assert entry.sha512 is not None
        try:
            found = await app_mod.modrinth_check_updates(
                ctx.http_client,
                profile.distribution,
                profile.minecraft_version,
                [entry.sha512],
            )
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        planned_update = found.get(entry.sha512)
        if planned_update is None:
            raise HTTPException(409, "No newer compatible version is known for that file.")
        try:
            update_plan = await app_mod.plan_install(
                ctx.http_client,
                profile.distribution,
                profile.minecraft_version,
                planned_update.project_id,
                planned_update.version_id,
            )
        except CatalogError as exc:
            raise HTTPException(400, str(exc)) from exc
        if (
            not update_plan
            or update_plan[0].project_id != planned_update.project_id
            or update_plan[0].version_id != planned_update.version_id
            or update_plan[0].file_name != planned_update.file_name
            or update_plan[0].checksum_algorithm != planned_update.checksum_algorithm
            or update_plan[0].checksum != planned_update.checksum
        ):
            raise HTTPException(409, "Modrinth returned an unusable extension update plan.")
        directory = ensure_managed_directory(extension_dir, create=True)
        verified_existing: set[str] = set()
        for item in update_plan[1:]:
            target = directory / item.file_name
            if (
                target.is_file()
                and not target.is_symlink()
                and item.checksum_algorithm
                and item.checksum
                and checksum_matches(target, item.checksum_algorithm, item.checksum)
            ):
                verified_existing.add(item.file_name)
        try:
            review = build_extension_update_review(
                profile_id=profile.id,
                distribution=profile.distribution,
                minecraft_version=profile.minecraft_version,
                required_java=app_mod.required_java_major(profile.minecraft_version),
                installed_name=entry.file_name,
                installed_version=entry.version,
                installed_sha512=entry.sha512,
                planned=update_plan,
                existing_names=frozenset(verified_existing),
            )
        except ExtensionRecoveryError as exc:
            raise HTTPException(409, str(exc)) from exc
        return update_plan, review

    def extension_update_entry(
        profile_id: str, file_name: str, db: Session
    ) -> tuple[Profile, Path, ExtensionEntry]:
        profile, extension_dir = extension_context(profile_id, db)
        view = read_extensions(ctx.profile_directory(profile_id, db), profile.distribution)
        entry = next((item for item in view.entries if item.file_name == file_name), None)
        if entry is None or not entry.sha512:
            raise HTTPException(404, "That file is not in the live extensions folder.")
        return profile, extension_dir, entry

    @router.post("/api/v1/profiles/{profile_id}/extensions/update-review")
    async def extension_update_review(
        profile_id: str,
        payload: UpdateReviewRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile, extension_dir, entry = extension_update_entry(profile_id, payload.file_name, db)
        _, review = await reviewed_extension_update(profile, extension_dir, entry)
        maintenance_plan = await build_maintenance_plan(
            ctx, profile, MaintenanceRequest(change_id="extension_update"), db
        )
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="maintenance_preflight",
                result="reviewed",
                safe_detail=(
                    f"Reviewed extension update {entry.file_name} -> "
                    f"{review.new_file_name}; update {review.review_id}; "
                    f"plan {maintenance_plan.plan_id}"
                ),
            )
        )
        db.commit()
        return {
            "review": review.model_dump(),
            "maintenance_plan": maintenance_plan.model_dump(),
        }

    @router.post("/api/v1/profiles/{profile_id}/extensions/update")
    async def extension_apply_update(
        profile_id: str, payload: UpdateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir, entry = extension_update_entry(profile_id, payload.file_name, db)
        update_plan, review = await reviewed_extension_update(profile, extension_dir, entry)
        if review.review_id != payload.review_id:
            raise HTTPException(
                409,
                "This extension update changed since it was reviewed. Review its files "
                "and dependencies again before applying it.",
            )
        maintenance_plan = await build_maintenance_plan(
            ctx, profile, MaintenanceRequest(change_id="extension_update"), db
        )
        if maintenance_plan.plan_id != payload.maintenance_plan_id:
            raise HTTPException(
                409,
                "This server changed since the maintenance review. Run the extension "
                "update review again before applying it.",
            )
        if (
            not maintenance_plan.protection.verified
            or maintenance_plan.protection.age_hours is None
            or maintenance_plan.protection.age_hours > FRESH_PROTECTION_HOURS
        ):
            raise HTTPException(
                409,
                "Create a fresh verified backup, then review this extension update again.",
            )
        planned = update_plan[0]
        if planned.file_name != entry.file_name and (extension_dir / planned.file_name).exists():
            raise HTTPException(409, "A file with the new version's name already exists.")
        assert entry.sha512 is not None
        recovery: Path | None = None
        try:
            previous_origin = load_origin_map(extension_dir).get(entry.file_name)
        except OriginRegistryError:
            previous_origin = None
        try:
            recovery_id, recovery = prepare_extension_recovery(
                recovery_root=ctx.config.data_dir,
                profile_id=profile.id,
                extension_directory=extension_dir,
                review=review,
                installed_sha512=entry.sha512,
                old_origin=(previous_origin.model_dump(mode="json") if previous_origin else None),
            )
            changed_names = {
                item.file_name for item in review.files if item.action != "already_present"
            }
            recovery_files: list[tuple[str, str, str]] = []
            for item in update_plan:
                if item.file_name not in changed_names:
                    continue
                if not item.checksum_algorithm or not item.checksum:
                    raise HTTPException(
                        409,
                        "The reviewed update lost a required published checksum.",
                    )
                recovery_files.append((item.file_name, item.checksum_algorithm, item.checksum))
            finalize_extension_recovery(recovery, new_files=recovery_files)
            installed, _ = await stage_extension_install(
                extension_dir,
                update_plan,
                retire_names=frozenset({entry.file_name}),
                expected_retired_checksums={entry.file_name: ("sha512", entry.sha512)},
            )
        except (ExtensionRecoveryError, ExtensionOpsError) as exc:
            if recovery is not None:
                discard_extension_recovery(recovery)
            raise HTTPException(409, str(exc)) from exc
        except HTTPException:
            if recovery is not None:
                discard_extension_recovery(recovery)
            raise
        sha256 = next(
            (str(item["sha256"]) for item in installed if item["file_name"] == planned.file_name),
            None,
        )
        if sha256 is None:
            raise HTTPException(409, "The updated extension file was not installed.")
        batch_id, batch_warning = persist_reviewed_batch(
            extension_dir, [str(item["file_name"]) for item in installed]
        )
        origin_warning: str | None = None
        try:
            forget_origin(extension_dir, entry.file_name)
            record_catalog_files(extension_dir, "modrinth", update_plan)
        except OriginRegistryError as exc:
            origin_warning = str(exc)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="extension_update",
                result="success",
                safe_detail=(
                    f"Updated {entry.file_name} to {planned.file_name} "
                    f"(sha256 {sha256}); recovery {recovery_id}"
                ),
            )
        )
        try:
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            try:
                rollback_extension_update(
                    recovery_root=ctx.config.data_dir,
                    profile_id=profile.id,
                    recovery_id=recovery_id,
                    extension_directory=extension_dir,
                )
            except (ExtensionRecoveryError, ExtensionOpsError) as recovery_exc:
                raise HTTPException(
                    500,
                    "The extension files changed, but Blockstead could not save the "
                    "update record or fully restore the previous version. Leave the "
                    "server stopped and inspect its extension recovery folder: "
                    f"{recovery_exc}",
                ) from exc
            if batch_id is not None:
                try:
                    delete_reviewed_batch(extension_dir, batch_id)
                except SafeStartError:
                    pass
            try:
                for item in update_plan:
                    forget_origin(extension_dir, item.file_name)
                if previous_origin is not None:
                    record_existing_origin(
                        extension_dir,
                        entry.file_name,
                        previous_origin.model_dump(mode="json"),
                    )
            except OriginRegistryError:
                pass
            raise HTTPException(
                500,
                "Blockstead could not save the extension update record, so the "
                "previous extension version was restored.",
            ) from exc
        return {
            "file_name": planned.file_name,
            "replaced": entry.file_name,
            "version_number": planned.version_number,
            "dependencies_installed": [
                item["file_name"] for item in installed if item["file_name"] != planned.file_name
            ],
            "recovery_id": recovery_id,
            "rollback_detail": review.rollback_detail,
            "restart_required": True,
            "batch_id": batch_id,
            "warnings": [
                warning for warning in (origin_warning, batch_warning) if warning is not None
            ],
        }

    @router.get("/api/v1/profiles/{profile_id}/extensions/update-recoveries")
    def extension_update_recoveries(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        require_role(ctx.current(request, db)[0])
        profile, extension_dir = extension_context(profile_id, db)
        return {
            "recoveries": list_available_extension_recoveries(
                recovery_root=ctx.config.data_dir,
                profile_id=profile.id,
                extension_directory=extension_dir,
            )
        }

    @router.post("/api/v1/profiles/{profile_id}/extensions/update-recovery/{recovery_id}")
    def extension_update_rollback(
        profile_id: str,
        recovery_id: str,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir = extension_context(profile_id, db)
        try:
            recovery = rollback_extension_update(
                recovery_root=ctx.config.data_dir,
                profile_id=profile.id,
                recovery_id=recovery_id,
                extension_directory=extension_dir,
            )
        except (ExtensionRecoveryError, ExtensionOpsError) as exc:
            raise HTTPException(409, str(exc)) from exc
        old_name = str(recovery["old_file"])
        origin_warning: str | None = None
        try:
            raw_new_files = recovery.get("new_files")
            if isinstance(raw_new_files, list):
                for item in raw_new_files:
                    if isinstance(item, dict) and isinstance(item.get("file_name"), str):
                        forget_origin(extension_dir, item["file_name"])
            old_origin = recovery.get("old_origin")
            if isinstance(old_origin, dict):
                record_existing_origin(extension_dir, old_name, old_origin)
        except OriginRegistryError as exc:
            origin_warning = str(exc)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="extension_update",
                result="recovered",
                safe_detail=(
                    f"Restored {old_name} from extension recovery {recovery_id}; "
                    "world data was not changed"
                ),
            )
        )
        db.commit()
        return {
            "restored": old_name,
            "restart_required": True,
            "detail": (
                f"Restored {old_name}. Restart the server to load the recovered extension. "
                "World data was not rolled back."
            ),
            "warnings": [origin_warning] if origin_warning else [],
        }

    @router.post("/api/v1/profiles/{profile_id}/extensions/toggle-all")
    def extension_toggle_all(
        profile_id: str, payload: ToggleAllRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        _, extension_dir = extension_context(profile_id, db)
        moved, skipped = set_all_enabled(extension_dir, payload.enabled)
        state = "enabled" if payload.enabled else "disabled"
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="extension_toggle",
                result="success",
                safe_detail=f"Marked all extensions as {state} ({len(moved)} file(s) moved)",
            )
        )
        db.commit()
        return {
            "moved": moved,
            "skipped": skipped,
            "enabled": payload.enabled,
            "restart_required": True,
        }

    @router.delete("/api/v1/profiles/{profile_id}/extensions/{file_name}")
    def extension_remove(
        profile_id: str,
        file_name: str,
        request: Request,
        db: Db,
        disabled: bool = False,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        _, extension_dir = extension_context(profile_id, db)
        try:
            remove_extension(extension_dir, file_name, disabled)
        except ExtensionOpsError as exc:
            raise HTTPException(409, str(exc)) from exc
        try:
            forget_origin(extension_dir, file_name)
        except OriginRegistryError:
            pass
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="extension_remove",
                result="success",
                safe_detail=f"Removed {file_name}",
            )
        )
        db.commit()
        return {"file_name": file_name, "removed": True, "restart_required": True}

    @router.post("/api/v1/profiles/{profile_id}/extensions/upload", status_code=201)
    async def extension_upload(
        profile_id: str, file: UploadFile, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir = extension_context(profile_id, db)
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        try:
            target = place_upload(extension_dir, file.filename or "", content)
        except ExtensionOpsError as exc:
            raise HTTPException(400, str(exc)) from exc
        origin_warning: str | None = None
        try:
            record_local_files(extension_dir, [target.name])
        except OriginRegistryError as exc:
            origin_warning = str(exc)
        view = read_extensions(ctx.profile_directory(profile_id, db), profile.distribution)
        entry = next((item for item in view.entries if item.file_name == target.name), None)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="extension_upload",
                result="success",
                safe_detail=f"Uploaded {target.name} "
                f"(sha256 {entry.sha256 if entry else 'unknown'})",
            )
        )
        db.commit()
        return {
            "entry": entry.model_dump() if entry else None,
            "warnings": [
                *[warning.model_dump() for warning in view.warnings],
                *([{"code": "origin_record", "message": origin_warning}] if origin_warning else []),
            ],
            "restart_required": True,
        }

    @router.post(
        "/api/v1/profiles/{profile_id}/extensions/manual-import/review",
        status_code=201,
    )
    async def manual_import_review(
        profile_id: str,
        files: list[UploadFile],
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir = extension_context(profile_id, db)
        if not files or len(files) > MAX_IMPORT_FILES:
            raise HTTPException(422, f"Choose between 1 and {MAX_IMPORT_FILES} jar files.")
        cleanup_expired(extension_dir)
        review_id = secrets.token_hex(8)
        try:
            staging = create_manual_staging_directory(extension_dir, review_id)
        except ExtensionOpsError as exc:
            raise HTTPException(409, str(exc)) from exc
        total = 0
        staged_entries: list[ExtensionEntry] = []
        try:
            seen: set[str] = set()
            for upload in files:
                name = upload.filename or ""
                if name.casefold() in seen:
                    raise ExtensionOpsError(f"The selected files contain duplicate name {name}.")
                seen.add(name.casefold())
                content = await upload.read(MAX_UPLOAD_BYTES + 1)
                total += len(content)
                if total > MAX_UPLOAD_BYTES * 2:
                    raise ExtensionOpsError(
                        "The selected jar files are too large to review as one batch."
                    )
                path = stage_uploaded_jar(staging, name, content)
                staged_entries.append(inspect_extension_jar(path))

            native = (
                {"paper"}
                if profile.distribution == "paper"
                else {
                    profile.distribution,
                    *(["fabric"] if profile.distribution == "quilt" else []),
                }
            )
            installed_view = read_extensions(
                ctx.profile_directory(profile.id, db), profile.distribution
            )
            installed_ids = {
                item.identifier.casefold()
                for item in [*installed_view.entries, *installed_view.disabled_entries]
                if item.identifier
            }
            staged_ids = {item.identifier.casefold() for item in staged_entries if item.identifier}
            wrong_loader = [
                item.file_name
                for item in staged_entries
                if item.loaders and not (set(item.loaders) & native)
            ]
            client_only = [
                item.file_name for item in staged_entries if item.environment == "client"
            ]
            unknown = [
                item.file_name for item in staged_entries if not item.loaders or not item.identifier
            ]
            missing = sorted(
                {
                    dependency
                    for item in staged_entries
                    for dependency in item.dependencies
                    if dependency.casefold() not in installed_ids | staged_ids
                },
                key=str.casefold,
            )
            known_versions: dict[str, str] = {}
            for item in [*installed_view.entries, *installed_view.disabled_entries]:
                if item.identifier and item.version:
                    known_versions.setdefault(item.identifier.casefold(), item.version)
            for item in staged_entries:
                if item.identifier and item.version:
                    known_versions.setdefault(item.identifier.casefold(), item.version)
            version_mismatches = sorted(
                {
                    f"{dependency_id} needs {constraint} but "
                    f"{known_versions[dependency_id.casefold()]} is present"
                    for item in staged_entries
                    for dependency_id, constraint in item.dependency_constraints.items()
                    if dependency_id.casefold() in known_versions
                    and dependency_version_satisfied(
                        item.kind, known_versions[dependency_id.casefold()], constraint
                    )
                    is False
                }
            )
            conflicts = sorted(
                item.file_name
                for item in staged_entries
                if (extension_dir / item.file_name).exists()
                or (disabled_directory(extension_dir) / item.file_name).exists()
            )
            blockers: list[str] = []
            if wrong_loader:
                blockers.append(
                    f"These files target a different loader: {', '.join(wrong_loader)}."
                )
            if client_only:
                blockers.append(f"These files are client-only: {', '.join(client_only)}.")
            if conflicts:
                blockers.append(
                    f"Files with these names are already installed: {', '.join(conflicts)}."
                )
            if missing:
                blockers.append(
                    "Add these required dependencies to this batch or install them from "
                    f"the catalog first: {', '.join(missing)}."
                )
            if version_mismatches:
                blockers.append(
                    "These dependency versions do not satisfy what was declared: "
                    f"{'; '.join(version_mismatches)}."
                )
            manifest = {
                "created_at": time.time(),
                "review_id": review_id,
                "profile_id": profile.id,
                "distribution": profile.distribution,
                "destination": extension_dir.name,
                "files": [entry.model_dump() for entry in staged_entries],
                "unknown_files": unknown,
            }
            save_manifest(staging, manifest)
        except (ExtensionOpsError, OSError, ValueError) as exc:
            shutil.rmtree(staging, ignore_errors=True)
            if isinstance(exc, ExtensionOpsError):
                raise HTTPException(400, str(exc)) from exc
            raise HTTPException(409, "The manual import review could not be prepared.") from exc
        return {
            **manifest,
            "blockers": blockers,
            "missing_dependencies": missing,
            "dependency_version_mismatches": version_mismatches,
            "requires_acknowledgement": bool(unknown),
            "expires_in_seconds": 60 * 60,
        }

    @router.post(
        "/api/v1/profiles/{profile_id}/extensions/manual-import/apply",
        status_code=201,
    )
    def manual_import_apply(
        profile_id: str,
        payload: ManualImportApplyRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir = extension_context(profile_id, db)
        staging = extension_dir / f".blockstead-manual-{payload.review_id}"
        try:
            manifest = load_manifest(staging)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if (
            manifest.get("review_id") != payload.review_id
            or manifest.get("profile_id") != profile.id
            or manifest.get("distribution") != profile.distribution
        ):
            raise HTTPException(409, "That manual import review belongs to another loadout.")
        raw_files = manifest.get("files")
        if not isinstance(raw_files, list) or not raw_files:
            raise HTTPException(409, "That manual import review contains no files.")
        reviewed = {
            str(item.get("file_name")): item
            for item in raw_files
            if isinstance(item, dict) and isinstance(item.get("file_name"), str)
        }
        entries = [inspect_extension_jar(staging / name) for name in reviewed]
        if len(entries) != len(raw_files) or any(
            entry.sha256 != reviewed[entry.file_name].get("sha256") for entry in entries
        ):
            raise HTTPException(409, "A staged jar changed after review. Choose the files again.")

        native = (
            {"paper"}
            if profile.distribution == "paper"
            else {
                profile.distribution,
                *(["fabric"] if profile.distribution == "quilt" else []),
            }
        )
        installed = read_extensions(ctx.profile_directory(profile.id, db), profile.distribution)
        installed_ids = {
            item.identifier.casefold()
            for item in [*installed.entries, *installed.disabled_entries]
            if item.identifier
        }
        staged_ids = {item.identifier.casefold() for item in entries if item.identifier}
        blockers: list[str] = []
        if any(item.loaders and not (set(item.loaders) & native) for item in entries):
            blockers.append("One or more reviewed files target a different loader.")
        if any(item.environment == "client" for item in entries):
            blockers.append("One or more reviewed files are client-only.")
        if any(
            (extension_dir / item.file_name).exists()
            or (disabled_directory(extension_dir) / item.file_name).exists()
            for item in entries
        ):
            blockers.append("A reviewed file name is already installed.")
        missing = {
            dependency
            for item in entries
            for dependency in item.dependencies
            if dependency.casefold() not in installed_ids | staged_ids
        }
        if missing:
            blockers.append(
                "Required dependencies are still missing: "
                + ", ".join(sorted(missing, key=str.casefold))
                + "."
            )
        known_versions: dict[str, str] = {}
        for item in [*installed.entries, *installed.disabled_entries, *entries]:
            if item.identifier and item.version:
                known_versions.setdefault(item.identifier.casefold(), item.version)
        version_mismatches = sorted(
            {
                f"{dependency_id} needs {constraint} but "
                f"{known_versions[dependency_id.casefold()]} is present"
                for item in entries
                for dependency_id, constraint in item.dependency_constraints.items()
                if dependency_id.casefold() in known_versions
                and dependency_version_satisfied(
                    item.kind, known_versions[dependency_id.casefold()], constraint
                )
                is False
            }
        )
        if version_mismatches:
            blockers.append(
                "These dependency versions do not satisfy what was declared: "
                + "; ".join(version_mismatches)
                + "."
            )
        unknown = [item for item in entries if not item.loaders or not item.identifier]
        if unknown and not payload.acknowledge_unknown:
            raise HTTPException(
                422,
                "Acknowledge that Blockstead could not verify the compatibility or origin "
                "of every selected jar.",
            )
        if blockers:
            raise HTTPException(409, blockers[0])
        try:
            promote_staged_files(extension_dir, staging, [entry.file_name for entry in entries])
        except ExtensionOpsError as exc:
            raise HTTPException(409, str(exc)) from exc
        warnings: list[str] = []
        try:
            record_local_files(extension_dir, [entry.file_name for entry in entries])
        except OriginRegistryError as exc:
            warnings.append(str(exc))
        batch_id, batch_warning = persist_reviewed_batch(
            extension_dir,
            [entry.file_name for entry in entries],
            review_id=payload.review_id,
        )
        if batch_warning:
            warnings.append(
                "The files were installed, but private batch validation is unavailable: "
                f"{batch_warning}"
            )
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="extension_upload",
                result="success",
                safe_detail=(
                    "Installed reviewed local files: "
                    + ", ".join(
                        f"{entry.file_name} (sha256 {entry.sha256 or 'unknown'})"
                        for entry in entries
                    )
                ),
            )
        )
        db.commit()
        return {
            "installed": [entry.model_dump() for entry in entries],
            "destination": extension_dir.name,
            "restart_required": True,
            "source_verified": False,
            "batch_id": batch_id,
            "warnings": warnings,
        }

    @router.delete(
        "/api/v1/profiles/{profile_id}/extensions/manual-import/{review_id}",
        status_code=204,
    )
    def manual_import_cancel(profile_id: str, review_id: str, request: Request, db: Db) -> None:
        ctx.mutation(request, db)
        _, extension_dir = extension_context(profile_id, db)
        if not re.fullmatch(r"[0-9a-f]{16}", review_id):
            raise HTTPException(404, "That manual import review was not found.")
        shutil.rmtree(extension_dir / f".blockstead-manual-{review_id}", ignore_errors=True)

    @router.post("/api/v1/profiles/{profile_id}/loadout/test-start")
    async def loadout_test_start(
        profile_id: str,
        payload: SafeTestStartRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        profile, extension_dir = extension_context(profile_id, db)
        directory = ctx.profile_directory(profile_id, db)
        cleanup_validation_workspaces(directory)
        cleanup_reviewed_batches(extension_dir)
        run_id = secrets.token_hex(8)
        reviewed_batch = None
        ignored_batches = 0
        if payload.recent_batch_ids and payload.retry_of is None:
            ignored_batches = max(0, len(payload.recent_batch_ids) - 1)
            try:
                reviewed_batch = load_reviewed_batch(extension_dir, payload.recent_batch_ids[-1])
            except SafeStartError as exc:
                raise HTTPException(409, str(exc)) from exc
        try:
            if profile.is_fixture:
                arguments = (
                    sys.executable,
                    str(Path(app_mod.__file__).with_name("fake_server.py")),
                    "--mode",
                    "normal",
                )
                java_executable = sys.executable
            else:
                required = app_mod.required_java_major(profile.minecraft_version)
                runtime = find_java(required, app_mod.discover_java_runtimes())
                if runtime is None:
                    needed = f"Java {required} or newer" if required else "a Java runtime"
                    raise SafeStartError(f"Private validation needs {needed}, but none was found.")
                arguments = None
                java_executable = runtime.path
            plan = plan_safe_test_start(
                profile_id=profile.id,
                distribution=profile.distribution,
                server_directory=directory,
                process_state=ctx.manager.state,
                java_executable=java_executable,
                reviewed_batch=reviewed_batch,
                arguments=arguments,
                validation_id=run_id,
            )
            result = await run_safe_test_start(ctx.manager, plan)
        except SafeStartError as exc:
            raise HTTPException(409, str(exc)) from exc

        if reviewed_batch is not None and (
            result.status == "passed" or result.quarantine.succeeded
        ):
            try:
                delete_reviewed_batch(extension_dir, reviewed_batch.review_id)
            except SafeStartError:
                pass
        quarantined = [
            {
                "file_name": file_name,
                "reason": result.quarantine.detail
                or "Disabled after the private startup test failed.",
            }
            for file_name in result.quarantine.files
        ]
        warnings = list(result.warnings)
        if ignored_batches:
            warnings.append(
                "Only the most recent reviewed install batch was eligible for automatic quarantine."
            )
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="loadout_validation",
                result="success" if result.status == "passed" else "failed",
                safe_detail=(
                    f"Private loadout validation {result.status}; "
                    f"{len(quarantined)} file(s) quarantined"
                ),
            )
        )
        db.commit()
        return {
            "run_id": run_id,
            "status": result.status,
            "summary": result.detail,
            "failure_kind": result.failure_kind,
            "log_tail": [item.line for item in result.evidence],
            "log_lines_truncated": result.evidence_truncated,
            "quarantined": quarantined,
            "retry_allowed": result.status == "failed" and bool(quarantined),
            "warnings": warnings,
            "duration_ms": result.duration_ms,
            "live_world_untouched": True,
            "validation_workspace_removed": result.validation_workspace_removed,
        }

    def loadout_view(
        profile_id: str, db: Session
    ) -> tuple[Profile, Path, ExtensionsView, OriginMap]:
        profile, extension_dir = extension_context(profile_id, db)
        view = read_extensions(ctx.profile_directory(profile_id, db), profile.distribution)
        try:
            origins = load_origin_map(extension_dir)
        except OriginRegistryError:
            origins = {}
        return profile, extension_dir, view, origins

    @router.get("/api/v1/profiles/{profile_id}/loadout/lockfile")
    def loadout_lockfile(profile_id: str, request: Request, db: Db) -> Response:
        ctx.current(request, db)
        profile, _, view, origins = loadout_view(profile_id, db)
        if not profile.minecraft_version:
            raise HTTPException(409, "This profile has no recognized Minecraft version.")
        lockfile = build_loadout_lockfile(
            view,
            minecraft_version=profile.minecraft_version,
            distribution=profile.distribution,
            loader_version=profile.loader_version,
            generated_at=datetime.now(UTC),
            origins=origins,
        )
        return Response(
            content=serialize_loadout_lockfile(lockfile),
            media_type="application/json",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="blockstead-loadout-{profile.id}.lock.json"'
                )
            },
        )

    @router.post("/api/v1/profiles/{profile_id}/loadout/lockfile/review")
    async def loadout_lockfile_review(
        profile_id: str,
        file: UploadFile,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        profile, _, view, origins = loadout_view(profile_id, db)
        if not profile.minecraft_version:
            raise HTTPException(409, "This profile has no recognized Minecraft version.")
        content = await file.read(MAX_LOCKFILE_BYTES + 1)
        review = review_loadout_lockfile(
            content,
            view,
            minecraft_version=profile.minecraft_version,
            distribution=profile.distribution,
            loader_version=profile.loader_version,
            origins=origins,
        )
        action_by_code = {
            "missing_extension": "install",
            "extra_extension": "remove",
            "extension_checksum_mismatch": "update",
            "extension_state_mismatch": "keep",
            "extension_metadata_mismatch": "keep",
            "file_name_mismatch": "keep",
        }
        changes = [
            {
                "file_name": mismatch.file_name or "Server setup",
                "action": action_by_code.get(mismatch.code, "unavailable"),
                "detail": mismatch.message,
            }
            for mismatch in review.mismatches
        ]
        expected = review.lockfile
        manual_requirements = (
            [
                item.file_name
                for item in [*expected.installed, *expected.disabled]
                if item.origin.source in {"unknown", "manual", "local"}
            ]
            if expected
            else []
        )
        return {
            "review_id": secrets.token_hex(8),
            "minecraft_version": (
                expected.minecraft_version if expected else profile.minecraft_version
            ),
            "distribution": expected.distribution if expected else profile.distribution,
            "loader_version": expected.loader_version if expected else profile.loader_version,
            "changes": changes,
            "exclusions": [],
            "manual_requirements": manual_requirements,
            "warnings": ["This comparison is review-only. Blockstead did not change this loadout."],
            "blockers": review.blockers,
            "expires_in_seconds": 15 * 60,
            "compatible": review.compatible,
            "mutation_performed": False,
        }

    def build_player_pack_export(profile_id: str, db: Session) -> PlayerPackExportResult:
        profile, _, view, origins = loadout_view(profile_id, db)
        if profile.distribution == "paper":
            raise HTTPException(
                409,
                "Paper plugins run on the server and do not belong in a player mod pack.",
            )
        if not profile.minecraft_version:
            raise HTTPException(409, "This profile has no recognized Minecraft version.")
        try:
            return build_player_mrpack(
                view,
                minecraft_version=profile.minecraft_version,
                distribution=profile.distribution,
                loader_version=profile.loader_version,
                pack_name=f"{profile.name} player pack",
                version_id=f"minecraft-{profile.minecraft_version}",
                summary=f"Client loadout exported from Blockstead profile {profile.name}.",
                generated_at=datetime.now(UTC),
                origins=origins,
            )
        except PlayerPackExportError as exc:
            raise HTTPException(409, str(exc)) from exc

    def player_pack_review_id(exported: PlayerPackExportResult) -> str:
        summary = exported.summary.model_dump(mode="json")
        summary.pop("generated_at", None)
        evidence = {"index": exported.index, "summary": summary}
        return hashlib.sha256(
            json_dumps_canonical(evidence).encode()
        ).hexdigest()[:16]

    @router.get("/api/v1/profiles/{profile_id}/loadout/player-pack/review")
    def loadout_player_pack_review(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        exported = build_player_pack_export(profile_id, db)
        return {
            "review_id": player_pack_review_id(exported),
            "dependencies": exported.index["dependencies"],
            **exported.summary.model_dump(mode="json"),
        }

    @router.get("/api/v1/profiles/{profile_id}/loadout/player-pack")
    def loadout_player_pack(
        profile_id: str,
        request: Request,
        db: Db,
        review_id: str | None = None,
    ) -> Response:
        ctx.current(request, db)
        if review_id is not None and not re.fullmatch(r"[0-9a-f]{16}", review_id):
            raise HTTPException(422, "That player-pack review id is invalid.")
        exported = build_player_pack_export(profile_id, db)
        current_review = player_pack_review_id(exported)
        if review_id is not None and review_id != current_review:
            raise HTTPException(
                409,
                "This loadout changed after the player-pack review. Review the pack again.",
            )
        return Response(
            content=exported.archive,
            media_type="application/x-modrinth-modpack+zip",
            headers={
                "Content-Disposition": (f'attachment; filename="{exported.summary.file_name}"'),
                "X-Blockstead-Included": str(len(exported.summary.included)),
                "X-Blockstead-Manual": str(len(exported.summary.manual_requirements)),
                "X-Blockstead-Excluded": str(len(exported.summary.excluded)),
            },
        )

    @router.get("/api/v1/profiles/{profile_id}/configs")
    def profile_configs(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile, _ = extension_context(profile_id, db)
        files = list_mod_configs(ctx.profile_directory(profile_id, db))
        return {
            "distribution": profile.distribution,
            "directory": "config",
            "files": [entry.model_dump() for entry in files],
        }

    @router.get("/api/v1/profiles/{profile_id}/configs/file")
    def profile_config_file(
        profile_id: str, path: str, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.current(request, db)
        extension_context(profile_id, db)
        try:
            return read_mod_config(ctx.profile_directory(profile_id, db), path).model_dump()
        except (ModConfigError, OSError) as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.put("/api/v1/profiles/{profile_id}/configs/file")
    def update_profile_config(
        profile_id: str,
        payload: ModConfigUpdateRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        ctx.require_server_stopped()
        extension_context(profile_id, db)
        try:
            document = write_mod_config(
                ctx.profile_directory(profile_id, db),
                payload.path,
                payload.revision,
                payload.content,
            )
        except ModConfigError as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="mod_config_update",
                result="success",
                safe_detail=f"Updated loader configuration {payload.path}",
            )
        )
        db.commit()
        return {**document.model_dump(), "restart_required": True}

    @router.get("/api/v1/modpacks/search")
    async def modpack_search(query: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        if not query.strip() or len(query) > 100:
            raise HTTPException(422, "Enter a search of at most 100 characters.")
        try:
            projects = await search_modpacks(ctx.http_client, query.strip())
        except ModrinthError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"projects": [project.model_dump() for project in projects]}

    def record_modpack_profile(
        admin_id: str,
        db: Session,
        name: str,
        result_directory: str,
        distribution: str,
        version: str,
        loader_version: str | None,
    ) -> Profile:
        profile = Profile(
            name=name.strip(),
            server_directory=result_directory,
            distribution=distribution,
            minecraft_version=version,
            loader_version=loader_version,
            is_fixture=False,
        )
        db.add(profile)
        db.flush()
        db.add(
            AuditEvent(
                admin_id=admin_id,
                profile_id=profile.id,
                category="modpack_install",
                result="success",
                safe_detail=f"Imported modpack into {result_directory}",
            )
        )
        db.commit()
        ctx.events.publish("profiles_changed", {})
        return profile

    @router.post("/api/v1/modpacks/install", status_code=201)
    async def modpack_install(
        payload: ModpackInstallRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        try:
            data = await app_mod.fetch_mrpack(
                ctx.http_client, payload.project_id, payload.version_id
            )
            result = await app_mod.install_modpack(
                ctx.http_client, ctx.config.server_root, payload.directory_name, data
            )
        except (ModpackError, ModrinthError, ProvisionError) as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "The new server folder could not be created.") from exc
        profile = record_modpack_profile(
            admin.id,
            db,
            payload.name,
            result.directory,
            result.distribution,
            result.minecraft_version,
            result.loader_version,
        )
        return {
            "id": profile.id,
            "name": profile.name,
            **result.model_dump(),
            "eula_accepted": False,
        }

    @router.post("/api/v1/modpacks/upload", status_code=201)
    async def modpack_upload(
        request: Request,
        db: Db,
        file: UploadFile,
        name: str = Form(min_length=1, max_length=80),
        directory_name: str = Form(min_length=1, max_length=64),
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        data = await file.read(MAX_MRPACK_BYTES + 1)
        try:
            result = await app_mod.install_modpack(
                ctx.http_client, ctx.config.server_root, directory_name, data
            )
        except (ModpackError, ModrinthError, ProvisionError) as exc:
            raise HTTPException(400, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(409, "The new server folder could not be created.") from exc
        profile = record_modpack_profile(
            admin.id,
            db,
            name,
            result.directory,
            result.distribution,
            result.minecraft_version,
            result.loader_version,
        )
        return {
            "id": profile.id,
            "name": profile.name,
            **result.model_dump(),
            "eula_accepted": False,
        }

    @router.get("/api/v1/profiles/{profile_id}/prerequisites")
    def profile_prerequisites(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = ctx.profile_directory(profile_id, db)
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
                launch_problem = "The distribution of this server folder was not recognized."
            else:
                try:
                    launch_arguments(profile.distribution, directory)
                except LaunchPlanError as exc:
                    launch_problem = str(exc)
        extension = info.extension_directory
        return {
            "distribution": profile.distribution,
            "label": info.label,
            "minecraft_version": profile.minecraft_version,
            "is_fixture": profile.is_fixture,
            "eula_accepted": profile.is_fixture or ctx.eula_accepted(directory),
            "required_java_major": required,
            "java_runtimes": [runtime.model_dump() for runtime in runtimes],
            "selected_java": selected.model_dump() if selected else None,
            "java_satisfied": profile.is_fixture or selected is not None,
            "launch_files_ready": launch_problem is None,
            "launch_problem": launch_problem,
            "extension_directory": extension,
            "extension_directory_present": bool(extension)
            and (directory / str(extension)).is_dir(),
        }

    return router


def json_dumps_canonical(value: object) -> str:
    import json

    return json.dumps(value, sort_keys=True, separators=(",", ":"))
