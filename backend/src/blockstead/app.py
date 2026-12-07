import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import httpx
import psutil
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Scope

from . import __version__, curseforge, hangar, modrinth, updates
from .activity import preferences_for
from .app_context import (
    RESTART_PENDING_CATEGORIES,
    AppContext,
    ReviewedCleanupPlan,
    discord_event_time,
    discord_json_list,
    discord_snowflake,
)
from .backups import (
    RestoreError,
)
from .backups import create_backup_archive as create_backup_archive
from .backups import mirror_backup_archive as mirror_backup_archive
from .backups import perform_recovery_drill as perform_recovery_drill
from .backups import perform_restore as perform_restore
from .backups import plan_restore as plan_restore
from .backups import verify_backup_archive as verify_backup_archive
from .config import Settings
from .db import Base, create_session_factory
from .diagnostics import attach_logging, build_report
from .diagnostics import redact as redact
from .discord_bot import (
    DiscordConfigurationError,
    DiscordInteraction,
    DiscordReply,
    validate_application_id,
)
from .discord_relay import (
    RelayClient,
    RelayConnector,
    RelayError,
    ensure_relay_identity,
    relay_configuration,
)
from .discord_relay import persist_relay_identity as persist_relay_identity
from .distributions import (
    DISTRIBUTIONS,
    LaunchPlanError,
    launch_arguments,
)
from .distributions import required_java_major as required_java_major
from .events import EventBroker
from .extension_origins import OriginRegistryError, load_origin_map
from .extensions import ExtensionsView, read_extensions
from .host_fs import remove_readonly as remove_readonly
from .host_fs import rmtree as host_rmtree
from .import_scan import canonical_child, directory_overlap
from .import_scan import scan_server as scan_server
from .java_runtime import discover_java_runtimes as discover_java_runtimes
from .java_runtime import find_java
from .loader_migration import copy_worlds as copy_worlds
from .maintenance import BackupPoint
from .models import (
    Administrator,
    AppSecret,
    AuditEvent,
    AutomationRun,
    BackupRecord,
    DiscordCommandAudit,
    DiscordConnection,
    DiscordPairing,
    LoginSession,
    MetricSample,
    NotificationDelivery,
    NotificationIntegration,
    PerformanceSample,
    Profile,
)
from .modpacks import fetch_mrpack as fetch_mrpack
from .modpacks import install_modpack as install_modpack
from .modrinth import plan_install as plan_install
from .notification_integrations import (
    ALERT_KINDS,
    WebhookValidationError,
    safe_payload,
    send_discord,
    serialize_payload,
)
from .notification_integrations import validate_webhook_url as validate_webhook_url
from .overview import (
    PublicIpDiscovery,
    join_details,
    minecraft_status_probe,
    read_properties,
    world_size,
)
from .paper_builds import list_paper_builds as list_paper_builds
from .performance import (
    PERFORMANCE_SAMPLING_PERIOD_SECONDS,
    PERFORMANCE_SOURCE,
    MsptValues,
    TpsValues,
    parse_paper_performance,
    performance_capable,
)
from .player_sessions import (
    JOIN_PATTERN,
    LEAVE_PATTERN,
    record_log_line,
)
from .process import (
    GRACEFUL_STOP_TIMEOUT,
    SHUTDOWN_STOP_TIMEOUT,
    LogEvent,
    ProcessManager,
    ProcessState,
)
from .process import InvalidTransition as InvalidTransition
from .provisioning import USER_AGENT
from .provisioning import download_verified_file as download_verified_file
from .provisioning import list_fabric_stable_loaders as list_fabric_stable_loaders
from .provisioning import list_versions as list_versions
from .provisioning import provision_profile as provision_profile
from .provisioning import resolve_plan as resolve_plan
from .safe_start import (
    SafeStartError,
    cleanup_reviewed_batches,
    cleanup_validation_workspaces,
)
from .scheduler import Scheduler
from .security import (
    LoginLimiter,
    authenticate_request,
    digest,
    require_mutation_security,
    require_role,
)
from .validation import FieldError, FieldValidationError, field_errors_from_request_validation

log = logging.getLogger("blockstead.api")

# Re-exported module callables preserved here so routes call them through `blockstead.app`
# and tests can `monkeypatch.setattr("blockstead.app.<name>", ...)` transparently.
curseforge_search = curseforge.search
hangar_plan_install = hangar.plan_install
hangar_search = hangar.search
modrinth_check_updates = modrinth.check_updates
modrinth_categories = modrinth.list_categories
modrinth_versions = modrinth.list_project_versions
modrinth_search = modrinth.search


def _file_sha256(path: Path) -> str:
    """Hash one managed launch artifact without loading it all into memory."""

    digest_hash = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest_hash.update(chunk)
    return digest_hash.hexdigest()


def error(
    status_code: int,
    code: str,
    message: str,
    recovery: str | None = None,
    fields: list[FieldError] | None = None,
) -> JSONResponse:
    body: dict[str, object] = {"error": {"code": code, "message": message}}
    if recovery:
        body["error"]["recovery"] = recovery  # type: ignore[index]
    if fields:
        body["error"]["fields"] = [  # type: ignore[index]
            field.model_dump(mode="json") for field in fields
        ]
    return JSONResponse(status_code=status_code, content=body)


def resolve_static_dir(configured: Path | None = None) -> Path | None:
    """Locate the built dashboard in both the source checkout and an installed release."""
    candidates = [] if configured is None else [configured]
    candidates += [
        Path(__file__).parents[3] / "frontend" / "dist",
        Path.cwd() / "frontend" / "dist",
    ]
    return next((path for path in candidates if path.is_dir()), None)


async def cleanup_partial_profile_directory(target: Path) -> bool:
    """Best-effort remove a partially-provisioned profile folder after a failed migration."""
    try:
        await asyncio.to_thread(host_rmtree, target)
    except OSError:
        pass
    return not target.exists()


class SpaStaticFiles(StaticFiles):
    """Serve the built frontend, letting the browser router own unknown page paths."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            unknown_page = (
                exc.status_code == 404
                and not path.startswith("api")
                and scope.get("method") in {"GET", "HEAD"}
            )
            if not unknown_page:
                raise
            return await super().get_response("index.html", scope)


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()
    config.prepare()

    def display_roots() -> tuple[tuple[Path, str | None], tuple[Path, str | None]]:
        return (
            (config.server_root, config.host_server_root_display),
            (config.data_dir, config.host_data_dir_display),
        )

    diagnostics = attach_logging(config.data_dir)
    factory = create_session_factory(config.data_dir / "blockstead.db")
    manager = ProcessManager()
    events = EventBroker()
    limiter = LoginLimiter()
    psutil.cpu_percent(interval=None)  # prime so later non-blocking samples are meaningful

    http_client = httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(30.0),
        follow_redirects=True,
    )
    public_ip_discovery = PublicIpDiscovery(http_client)

    metrics_task: asyncio.Task[None] | None = None
    update_task: asyncio.Task[None] | None = None
    player_session_task: asyncio.Task[None] | None = None
    notification_task: asyncio.Task[None] | None = None
    discord_status_task: asyncio.Task[None] | None = None
    discord_heartbeat_task: asyncio.Task[None] | None = None
    relay_connector: RelayConnector | None = None
    relay_client: RelayClient | None = None
    relay_environment_managed = bool(
        config.discord_relay_installation_id and config.discord_relay_connector_secret
    )
    relay_identity = ensure_relay_identity(
        config.data_dir,
        config.discord_relay_installation_id,
        config.discord_relay_connector_secret,
    )
    config.discord_relay_installation_id = relay_identity.installation_id
    config.discord_relay_connector_secret = relay_identity.connector_secret
    update_wakeup = asyncio.Event()
    update_lock = asyncio.Lock()
    performance_lock = asyncio.Lock()
    discord_pairing_lock = asyncio.Lock()
    discord_refresh_times: dict[str, float] = {}
    relay_wakeup = asyncio.Event()
    relay_pending_status: set[tuple[str, str]] = set()

    def record_player_session_line(profile_id: str, line: str) -> None:
        with factory() as db:
            record_log_line(db, profile_id, line, datetime.now(timezone.utc))  # noqa: UP017
            db.commit()

    async def track_player_sessions(event: LogEvent) -> None:
        if event.profile_id is None:
            return
        if not (JOIN_PATTERN.search(event.line) or LEAVE_PATTERN.search(event.line)):
            return
        try:
            await asyncio.to_thread(record_player_session_line, event.profile_id, event.line)
        except Exception:
            log.exception("Could not record a player session for profile %s", event.profile_id)

    def queue_alerts(admin_id: str, alerts: list[dict[str, object]], db: Session) -> None:
        integrations = db.scalars(
            select(NotificationIntegration).where(
                NotificationIntegration.admin_id == admin_id,
                NotificationIntegration.enabled.is_(True),
            )
        ).all()
        for alert in alerts:
            if str(alert.get("kind")) not in ALERT_KINDS:
                continue
            alert_id = str(alert.get("id"))
            payload = safe_payload(alert)
            for integration in integrations:
                exists = db.scalar(
                    select(NotificationDelivery.id).where(
                        NotificationDelivery.integration_id == integration.id,
                        NotificationDelivery.alert_id == alert_id,
                    )
                )
                if exists is None:
                    db.add(
                        NotificationDelivery(
                            integration_id=integration.id,
                            alert_id=alert_id,
                            payload=serialize_payload(payload),
                            detail="Delivery is queued.",
                        )
                    )

    def queue_background_alerts(db: Session) -> None:
        """Materialize persisted local alert categories even when no browser is open."""
        admin_ids = set(
            db.scalars(
                select(NotificationIntegration.admin_id).where(
                    NotificationIntegration.enabled.is_(True)
                )
            ).all()
        )
        if not admin_ids:
            return
        failed_backups = db.scalars(
            select(BackupRecord)
            .where(BackupRecord.status == "failed")
            .order_by(BackupRecord.created_at.desc())
            .limit(10)
        ).all()
        failed_automations = db.scalars(
            select(AutomationRun)
            .where(AutomationRun.status == "failed")
            .order_by(AutomationRun.started_at.desc())
            .limit(10)
        ).all()
        disk = psutil.disk_usage(str(config.data_dir))
        snapshot = manager.snapshot()
        update = update_status().get("last_result")
        for admin_id in admin_ids:
            prefs = preferences_for(db, admin_id, persist=False)
            alerts: list[dict[str, object]] = []
            if prefs.failed_backups:
                alerts.extend(
                    {
                        "id": f"failed-backup-{record.id}",
                        "kind": "failed_backup",
                        "title": "A world backup failed",
                        "detail": record.result,
                        "severity": "danger",
                        "created_at": (record.completed_at or record.created_at).isoformat(),
                        "recovery_to": f"/servers/{record.profile_id}/backups",
                    }
                    for record in failed_backups
                )
            if prefs.failed_automations:
                alerts.extend(
                    {
                        "id": f"failed-automation-{run.id}",
                        "kind": "failed_automation",
                        "title": "A server automation failed",
                        "detail": run.detail,
                        "severity": "danger",
                        "created_at": run.started_at.isoformat(),
                        "recovery_to": f"/servers/{run.profile_id}/schedule",
                    }
                    for run in failed_automations
                )
            if prefs.low_disk_space and disk.percent >= 90:
                alerts.append(
                    {
                        "id": "low-disk-space",
                        "kind": "low_disk_space",
                        "title": "Disk space is running low",
                        "detail": f"The Blockstead data disk is {disk.percent:.0f}% full.",
                        "severity": "danger" if disk.percent >= 95 else "warning",
                        "created_at": datetime.now(UTC).isoformat(),
                        "recovery_to": "/activity",
                    }
                )
            if (
                prefs.server_crashes
                and snapshot["state"] == "CRASHED"
                and manager.state_changed_at is not None
            ):
                alerts.append(
                    {
                        "id": f"current-server-crash-{manager.state_changed_at.isoformat()}",
                        "kind": "server_crash",
                        "title": "The Minecraft server crashed",
                        "detail": snapshot["reason"],
                        "severity": "danger",
                        "created_at": manager.state_changed_at.isoformat(),
                        "recovery_to": "/activity",
                    }
                )
            if (
                prefs.completed_updates
                and isinstance(update, dict)
                and update.get("state") == "succeeded"
            ):
                alerts.append(
                    {
                        "id": f"completed-update-{update.get('commit') or update.get('at')}",
                        "kind": "completed_update",
                        "title": "Blockstead finished updating",
                        "detail": str(update.get("detail") or "The update completed successfully."),
                        "severity": "success",
                        "created_at": str(update.get("at") or datetime.now(UTC).isoformat()),
                        "recovery_to": "/activity",
                    }
                )
            queue_alerts(admin_id, alerts, db)

    async def notification_loop() -> None:
        """Resume queued Discord deliveries without blocking dashboard requests."""
        while True:
            try:
                now = datetime.now(timezone.utc)  # noqa: UP017
                with factory() as db:
                    queue_background_alerts(db)
                    db.commit()
                    deliveries = db.scalars(
                        select(NotificationDelivery)
                        .where(
                            NotificationDelivery.status == "pending",
                            (NotificationDelivery.next_attempt_at.is_(None))
                            | (NotificationDelivery.next_attempt_at <= now),
                        )
                        .order_by(NotificationDelivery.created_at)
                        .limit(10)
                    ).all()
                    for delivery in deliveries:
                        integration = db.get(NotificationIntegration, delivery.integration_id)
                        secret = db.get(AppSecret, integration.secret_key) if integration else None
                        if integration is None or not integration.enabled or secret is None:
                            delivery.status = "failed"
                            delivery.detail = (
                                "The notification integration is disabled or unavailable."
                            )
                            db.commit()
                            continue
                        delivery.attempts += 1
                        db.commit()
                        try:
                            status_code, detail = await send_discord(
                                validate_webhook_url(secret.value),
                                json.loads(delivery.payload),
                            )
                        except (
                            WebhookValidationError,
                            OSError,
                            httpx.HTTPError,
                            json.JSONDecodeError,
                        ) as exc:
                            status_code, detail = (
                                0,
                                (
                                    "The Discord delivery could not be sent safely."
                                    if isinstance(exc, WebhookValidationError)
                                    else "The Discord delivery failed before it was accepted."
                                ),
                            )
                        delivery.response_status = status_code or None
                        delivery.detail = detail
                        if 200 <= status_code < 300:
                            delivery.status = "delivered"
                            delivery.delivered_at = datetime.now(timezone.utc)  # noqa: UP017
                            delivery.next_attempt_at = None
                        elif delivery.attempts >= 3 or status_code not in {
                            0,
                            429,
                            500,
                            502,
                            503,
                            504,
                        }:
                            delivery.status = "failed"
                            delivery.next_attempt_at = None
                        else:
                            delivery.status = "pending"
                            delivery.next_attempt_at = datetime.now(UTC) + timedelta(
                                seconds=5 * (2 ** (delivery.attempts - 1))
                            )
                        db.commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not process queued notification deliveries")
            await asyncio.sleep(2)

    def discord_state(snapshot: Mapping[str, object], active: bool) -> str:
        if not active:
            return "stopped"
        state = str(snapshot.get("state", "STOPPED"))
        return state.removeprefix("ProcessState.").lower()

    async def discord_profile_status(
        profile: Profile,
        *,
        include_address: bool = False,
        force_public_probe: bool = False,
    ) -> dict[str, object]:
        try:
            directory = canonical_child(Path(profile.server_directory), config.server_root)
        except (OSError, ValueError):
            return {
                "profile_name": profile.name,
                "state": "unavailable",
                "online": False,
                "players": {"online": None, "max": None, "available": False},
                "status_detail": "Blockstead could not safely resolve this profile folder.",
                "public": {"state": "unavailable", "detail": "No address is being shown."},
            }
        properties = read_properties(directory)
        active = app.state.active_profile_id == profile.id
        state = discord_state(manager.snapshot(), active)
        active_public_ip_discovery = getattr(
            app.state, "public_ip_discovery", public_ip_discovery
        )
        public_ip = (
            await active_public_ip_discovery.discover(force=force_public_probe)
            if include_address
            else {
                "available": False,
                "ip": None,
                "detail": "Address sharing is disabled for this connection.",
            }
        )
        join = join_details(properties, public_ip)
        probe = await minecraft_status_probe(properties) if active and state == "running" else None
        status = probe.get("status") if probe else None
        if not isinstance(status, dict):
            status = None
        result: dict[str, object] = {
            "profile_name": profile.name,
            "state": state,
            "online": state == "running",
            "players": {
                "online": status.get("online") if status else None,
                "max": status.get("max") if status else None,
                "available": status is not None,
            },
            "status_detail": (
                str(probe.get("detail")) if probe else "The Minecraft server is not running."
            ),
            "public": {
                "state": join["public"]["state"],
                "detail": join["public"]["detail"],
            },
        }
        if include_address:
            public = join["public"]
            detected = public["detected_ip"]
            port = public["server_port"]
            address: str | None = None
            if isinstance(detected, str):
                try:
                    normalized_ip = ipaddress.ip_address(detected)
                    host = (
                        f"[{normalized_ip}]"
                        if normalized_ip.version == 6
                        else str(normalized_ip)
                    )
                    address = f"{host}:{port}"
                except ValueError:
                    address = None
            result["public"] = {
                "state": public["state"],
                "detail": public["detail"],
                "address": address,
                "port": port,
            }
        return result

    async def relay_event(message: Mapping[str, object]) -> None:
        """Apply only installation-scoped, binding-validated relay events."""

        active_connector = getattr(app.state, "relay_connector", None) or relay_connector
        active_identity = getattr(app.state, "relay_identity", relay_identity)

        kind = message.get("type")
        if (
            message.get("protocol_version") != 1
            or message.get("installation_id") != active_identity.installation_id
        ):
            return
        if kind == "relay_readiness":
            app.state.discord_online = (
                message.get("discord_ready") is True
                and message.get("heartbeat_healthy") is True
            )
            return
        if kind == "relay_disconnected":
            app.state.relay_online = False
            app.state.discord_online = False
            return
        if kind == "relay_connected":
            app.state.relay_online = True
            app.state.discord_online = (
                message.get("discord_ready") is True
                and message.get("heartbeat_healthy") is True
            )
            if active_connector is None:
                return
            with factory() as db:
                connections = db.scalars(select(DiscordConnection)).all()
                for local_connection in connections:
                    profile = db.get(Profile, local_connection.profile_id)
                    if local_connection.relay_connection_id is None:
                        continue
                    if profile is None:
                        await active_connector.send_profile_binding_unavailable(
                            local_connection.relay_connection_id,
                            local_connection.profile_id,
                            application_id=local_connection.application_id,
                            guild_id=local_connection.guild_id,
                            channel_id=local_connection.channel_id,
                            reason="profile_unavailable",
                        )
                    else:
                        await active_connector.send_profile_binding(
                            local_connection.relay_connection_id,
                            local_connection.profile_id,
                            application_id=local_connection.application_id,
                            guild_id=local_connection.guild_id,
                            channel_id=local_connection.channel_id,
                            enabled=local_connection.enabled,
                        )
                        if local_connection.enabled:
                            relay_pending_status.add(
                                (local_connection.id, local_connection.profile_id)
                            )
            relay_wakeup.set()
            return
        if kind not in {
            "refresh",
            "pairing_claimed",
            "connection_activated",
            "connection_changed",
            "connection_revoked",
            "connection_heartbeat",
            "command_audit",
            "connection_delivery",
        }:
            return

        def evidence_time(value: object) -> datetime | None:
            if not isinstance(value, str) or not value.strip():
                return None
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return None
            if parsed.tzinfo is None:
                return None
            return parsed.astimezone(UTC)

        def safe_ids(value: object) -> list[str] | None:
            if not isinstance(value, list) or len(value) > 64:
                return None
            result: list[str] = []
            seen: set[str] = set()
            for item in value:
                if not isinstance(item, str) or not re.fullmatch(r"[0-9]{17,20}", item):
                    return None
                if item not in seen:
                    result.append(item)
                    seen.add(item)
            return result

        def binding_matches(connection: DiscordConnection) -> bool:
            for key, expected in (
                ("installation_id", active_identity.installation_id),
                ("connection_id", connection.relay_connection_id),
                ("profile_id", connection.profile_id),
                ("application_id", connection.application_id),
                ("guild_id", connection.guild_id),
                ("channel_id", connection.channel_id),
            ):
                if message.get(key) != expected:
                    return False
            return True

        unavailable: tuple[str, str, str, str, str] | None = None
        with factory() as db:
            connection: DiscordConnection | None = None
            if kind == "refresh":
                connection_id = message.get("connection_id")
                if not isinstance(connection_id, str):
                    return
                connection = db.scalar(
                    select(DiscordConnection).where(
                        DiscordConnection.relay_connection_id == connection_id
                    )
                )
                if connection is None or not binding_matches(connection) or not connection.enabled:
                    return
                relay_pending_status.add((connection.id, connection.profile_id))
                relay_wakeup.set()
                return
            if kind == "pairing_claimed":
                relay_id = message.get("id")
                if not isinstance(relay_id, str) or len(relay_id) > 128:
                    return
                pairing = db.scalar(
                    select(DiscordPairing).where(DiscordPairing.relay_pairing_id == relay_id)
                )
                if pairing is not None:
                    expires_at = pairing.expires_at
                    if expires_at.tzinfo is None:
                        expires_at = expires_at.replace(tzinfo=UTC)
                    claimed_roles = safe_ids(message.get("claimed_role_ids"))
                    claimed_at = evidence_time(message.get("claimed_at"))
                    remote_expiry = evidence_time(message.get("expires_at"))
                    claimed_values = tuple(
                        message.get(key)
                        for key in (
                            "claimed_application_id",
                            "claimed_guild_id",
                            "claimed_channel_id",
                            "claimed_user_id",
                        )
                    )
                    if (
                        pairing.status != "pending"
                        or expires_at <= datetime.now(UTC)
                        or remote_expiry is None
                        or remote_expiry <= datetime.now(UTC)
                        or message.get("profile_id") != pairing.profile_id
                        or message.get("status") != "pending"
                        or claimed_roles is None
                        or claimed_at is None
                        or any(discord_snowflake(value) is None for value in claimed_values)
                        or (
                            config.discord_application_id
                            and claimed_values[0] != config.discord_application_id
                        )
                    ):
                        return
                    pairing.claimed_application_id = cast(str, claimed_values[0])
                    pairing.claimed_guild_id = cast(str, claimed_values[1])
                    pairing.claimed_channel_id = cast(str, claimed_values[2])
                    pairing.claimed_user_id = cast(str, claimed_values[3])
                    pairing.claimed_role_ids = json.dumps(
                        claimed_roles, separators=(",", ":")
                    )
                    pairing.claimed_at = claimed_at
            elif kind == "command_audit":
                relay_id = message.get("id")
                connection_id = message.get("connection_id")
                if (
                    not isinstance(relay_id, str)
                    or not relay_id
                    or len(relay_id) > 36
                    or not isinstance(connection_id, str)
                ):
                    return
                connection = db.scalar(
                    select(DiscordConnection).where(
                        DiscordConnection.relay_connection_id == connection_id
                    )
                )
                if connection is None:
                    return
                if not binding_matches(connection):
                    return
                created_at = evidence_time(message.get("created_at"))
                timestamp_value = message.get("timestamp")
                if created_at is None or (
                    timestamp_value is not None and evidence_time(timestamp_value) is None
                ):
                    return
                if db.get(DiscordCommandAudit, relay_id) is None:
                    command = message.get("command")
                    raw_result = message.get("result")
                    raw_outcome = message.get("outcome")
                    user_id = message.get("user_id")
                    safe_details = {
                        "accepted": "Command accepted.",
                        "denied": "Command denied.",
                        "failed": "Command failed safely.",
                        "rate_limited": "Command rate limited.",
                    }
                    safe_commands = {
                        "status",
                        "players",
                        "address",
                        "refresh",
                        "unpair",
                        "help",
                        "setup",
                        "pair",
                    }
                    if (
                        isinstance(command, str)
                        and command in safe_commands
                        and isinstance(raw_result, str)
                        and raw_result == raw_outcome
                        and raw_result in safe_details
                        and isinstance(user_id, str)
                        and re.fullmatch(r"[0-9]{17,20}", user_id)
                        and message.get("safe_detail") == safe_details[raw_result]
                    ):
                        db.add(
                            DiscordCommandAudit(
                                id=relay_id,
                                connection_id=connection.id,
                                profile_id=connection.profile_id,
                                guild_id=connection.guild_id,
                                channel_id=connection.channel_id,
                                user_id=user_id,
                                command=command[:64],
                                result=raw_result[:24],
                                safe_detail=safe_details[raw_result],
                                created_at=created_at,
                            )
                        )
            elif kind == "connection_heartbeat":
                connection_id = message.get("connection_id")
                if not isinstance(connection_id, str):
                    return
                connection = db.scalar(
                    select(DiscordConnection).where(
                        DiscordConnection.relay_connection_id == connection_id
                    )
                )
                if connection is None or not binding_matches(connection):
                    return
                received_at = evidence_time(message.get("received_at"))
                if received_at is None:
                    return
                connection.last_relay_heartbeat_at = received_at
                connection.updated_at = datetime.now(UTC)
            elif kind == "connection_delivery":
                connection_id = message.get("connection_id")
                if not isinstance(connection_id, str):
                    return
                connection = db.scalar(
                    select(DiscordConnection).where(
                        DiscordConnection.relay_connection_id == connection_id
                    )
                )
                if connection is None:
                    return
                if not binding_matches(connection):
                    return
                raw_result = message.get("result")
                raw_outcome = message.get("outcome")
                if (
                    not isinstance(raw_result, str)
                    or raw_result not in {"retrying", "delivered", "failed"}
                    or raw_result != raw_outcome
                ):
                    return
                expected_detail = {
                    "retrying": "Status message delivery is retrying.",
                    "delivered": "Status message delivered.",
                    "failed": "Status message delivery failed.",
                }[raw_result]
                if message.get("detail") != expected_detail:
                    return
                delivered_at = evidence_time(message.get("delivered_at"))
                timestamp = evidence_time(message.get("timestamp"))
                if delivered_at is None or timestamp is None:
                    return
                connection.last_delivery_result = raw_result
                connection.last_delivery_at = delivered_at
                connection.last_delivery_detail = expected_detail
                status_id = message.get("status_message_id")
                if (
                    raw_result == "delivered"
                    and isinstance(status_id, str)
                    and re.fullmatch(r"[0-9]{17,20}", status_id)
                ):
                    connection.status_message_id = status_id
                connection.updated_at = datetime.now(UTC)
            else:
                relay_id = message.get("connection_id")
                if not isinstance(relay_id, str) or len(relay_id) > 36:
                    return
                connection = db.scalar(
                    select(DiscordConnection).where(
                        DiscordConnection.relay_connection_id == relay_id
                    )
                )
                if connection is None:
                    if kind == "connection_activated":
                        profile_id = message.get("profile_id")
                        application_id = discord_snowflake(message.get("application_id"))
                        guild_id = discord_snowflake(message.get("guild_id"))
                        channel_id = discord_snowflake(message.get("channel_id"))
                        pairing_in_flight = (
                            isinstance(profile_id, str)
                            and db.scalar(
                                select(DiscordPairing).where(
                                    DiscordPairing.profile_id == profile_id,
                                    DiscordPairing.relay_pairing_id.is_not(None),
                                    DiscordPairing.status == "pending",
                                )
                            )
                            is not None
                        )
                        if (
                            isinstance(profile_id, str)
                            and application_id is not None
                            and guild_id is not None
                            and channel_id is not None
                            and not pairing_in_flight
                        ):
                            unavailable = (
                                relay_id,
                                profile_id,
                                application_id,
                                guild_id,
                                channel_id,
                            )
                elif not binding_matches(connection):
                    unavailable = (
                        relay_id,
                        connection.profile_id,
                        connection.application_id,
                        connection.guild_id,
                        connection.channel_id,
                    )
                elif kind == "connection_changed" or kind == "connection_activated":
                    enabled = message.get("enabled")
                    share_address = message.get("share_address")
                    publish_address = message.get("publish_address")
                    if (
                        not isinstance(enabled, bool)
                        or not isinstance(share_address, bool)
                        or not isinstance(publish_address, bool)
                        or (publish_address and not share_address)
                    ):
                        return
                    connection.enabled = enabled
                    connection.share_address = share_address
                    connection.publish_address = publish_address
                    if not connection.share_address:
                        connection.publish_address = False
                        connection.last_status_payload = "{}"
                    users = safe_ids(message.get("authorized_user_ids"))
                    roles = safe_ids(message.get("authorized_role_ids"))
                    if users is not None and connection.owner_user_id in users:
                        connection.authorized_user_ids = json.dumps(users, separators=(",", ":"))
                    if roles is not None:
                        connection.authorized_role_ids = json.dumps(roles, separators=(",", ":"))
                    status_id = message.get("status_message_id")
                    if isinstance(status_id, str) and re.fullmatch(r"[0-9]{17,20}", status_id):
                        connection.status_message_id = status_id
                    delivery_result = message.get("last_delivery_result")
                    if isinstance(delivery_result, str) and delivery_result in {
                        "delivered",
                        "failed",
                    }:
                        delivery_at = discord_event_time(message.get("last_delivery_at"))
                        if delivery_at is not None:
                            connection.last_delivery_result = delivery_result
                            connection.last_delivery_at = delivery_at
                            connection.last_delivery_detail = (
                                "Status message delivered."
                                if delivery_result == "delivered"
                                else "Status message delivery failed."
                            )
                    if connection.enabled:
                        relay_pending_status.add((connection.id, connection.profile_id))
                        relay_wakeup.set()
                elif kind == "connection_revoked":
                    db.delete(connection)
                    connection = None
                if connection is not None:
                    connection.last_relay_heartbeat_at = datetime.now(UTC)
                    connection.updated_at = datetime.now(UTC)
            db.commit()
        if unavailable is not None and active_connector is not None:
            await active_connector.send_profile_binding_unavailable(
                unavailable[0],
                unavailable[1],
                application_id=unavailable[2],
                guild_id=unavailable[3],
                channel_id=unavailable[4],
                reason="profile_unavailable",
            )

    async def relay_heartbeat_pass() -> None:
        active_connector = getattr(app.state, "relay_connector", None) or relay_connector
        if active_connector is None or not active_connector.connected:
            return
        with factory() as db:
            connections = db.scalars(
                select(DiscordConnection).where(DiscordConnection.enabled.is_(True))
            ).all()
            for connection in connections:
                if connection.relay_connection_id is None:
                    continue
                await active_connector.send_heartbeat(
                    connection.relay_connection_id,
                    profile_id=connection.profile_id,
                    application_id=connection.application_id,
                    guild_id=connection.guild_id,
                    channel_id=connection.channel_id,
                )
                now = datetime.now(UTC)
                connection.last_heartbeat_at = now
                connection.updated_at = now
            db.commit()

    async def relay_status_pass(*, scoped_wakeup: bool) -> None:
        active_connector = getattr(app.state, "relay_connector", None) or relay_connector
        if active_connector is None or not active_connector.connected:
            return
        with factory() as db:
            connections = db.scalars(
                select(DiscordConnection).where(DiscordConnection.enabled.is_(True))
            ).all()
            if scoped_wakeup:
                connections = [
                    connection
                    for connection in connections
                    if (connection.id, connection.profile_id) in relay_pending_status
                ]
            for connection in connections:
                profile = db.get(Profile, connection.profile_id)
                if profile is None or connection.relay_connection_id is None:
                    continue
                pending_key = (connection.id, connection.profile_id)
                explicit_refresh = pending_key in relay_pending_status
                binding = {
                    "profile_id": connection.profile_id,
                    "application_id": connection.application_id,
                    "guild_id": connection.guild_id,
                    "channel_id": connection.channel_id,
                }
                status = await discord_profile_status(
                    profile,
                    include_address=connection.share_address,
                    force_public_probe=explicit_refresh,
                )
                raw_players = status.get("players")
                players = raw_players if isinstance(raw_players, dict) else {}
                online = players.get("online")
                maximum = players.get("max")
                if (
                    not isinstance(online, int)
                    or isinstance(online, bool)
                    or not isinstance(maximum, int)
                    or isinstance(maximum, bool)
                    or online < 0
                    or maximum < online
                ):
                    online = None
                    maximum = None
                raw_public = status.get("public")
                public = raw_public if isinstance(raw_public, dict) else {}
                public_state = public.get("state")
                if public_state not in {"unavailable", "local_only", "port_unverified"}:
                    public_state = "unavailable"
                public_snapshot: dict[str, object] = {"state": public_state}
                address = public.get("address")
                if connection.share_address and isinstance(address, str):
                    public_snapshot["address"] = address
                snapshot: dict[str, object] = {
                    "protocol_version": 1,
                    "state": status.get("state", "unavailable"),
                    "players": {"online": online, "max": maximum},
                    "public": public_snapshot,
                    "host_observed_at": datetime.now(UTC).isoformat(),
                }
                evidence = {
                    key: value
                    for key, value in snapshot.items()
                    if key != "host_observed_at"
                }
                evidence_json = json.dumps(evidence, separators=(",", ":"), sort_keys=True)
                if explicit_refresh or evidence_json != connection.last_status_payload:
                    connection.last_sequence += 1
                    await active_connector.send_status(
                        connection.relay_connection_id,
                        connection.last_sequence,
                        snapshot,
                        **binding,
                    )
                    connection.last_status_payload = evidence_json
                    relay_pending_status.discard(pending_key)
                connection.updated_at = datetime.now(UTC)
            db.commit()

    async def relay_status_loop() -> None:
        scoped_wakeup = False
        while True:
            try:
                await relay_status_pass(scoped_wakeup=scoped_wakeup)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not process Discord relay status publishing")
            try:
                await asyncio.wait_for(relay_wakeup.wait(), timeout=60)
                relay_wakeup.clear()
                scoped_wakeup = True
            except TimeoutError:
                scoped_wakeup = False

    async def relay_heartbeat_loop() -> None:
        while True:
            try:
                await relay_heartbeat_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not send Discord relay heartbeats")
            await asyncio.sleep(30)

    async def handle_discord_interaction(interaction: DiscordInteraction) -> DiscordReply:  # noqa: ARG001
        configured_app = config.discord_application_id
        if not configured_app:
            return DiscordReply("The Blockstead host has not configured a Discord application.")
        try:
            configured_app = validate_application_id(configured_app)
        except DiscordConfigurationError:
            return DiscordReply("The Blockstead Discord application is not configured correctly.")
        if interaction.application_id != configured_app:
            return DiscordReply("This Discord application is not authorized for Blockstead.")

        command = interaction.subcommand
        if command == "setup":
            return DiscordReply(
                "**Blockstead first-time setup**\n"
                "1. The Blockstead owner opens **System → Discord server status**.\n"
                "2. They select this channel's Minecraft profile and create a pairing code.\n"
                "3. Run `/blockstead pair code:<code>` here.\n"
                "4. The owner confirms the exact guild, channel, and Discord user in "
                "Blockstead.\n\n"
                "For multiple Minecraft servers, use one Discord channel and one pairing per "
                "profile. The bot will keep each status message and command scope separate.",
                ephemeral=False,
            )
        if command == "help":
            return DiscordReply(
                "Use `/blockstead setup` for first-time setup. After pairing, available "
                "read-only commands are `/blockstead status`, `players`, `address`, "
                "and `refresh`."
            )
        if command == "pair":
            raw_code = str(interaction.options.get("code", "")).strip()
            if not raw_code or len(raw_code) > 64:
                return DiscordReply("That pairing code is not valid or has expired.")
            now = datetime.now(UTC)
            async with discord_pairing_lock:
                with factory() as db:
                    pairing = db.scalar(
                        select(DiscordPairing).where(
                            DiscordPairing.code_hash == digest(raw_code),
                            DiscordPairing.status == "pending",
                        )
                    )
                    expires_at = pairing.expires_at if pairing is not None else None
                    if expires_at is not None and expires_at.tzinfo is None:
                        expires_at = expires_at.replace(tzinfo=timezone.utc)  # noqa: UP017
                    if pairing is None or (expires_at is not None and expires_at <= now):
                        if pairing is not None:
                            pairing.status = "expired"
                            db.commit()
                        return DiscordReply("That pairing code is not valid or has expired.")
                    if pairing.claimed_at is not None:
                        return DiscordReply("That pairing code has already been claimed.")
                    pairing.claimed_application_id = interaction.application_id
                    pairing.claimed_guild_id = interaction.guild_id
                    pairing.claimed_channel_id = interaction.channel_id
                    pairing.claimed_user_id = interaction.user_id
                    pairing.claimed_role_ids = json.dumps(list(interaction.role_ids))
                    pairing.claimed_at = now
                    db.add(
                        DiscordCommandAudit(
                            profile_id=pairing.profile_id,
                            guild_id=interaction.guild_id,
                            channel_id=interaction.channel_id,
                            user_id=interaction.user_id,
                            command="pair",
                            result="claimed",
                            safe_detail="A one-time Discord pairing code was claimed.",
                        )
                    )
                    db.commit()
            return DiscordReply(
                "Pairing request received. Confirm this Discord server in the Blockstead dashboard."
            )

        with factory() as db:
            connection = db.scalar(
                select(DiscordConnection).where(
                    DiscordConnection.application_id == interaction.application_id,
                    DiscordConnection.guild_id == interaction.guild_id,
                    DiscordConnection.channel_id == interaction.channel_id,
                    DiscordConnection.enabled.is_(True),
                )
            )
            if connection is None:
                return DiscordReply(
                    "This channel is not paired with Blockstead. Start a pairing from the "
                    "dashboard."
                )
            authorized_users = set(discord_json_list(connection.authorized_user_ids))
            authorized_roles = set(discord_json_list(connection.authorized_role_ids))
            is_authorized = interaction.user_id in authorized_users or bool(
                authorized_roles.intersection(interaction.role_ids)
            )
            if not is_authorized:
                return DiscordReply("You are not authorized for this Blockstead connection.")
            profile = db.get(Profile, connection.profile_id)
            if profile is None:
                return DiscordReply("The paired Blockstead profile is no longer available.")
            if command == "help":
                reply = DiscordReply(
                    "Read-only commands: `/blockstead status`, `/blockstead players`, "
                    "`/blockstead address`, and `/blockstead refresh`. Use the Blockstead "
                    "dashboard to change pairing or address-sharing settings."
                )
            elif command == "unpair":
                connection.enabled = False
                connection.updated_at = datetime.now(UTC)
                db.add(
                    DiscordCommandAudit(
                        connection_id=connection.id,
                        profile_id=profile.id,
                        guild_id=interaction.guild_id,
                        channel_id=interaction.channel_id,
                        user_id=interaction.user_id,
                        command=command,
                        result="revoked",
                        safe_detail="The Discord connection was revoked by its owner.",
                    )
                )
                db.commit()
                reply = DiscordReply("This Blockstead connection has been revoked.")
            elif command == "refresh":
                if interaction.user_id != connection.owner_user_id:
                    reply = DiscordReply(
                        "Only the owner who paired this connection can refresh it."
                    )
                elif time.monotonic() - discord_refresh_times.get(connection.id, 0) < 30:
                    reply = DiscordReply("Please wait a few seconds before refreshing again.")
                else:
                    discord_refresh_times[connection.id] = time.monotonic()
                    public = await public_ip_discovery.discover(force=True)
                    reply = DiscordReply(
                        str(public.get("detail", "The public-IP check completed."))
                    )
            else:
                status = await discord_profile_status(
                    profile, include_address=command == "address" and connection.share_address
                )
                if command == "status":
                    players = status["players"]
                    count = (
                        f" {players['online']}/{players['max']} players."
                        if isinstance(players, dict)
                        and players.get("online") is not None
                        and players.get("max") is not None
                        else " Player count is currently unavailable."
                    )
                    reply = DiscordReply(f"**{profile.name}** is **{status['state']}**.{count}")
                elif command == "players":
                    players = status["players"]
                    reply = DiscordReply(
                        f"**{profile.name}** players: **{players['online']}/{players['max']}**."
                        if isinstance(players, dict)
                        and players.get("online") is not None
                        and players.get("max") is not None
                        else f"**{profile.name}** player count is currently unavailable."
                    )
                elif command == "address":
                    if not connection.share_address:
                        reply = DiscordReply("Address sharing is disabled for this connection.")
                    else:
                        raw_public = status["public"]
                        public_status = raw_public if isinstance(raw_public, dict) else {}
                        reply = DiscordReply(
                            f"Join address: `{public_status['address']}` "
                            f"({public_status['state']})."
                            if public_status.get("address")
                            else (
                                "A public join address is unavailable "
                                f"({public_status.get('state', 'unknown')})."
                            )
                        )
                else:
                    reply = DiscordReply("That Blockstead command is not available.")
            db.add(
                DiscordCommandAudit(
                    connection_id=connection.id,
                    profile_id=profile.id,
                    guild_id=interaction.guild_id,
                    channel_id=interaction.channel_id,
                    user_id=interaction.user_id,
                    command=command,
                    result="accepted",
                    safe_detail="A read-only Discord command completed.",
                )
            )
            db.commit()
            return reply

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal metrics_task, update_task, player_session_task, notification_task
        nonlocal discord_heartbeat_task, discord_status_task, relay_connector, relay_client
        engine = factory.kw["bind"]
        Base.metadata.create_all(engine)
        with factory() as db:
            interrupted = db.scalars(
                select(BackupRecord).where(BackupRecord.status == "in_progress")
            ).all()
            for record in interrupted:
                record.status = "failed"
                record.result = "Blockstead stopped before this backup completed."
                record.completed_at = datetime.now(timezone.utc)  # noqa: UP017
            helper_result = updates.read_helper_status(config.update_status_file)
            admin_id = db.scalar(select(Administrator.id).order_by(Administrator.created_at))
            if helper_result is not None and helper_result.final and admin_id is not None:
                marker = f"Update {helper_result.commit}: {helper_result.detail}"
                recorded = db.scalar(
                    select(AuditEvent.id).where(
                        AuditEvent.category == "update_install",
                        AuditEvent.safe_detail == marker,
                    )
                )
                if recorded is None:
                    db.add(
                        AuditEvent(
                            admin_id=admin_id,
                            category="update_install",
                            result=("success" if helper_result.state == "succeeded" else "failed"),
                            safe_detail=marker,
                            created_at=helper_result.at,
                        )
                    )
            for profile in db.scalars(select(Profile)).all():
                try:
                    directory = canonical_child(Path(profile.server_directory), config.server_root)
                    cleanup_validation_workspaces(directory)
                    info = DISTRIBUTIONS.get(profile.distribution)
                    if info is not None and info.extension_directory is not None:
                        cleanup_reviewed_batches(directory / info.extension_directory)
                except (OSError, ValueError, SafeStartError):
                    log.warning(
                        "Could not clean stale loadout validation data for profile %s.",
                        profile.id,
                    )
            db.commit()
        metrics_task = asyncio.create_task(metrics_loop())
        player_session_task = asyncio.create_task(manager.subscribe(track_player_sessions))
        notification_task = asyncio.create_task(notification_loop())
        configuration = relay_configuration(config)
        active_identity = getattr(app.state, "relay_identity", relay_identity)
        if configuration["configured"]:
            try:
                relay_client = RelayClient(config, active_identity)
                app.state.relay_client = relay_client
                try:
                    relay_client.register_installation()
                except RelayError:
                    log.warning("Discord relay registration will retry with the next pairing.")
                relay_connector = RelayConnector(
                    config,
                    active_identity,
                    relay_event,
                )
                app.state.relay_connector = relay_connector
                relay_connector.start()
                discord_status_task = asyncio.create_task(relay_status_loop())
                discord_heartbeat_task = asyncio.create_task(relay_heartbeat_loop())
                log.info("Discord host connector started in central relay mode.")
            except RelayError:
                log.warning("Discord relay is configured but could not start safely.")
        elif config.discord_bot_token:
            log.warning(
                "BLOCKSTEAD_DISCORD_BOT_TOKEN is deprecated and ignored; configure "
                "BLOCKSTEAD_DISCORD_RELAY_URL instead."
            )
        if updates.read_state(config.data_dir).acknowledged_commit is None:
            updates.acknowledge(config.data_dir, installed_build)
        update_state = updates.read_state(config.data_dir)
        if update_state.resume_profile_id is not None:
            await resume_server_after_update()
            update_state = updates.read_state(config.data_dir)
        if update_checks_run_here() or update_state.resume_profile_id is not None:
            update_task = asyncio.create_task(update_loop())
        scheduler.begin()
        log.info(
            "Blockstead %s started; dashboard bound to %s:%s",
            installed_build.label,
            config.bind_host,
            config.port,
        )
        yield
        for task in (
            metrics_task,
            update_task,
            player_session_task,
            notification_task,
            discord_heartbeat_task,
            discord_status_task,
        ):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        metrics_task = None
        update_task = None
        player_session_task = None
        notification_task = None
        discord_heartbeat_task = None
        discord_status_task = None
        if relay_connector is not None:
            await relay_connector.stop()
        relay_connector = None
        app.state.relay_connector = None
        if relay_client is not None:
            relay_client.close()
        relay_client = None
        app.state.relay_client = None
        await scheduler.close()
        app_ctx = getattr(app.state, "app_context", None)
        if isinstance(app_ctx, AppContext) and app_ctx.crash_watchdog_task is not None:
            watchdog = app_ctx.crash_watchdog_task
            app_ctx.cancel_crash_restart()
            try:
                await watchdog
            except asyncio.CancelledError:
                pass
        await manager.close(SHUTDOWN_STOP_TIMEOUT)
        await http_client.aclose()

    app = FastAPI(title="Blockstead API", version=__version__, lifespan=lifespan)
    app.state.settings = config
    app.state.session_factory = factory
    app.state.process_manager = manager
    app.state.diagnostics = diagnostics
    app.state.active_profile_id = None
    app.state.update_handoff_active = False
    app.state.update_waiting_for_critical_operation = False
    app.state.update_check_failures = 0
    app.state.websocket_auth_recheck_seconds = 5.0
    app.state.crash_restart_base_delay_seconds = 5.0
    app.state.public_ip_discovery = public_ip_discovery
    app.state.minecraft_status_probes = {}
    app.state.relay_event = relay_event
    app.state.relay_heartbeat_pass = relay_heartbeat_pass
    app.state.relay_status_pass = relay_status_pass
    app.state.relay_pending_status = relay_pending_status
    app.state.relay_identity = relay_identity
    app.state.relay_connector = None
    app.state.relay_client = None
    app.state.relay_online = False
    app.state.discord_online = False
    app.state.handle_discord_interaction = handle_discord_interaction
    restoring_profiles: set[str] = set()
    extracting_profiles: set[str] = set()
    recovery_drill_profiles: set[str] = set()
    diagnostic_capture_profiles: set[str] = set()
    reviewed_cleanup_plans: dict[str, ReviewedCleanupPlan] = {}
    critical_update_operations: set[str] = set()
    crash_restart_attempts: dict[str, list[float]] = {}
    crash_loop_halted: set[str] = set()

    def remember_status_probe(profile_id: str, probe: dict[str, object]) -> None:
        app.state.minecraft_status_probes[profile_id] = {
            "outcome": probe.get("outcome", "unknown"),
            "detail": probe.get("detail", "No probe detail was recorded."),
            "tcp_connected": probe.get("tcp_connected"),
            "checked_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017
        }

    def collect_metric_sample(profile: Profile, *, include_process: bool) -> MetricSample:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(config.data_dir))
        process_memory: int | None = None
        pid = manager.snapshot()["pid"] if include_process else None
        if isinstance(pid, int):
            try:
                process_memory = psutil.Process(pid).memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        try:
            directory = canonical_child(Path(profile.server_directory), config.server_root)
            size = world_size(directory)
        except (ValueError, OSError):
            size = None
        return MetricSample(
            profile_id=profile.id,
            cpu_percent=psutil.cpu_percent(interval=None),
            memory_percent=memory.percent,
            disk_percent=disk.percent,
            process_memory_bytes=process_memory,
            world_size_bytes=size,
        )

    def sample_active_profile() -> None:
        profile_id = app.state.active_profile_id
        if not isinstance(profile_id, str):
            return
        with factory() as db:
            profile = db.get(Profile, profile_id)
            if profile is None:
                return
            db.add(collect_metric_sample(profile, include_process=True))
            cutoff = datetime.now(timezone.utc) - timedelta(days=7)  # noqa: UP017
            db.execute(delete(MetricSample).where(MetricSample.created_at < cutoff))
            db.commit()

    async def sample_performance(profile: Profile) -> None:
        if not performance_capable(profile.distribution):
            return
        snapshot = manager.snapshot()
        state = str(snapshot["state"])
        if state.startswith("ProcessState."):
            state = state.removeprefix("ProcessState.")
        if app.state.active_profile_id != profile.id or state != "RUNNING":
            return
        async with performance_lock:
            with factory() as db:
                latest = db.scalar(
                    select(PerformanceSample)
                    .where(PerformanceSample.profile_id == profile.id)
                    .order_by(PerformanceSample.created_at.desc())
                    .limit(1)
                )
                latest_at = latest.created_at if latest is not None else None
            now = datetime.now(timezone.utc)  # noqa: UP017
            if latest_at is not None:
                if latest_at.tzinfo is None:
                    latest_at = latest_at.replace(tzinfo=timezone.utc)  # noqa: UP017
                if now - latest_at < timedelta(seconds=50):
                    return

            before = manager.logs()[-1].sequence if manager.logs() else 0
            tps: TpsValues | None = None
            mspt: MsptValues | None = None
            detail = (
                "Paper performance commands were sent, but the server did not return "
                "labelled TPS or MSPT output within the bounded wait."
            )
            try:
                await manager.command("tps")
                await manager.command("mspt")
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    lines = [
                        event.line
                        for event in manager.logs()
                        if event.sequence > before and event.profile_id == profile.id
                    ]
                    tps, mspt = parse_paper_performance(lines)
                    if tps is not None and mspt is not None:
                        break
                    await asyncio.sleep(0.05)
                if tps is not None and mspt is not None:
                    detail = "Paper returned labelled TPS and MSPT evidence."
                elif tps is not None or mspt is not None:
                    detail = (
                        "Paper returned only part of the expected performance evidence; "
                        "the missing value is left unavailable."
                    )
            except (InvalidTransition, OSError, ValueError):
                detail = (
                    "Paper performance sampling was unavailable while the server changed state."
                )

            with factory() as db:
                db.add(
                    PerformanceSample(
                        profile_id=profile.id,
                        source=PERFORMANCE_SOURCE,
                        sampling_period_seconds=PERFORMANCE_SAMPLING_PERIOD_SECONDS,
                        tps_one_minute=tps.get("one_minute") if tps else None,
                        tps_five_minutes=tps.get("five_minutes") if tps else None,
                        tps_fifteen_minutes=tps.get("fifteen_minutes") if tps else None,
                        mspt_five_seconds=mspt.get("five_seconds") if mspt else None,
                        mspt_ten_seconds=mspt.get("ten_seconds") if mspt else None,
                        mspt_sixty_seconds=mspt.get("sixty_seconds") if mspt else None,
                        detail=detail,
                        created_at=now,
                    )
                )
                cutoff = now - timedelta(days=7)
                db.execute(delete(PerformanceSample).where(PerformanceSample.created_at < cutoff))
                db.commit()

    async def metrics_loop() -> None:
        while True:
            try:
                await asyncio.to_thread(sample_active_profile)
                active_id = app.state.active_profile_id
                if isinstance(active_id, str):
                    with factory() as db:
                        performance_profile = db.get(Profile, active_id)
                    if performance_profile is not None:
                        await sample_performance(performance_profile)
            except Exception:
                log.exception("Could not record an overview metric sample")
            await asyncio.sleep(60)

    def get_db() -> Iterator[Session]:
        with factory() as db:
            yield db

    def eula_accepted(directory: Path) -> bool:
        eula = directory / "eula.txt"
        try:
            if not eula.is_file():
                return False
            with eula.open(encoding="utf-8", errors="replace") as handle:
                return "eula=true" in handle.read(4096).lower()
        except OSError:
            return False

    def launch_spec(profile: Profile, mode: str) -> tuple[tuple[str, ...], Path, str]:
        try:
            directory = canonical_child(Path(profile.server_directory), config.server_root)
        except (ValueError, OSError) as exc:
            raise HTTPException(
                409, "The profile folder is no longer inside the allowed server root."
            ) from exc
        if profile.is_fixture:
            return (
                (sys.executable, str(Path(__file__).with_name("fake_server.py")), "--mode", mode),
                directory,
                "Fixture",
            )
        info = DISTRIBUTIONS.get(profile.distribution)
        if info is None or profile.distribution == "unknown":
            raise HTTPException(
                409, "Blockstead cannot launch this profile because its distribution is unknown."
            )
        if not eula_accepted(directory):
            raise HTTPException(
                409, "Accept the Minecraft EULA in eula.txt before starting this server."
            )
        required = required_java_major(profile.minecraft_version)
        runtimes = discover_java_runtimes()
        runtime = find_java(required, runtimes)
        java_executable = runtime.path if runtime is not None else None
        if profile.java_executable:
            matched = next(
                (item for item in runtimes if item.path == profile.java_executable),
                None,
            )
            if matched is None:
                raise HTTPException(
                    409,
                    "The configured Java runtime is no longer available on this host. "
                    "Choose a detected Java runtime in Settings before starting.",
                )
            if required is not None and matched.major < required:
                raise HTTPException(
                    409,
                    f"Minecraft {profile.minecraft_version or 'this version'} requires Java "
                    f"{required} or newer, but the configured runtime is Java {matched.major}.",
                )
            java_executable = matched.path
        if java_executable is None:
            needed = f"Java {required} or newer" if required else "a Java runtime"
            raise HTTPException(
                409,
                f"Starting this server needs {needed}, but none was found on this computer. "
                "Install it and try again.",
            )
        try:
            arguments = launch_arguments(
                profile.distribution,
                directory,
                java_executable,
                min_memory_mb=profile.jvm_min_memory_mb,
                max_memory_mb=profile.jvm_max_memory_mb,
                gc_preset=profile.jvm_gc_preset,
            )
        except (LaunchPlanError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return arguments, directory, info.label

    async def start_profile(profile: Profile, mode: str = "normal") -> str:
        arguments, cwd, label = launch_spec(profile, mode)
        previous_profile_id = app.state.active_profile_id
        app.state.active_profile_id = profile.id
        try:
            await manager.start(arguments, cwd=cwd, label=label, owner=profile.id)
        except Exception:
            if manager.snapshot()["state"] != ProcessState.CRASHED:
                app.state.active_profile_id = previous_profile_id
            raise
        return label

    async def scheduled_start(profile: Profile) -> None:
        async with update_lock:
            if update_install_in_progress():
                raise InvalidTransition(
                    "Blockstead is being updated. The server can start when it finishes."
                )
            ctx.cancel_crash_restart(profile.id)
            await start_profile(profile)

    async def begin_critical_update_operation(kind: str) -> str:
        async with update_lock:
            if update_install_in_progress():
                raise InvalidTransition(
                    "Blockstead is being updated. Try this operation after it finishes."
                )
            token = f"{kind}:{secrets.token_hex(16)}"
            critical_update_operations.add(token)
            return token

    def end_critical_update_operation(token: str) -> None:
        critical_update_operations.discard(token)
        update_wakeup.set()

    scheduler = Scheduler(
        factory,
        manager,
        scheduled_start,
        config.data_dir,
        config.server_root,
        begin_critical_operation=begin_critical_update_operation,
        end_critical_operation=end_critical_update_operation,
    )

    installed_build = updates.read_build(__version__, build_file=config.update_build_file)
    app.state.installed_build = installed_build
    app.state.latest_commit = None
    app.state.update_decision = updates.Decision.CURRENT

    async def players_online_now() -> int | None:
        profile_id = app.state.active_profile_id
        if profile_id is None:
            return None
        with factory() as db:
            profile = db.get(Profile, profile_id)
            if profile is None:
                return None
            return await scheduler.online_players(profile)

    def helper_status() -> updates.HelperStatus | None:
        return updates.read_helper_status(config.update_status_file)

    def critical_update_operation_in_progress() -> bool:
        if critical_update_operations or restoring_profiles:
            return True
        with factory() as db:
            pending = db.scalar(
                select(func.count())
                .select_from(BackupRecord)
                .where(BackupRecord.status == "in_progress")
            )
        return bool(pending)

    def update_install_in_progress() -> bool:
        return bool(app.state.update_handoff_active) or updates.install_in_progress(
            config.data_dir,
            config.update_status_file,
            max_age=timedelta(minutes=config.update_status_max_age_minutes),
            installed_commit=installed_build.commit,
        )

    def update_status() -> dict[str, object]:
        state = updates.read_state(config.data_dir)
        latest = app.state.latest_commit
        status = helper_status()
        return {
            "build": installed_build.payload(),
            "automatic": config.update_auto,
            "supported": updates.update_capable(),
            "decision": app.state.update_decision.value,
            "latest": latest.payload() if latest else None,
            "checked_at": state.last_checked_at.isoformat() if state.last_checked_at else None,
            "error": state.last_error,
            "installing": update_install_in_progress(),
            "last_result": status.payload() if status else None,
            "announcement": updates.announcement(installed_build, state),
        }

    def queue_update(
        latest: updates.RemoteCommit,
        state: updates.State,
        *,
        resume_profile_id: str | None = None,
    ) -> updates.State:
        requested_at = datetime.now(timezone.utc)  # noqa: UP017
        requested_attempt = secrets.token_hex(16)
        queued = replace(
            state,
            requested_commit=latest.commit,
            requested_summary=latest.summary,
            requested_at=requested_at,
            requested_attempt=requested_attempt,
            resume_profile_id=resume_profile_id,
            resume_commit=latest.commit if resume_profile_id else None,
        )
        app.state.update_handoff_active = True
        try:
            updates.write_state(config.data_dir, queued)
            updates.request_install(
                config.data_dir,
                latest.commit,
                attempt=requested_attempt,
                requested_at=requested_at,
            )
        except OSError:
            try:
                updates.write_state(
                    config.data_dir,
                    replace(queued, requested_at=None, requested_attempt=None),
                )
            except OSError:
                log.exception("Could not persist update handoff recovery state")
            raise
        finally:
            app.state.update_handoff_active = False
            update_wakeup.set()
        return queued

    async def resume_server_after_update() -> bool:
        async with update_lock:
            state = updates.read_state(config.data_dir)
            if state.resume_profile_id is None or state.resume_commit is None:
                return False
            request_pending = updates.pending_request(config.data_dir) is not None
            if request_pending:
                return False
            status = helper_status()
            if state.requested_at is not None and not updates.status_completes_request(
                state,
                status,
                installed_commit=installed_build.commit,
                request_pending=request_pending,
            ):
                return False

            profile_id = state.resume_profile_id
            cleared = replace(
                state,
                requested_at=None,
                requested_attempt=None,
                resume_profile_id=None,
                resume_commit=None,
            )
            snapshot = manager.snapshot()
            if snapshot["state"] in {"RUNNING", "STARTING", "STOPPING", "DEGRADED"}:
                running_profile_id = app.state.active_profile_id
                detail = (
                    None
                    if running_profile_id == profile_id
                    else "The server was not resumed because another profile is running."
                )
                updates.write_state(
                    config.data_dir,
                    replace(cleared, last_error=detail or state.last_error),
                )
                return detail is None

            with factory() as db:
                profile = db.get(Profile, profile_id)
                if profile is None:
                    updates.write_state(
                        config.data_dir,
                        replace(
                            cleared,
                            last_error=(
                                "Blockstead finished updating, but the server profile "
                                "that was running no longer exists."
                            ),
                        ),
                    )
                    return False
                try:
                    await start_profile(profile)
                except Exception:
                    log.exception("Could not resume profile %s after the update", profile_id)
                    updates.write_state(
                        config.data_dir,
                        replace(
                            cleared,
                            last_error=(
                                "Blockstead finished updating, but it could not restart "
                                "the server automatically. Start it from the dashboard."
                            ),
                        ),
                    )
                    return False

            updates.write_state(config.data_dir, cleared)
            log.info("Resumed profile %s after the update helper finished.", profile_id)
            return True

    async def _check_for_update(*, install: bool = True) -> dict[str, object]:
        if update_install_in_progress():
            app.state.update_decision = updates.Decision.INSTALL
            return update_status()
        if critical_update_operation_in_progress():
            app.state.update_waiting_for_critical_operation = True
            return update_status()
        app.state.update_waiting_for_critical_operation = False

        state = updates.read_state(config.data_dir)
        now = datetime.now(timezone.utc)  # noqa: UP017
        try:
            latest = await updates.fetch_latest(
                http_client,
                config.update_repo,
                config.update_branch,
                config.update_manifest_url,
            )
        except (httpx.HTTPError, ValueError) as exc:
            app.state.update_check_failures += 1
            log.warning("Blockstead could not check for updates: %s", exc)
            updates.write_state(
                config.data_dir,
                replace(
                    state,
                    last_checked_at=now,
                    last_error="Blockstead could not reach GitHub to check for updates.",
                ),
            )
            return update_status()

        app.state.update_check_failures = 0
        app.state.latest_commit = latest
        if installed_build.commit is None and state.baseline_commit is None:
            state = replace(state, baseline_commit=latest.commit)

        snapshot = manager.snapshot()
        running = snapshot["state"] in {"RUNNING", "STARTING", "STOPPING", "DEGRADED"}
        decision = updates.decide(
            behind=updates.is_behind(installed_build, latest, baseline=state.baseline_commit),
            auto=config.update_auto,
            capable=updates.update_capable(),
            server_running=running,
            players_online=await players_online_now() if running else None,
            failed=updates.failed_commit_suppressed(helper_status(), latest.commit, now=now),
        )
        state = replace(state, last_checked_at=now, last_error=None)

        if install and decision is updates.Decision.STOP_SERVER_FIRST:
            log.info("Stopping the empty Minecraft server so Blockstead can update.")
            resume_profile_id = app.state.active_profile_id
            if not isinstance(resume_profile_id, str):
                decision = updates.Decision.WAITING_FOR_PLAYERS
            else:
                state = replace(
                    state,
                    requested_at=None,
                    requested_attempt=None,
                    resume_profile_id=resume_profile_id,
                    resume_commit=latest.commit,
                )
                updates.write_state(config.data_dir, state)
                app.state.update_handoff_active = True
                try:
                    stopped = await manager.stop(timeout=GRACEFUL_STOP_TIMEOUT)
                except (InvalidTransition, OSError):
                    stopped = False
                except Exception:
                    app.state.update_handoff_active = False
                    updates.write_state(
                        config.data_dir,
                        replace(state, resume_profile_id=None, resume_commit=None),
                    )
                    raise
                if stopped:
                    app.state.active_profile_id = None
                    decision = updates.Decision.INSTALL
                else:
                    app.state.update_handoff_active = False
                    decision = updates.Decision.WAITING_FOR_PLAYERS
                    state = replace(state, resume_profile_id=None, resume_commit=None)
                    log.warning("The Minecraft server did not stop, so the update waits.")

        if install and decision is updates.Decision.INSTALL:
            state = queue_update(
                latest,
                state,
                resume_profile_id=(
                    state.resume_profile_id if state.resume_commit == latest.commit else None
                ),
            )

        app.state.update_decision = decision
        updates.write_state(config.data_dir, state)
        return update_status()

    async def check_for_update(*, install: bool = True) -> dict[str, object]:
        async with update_lock:
            return await _check_for_update(install=install)

    def next_update_delay() -> float:
        state = updates.read_state(config.data_dir)
        if update_install_in_progress() or state.resume_profile_id is not None:
            return config.update_status_poll_seconds
        if app.state.update_waiting_for_critical_operation:
            return config.update_wait_minutes * 60
        if app.state.update_decision is updates.Decision.WAITING_FOR_PLAYERS:
            return config.update_wait_minutes * 60
        if app.state.update_check_failures:
            retry_number = min(int(app.state.update_check_failures) - 1, 6)
            return float(
                min(
                    config.update_check_hours * 3600,
                    config.update_wait_minutes * 60 * (2**retry_number),
                )
            )
        status = helper_status()
        if (
            app.state.update_decision is updates.Decision.INSTALL
            and updates.status_completes_request(
                state,
                status,
                installed_commit=installed_build.commit,
                request_pending=updates.pending_request(config.data_dir) is not None,
            )
        ):
            return config.update_status_poll_seconds
        retry_delay = updates.retry_delay_seconds(
            status,
            now=datetime.now(timezone.utc),  # noqa: UP017
            normal_seconds=config.update_check_hours * 3600,
            minimum_seconds=config.update_wait_minutes * 60,
        )
        if retry_delay is not None:
            return retry_delay
        return config.update_check_hours * 3600

    async def update_loop() -> None:
        while True:
            try:
                await resume_server_after_update()
                if update_checks_run_here():
                    await check_for_update()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("The Blockstead update check stopped unexpectedly.")
            state = updates.read_state(config.data_dir)
            if not update_checks_run_here() and state.resume_profile_id is None:
                return
            try:
                await asyncio.wait_for(update_wakeup.wait(), timeout=next_update_delay())
            except TimeoutError:
                pass
            finally:
                update_wakeup.clear()

    def update_checks_run_here() -> bool:
        return config.update_auto and updates.update_capable()

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'"
        )
        response.headers["Cache-Control"] = (
            "no-store" if request.url.path.startswith("/api/") else "no-cache"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return error(
            422,
            "REQUEST_INVALID",
            "Some submitted information was invalid.",
            "Review the highlighted fields and try again.",
            fields=field_errors_from_request_validation(exc),
        )

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc, FieldValidationError):
            return error(
                exc.status_code, exc.code, str(exc.detail), exc.recovery, fields=exc.fields
            )
        code = {
            401: "AUTHENTICATION_REQUIRED",
            403: "REQUEST_FORBIDDEN",
            404: "NOT_FOUND",
            409: "OPERATION_CONFLICT",
            429: "LOGIN_RATE_LIMITED",
        }.get(exc.status_code, "REQUEST_FAILED")
        return error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Unhandled request error", exc_info=exc)
        return error(
            500,
            "INTERNAL_ERROR",
            "Blockstead could not complete that request.",
            "Try again. If it continues, review the application log.",
        )

    def viewer_path_allowed(path: str) -> bool:
        if path in {
            "/api/v1/auth/me",
            "/api/v1/auth/logout",
            "/api/v1/auth/password",
            "/api/v1/profiles",
            "/api/v1/server/state",
            "/api/v1/system/metrics",
            "/api/v1/schedules",
            "/api/v1/activity",
            "/api/v1/notifications",
            "/api/v1/notification-preferences",
        }:
            return True
        if re.fullmatch(
            r"/api/v1/profiles/[^/]+/(overview|players|players/roster|backups|world-care)",
            path,
        ):
            return True
        if re.fullmatch(r"/api/v1/activity/[^/]+/incident", path):
            return True
        return False

    def current(request: Request, db: Session) -> tuple[Administrator, LoginSession]:
        admin, session = authenticate_request(request, db)
        if admin.role == "viewer" and not viewer_path_allowed(request.url.path):
            raise HTTPException(403, "This read-only account cannot access that workspace.")
        return admin, session

    def mutation(request: Request, db: Session) -> Administrator:
        admin, session = current(request, db)
        require_mutation_security(request, session, config.origins)
        return require_role(admin)

    def backup_payload(record: BackupRecord, *, viewer: bool = False) -> dict[str, object]:
        def timestamp(value: datetime) -> str:
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)  # noqa: UP017
            return value.astimezone(timezone.utc).isoformat()  # noqa: UP017

        archive_available = bool(
            record.status == "completed"
            and record.file_name
            and (config.data_dir / "backups" / record.profile_id / record.file_name).is_file()
        )
        return {
            "id": record.id,
            "profile_id": record.profile_id,
            "status": record.status,
            "method": record.method,
            "trigger": record.trigger,
            "file_name": None if viewer else record.file_name,
            "size_bytes": record.size_bytes,
            "duration_ms": record.duration_ms,
            "sha256": None if viewer else record.sha256,
            "included_paths": (
                [] if viewer else json.loads(record.included_paths) if record.included_paths else []
            ),
            "archive_available": False if viewer else archive_available,
            "result": redact(record.result) if viewer else record.result,
            "created_at": timestamp(record.created_at),
            "completed_at": timestamp(record.completed_at) if record.completed_at else None,
        }

    def configured_backup_destinations(profile: Profile) -> list[str]:
        try:
            values = json.loads(profile.backup_destinations or "[]")
        except (TypeError, json.JSONDecodeError):
            return []
        return [value for value in values if isinstance(value, str)]

    def refresh_profile_facts(profiles: list[Profile], db: Session) -> None:
        changed = False
        for profile in profiles:
            try:
                folder = canonical_child(Path(profile.server_directory), config.server_root)
                detected = scan_server(folder, config.server_root)
            except (ValueError, OSError):
                continue
            if detected.distribution != "unknown" and profile.distribution != detected.distribution:
                profile.distribution = detected.distribution
                changed = True
            if (
                detected.minecraft_version
                and profile.minecraft_version != detected.minecraft_version
            ):
                profile.minecraft_version = detected.minecraft_version
                changed = True
            if profile.is_fixture != detected.is_fixture:
                profile.is_fixture = detected.is_fixture
                changed = True
        if changed:
            db.commit()

    def overlapping_profiles(
        directory: Path,
        db: Session,
        *,
        exclude_profile_id: str | None = None,
    ) -> list[tuple[Profile, Path]]:
        root = config.server_root.resolve(strict=False)
        matches: list[tuple[Profile, Path]] = []
        for other in db.scalars(select(Profile)).all():
            if other.id == exclude_profile_id:
                continue
            try:
                other_directory = Path(other.server_directory).resolve(strict=False)
            except OSError:
                continue
            if other_directory == root:
                continue
            if directory_overlap(directory, other_directory):
                matches.append((other, other_directory))
        return matches

    def refuse_profile_overlap(directory: Path, db: Session) -> None:
        conflicts = overlapping_profiles(directory, db)
        if not conflicts:
            return
        conflict = conflicts[0][0]
        raise HTTPException(
            409,
            (
                f"That folder overlaps the managed server {conflict.name}. "
                "Choose a separate folder so one profile cannot change another server's files."
            ),
        )

    def profile_directory(profile_id: str, db: Session) -> Path:
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        try:
            directory = canonical_child(Path(profile.server_directory), config.server_root)
        except (ValueError, OSError) as exc:
            raise HTTPException(
                409,
                (
                    "This profile does not point to an individual server folder inside the "
                    "allowed server root. Remove the profile record without deleting files, "
                    "then import the individual server folder."
                ),
            ) from exc
        conflicts = overlapping_profiles(directory, db, exclude_profile_id=profile.id)
        if any(directory == other or directory in other.parents for _, other in conflicts):
            raise HTTPException(
                409,
                (
                    "This profile folder contains or duplicates another managed server folder. "
                    "Remove the overlapping profile record without deleting files before "
                    "continuing."
                ),
            )
        return directory

    def command_provider_context(
        profile_id: str, db: Session
    ) -> tuple[Profile, ExtensionsView, dict[str, str]]:
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        directory = profile_directory(profile_id, db)
        view = read_extensions(directory, profile.distribution)
        info = DISTRIBUTIONS.get(profile.distribution, DISTRIBUTIONS["unknown"])
        if info.extension_directory is None:
            return profile, view, {}
        extension_dir = directory / info.extension_directory
        try:
            origins = load_origin_map(extension_dir)
        except OriginRegistryError:
            origins = {}
        origin_project_ids = {
            file_name: origin.project_id
            for file_name, origin in origins.items()
            if origin.project_id
        }
        return profile, view, origin_project_ids

    def require_server_stopped() -> None:
        if manager.state.value not in {"STOPPED", "CRASHED"}:
            raise HTTPException(409, "Stop the server before changing mods or configuration.")

    def verify_protection_point(
        profile_id: str,
        backup_id: str,
        created_at: datetime,
        file_name: str,
        manifest_name: str,
        expected_sha256: str | None,
        size_bytes: int | None,
    ) -> BackupPoint:
        try:
            verify_backup_archive(
                config.data_dir,
                profile_id,
                file_name,
                manifest_name,
                expected_sha256,
            )
        except (RestoreError, OSError) as exc:
            return BackupPoint(
                id=backup_id,
                created_at=created_at,
                verified=False,
                problem=str(exc),
                size_bytes=size_bytes,
            )
        return BackupPoint(
            id=backup_id, created_at=created_at, verified=True, size_bytes=size_bytes
        )

    def pending_restart_for(profile: Profile, db: Session) -> tuple[bool, str]:
        started_at = manager.started_at
        if started_at is None or app.state.active_profile_id != profile.id:
            return False, "The server is stopped, so nothing is waiting for a restart."
        recent = db.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.profile_id == profile.id,
                AuditEvent.category.in_(RESTART_PENDING_CATEGORIES),
                AuditEvent.result.in_(("success", "accepted")),
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(20)
        ).all()
        event = next(
            (
                candidate
                for candidate in recent
                if (
                    candidate.created_at.replace(tzinfo=timezone.utc)  # noqa: UP017
                    if candidate.created_at.tzinfo is None
                    else candidate.created_at
                )
                > started_at
            ),
            None,
        )
        if event is None:
            return False, "No saved change is waiting for a restart on this running server."
        return True, (
            f"A change saved after this server started is still waiting for a restart: "
            f"{event.safe_detail}"
        )

    async def diagnostics_payload(
        db: Session, *, focus_event: AuditEvent | None = None
    ) -> dict[str, object]:
        public_ip = await app.state.public_ip_discovery.discover()
        snapshot = manager.snapshot()
        active_profile_id = app.state.active_profile_id
        state = str(snapshot["state"])
        if state.startswith("ProcessState."):
            state = state.removeprefix("ProcessState.")
        if isinstance(active_profile_id, str) and state in {"RUNNING", "DEGRADED"}:
            active_profile = db.get(Profile, active_profile_id)
            if active_profile is not None:
                try:
                    directory = canonical_child(
                        Path(active_profile.server_directory), config.server_root
                    )
                except (OSError, ValueError):
                    pass
                else:
                    probe = await minecraft_status_probe(read_properties(directory))
                    remember_status_probe(active_profile_id, cast(dict[str, object], probe))
        return build_report(
            config=config,
            buffer=diagnostics,
            server={**snapshot, "profile_id": active_profile_id},
            static_dir=resolve_static_dir(config.static_dir),
            db=db,
            focus_event=focus_event,
            public_ip=public_ip,
            status_probes=dict(app.state.minecraft_status_probes),
        )

    ctx = AppContext(
        app=app,
        config=config,
        factory=factory,
        manager=manager,
        events=events,
        limiter=limiter,
        diagnostics=diagnostics,
        http_client=http_client,
        public_ip_discovery=public_ip_discovery,
        scheduler=scheduler,
        installed_build=installed_build,
        update_lock=update_lock,
        update_wakeup=update_wakeup,
        performance_lock=performance_lock,
        discord_pairing_lock=discord_pairing_lock,
        relay_wakeup=relay_wakeup,
        relay_identity=relay_identity,
        relay_environment_managed=relay_environment_managed,
        relay_pending_status=relay_pending_status,
        discord_refresh_times=discord_refresh_times,
        restoring_profiles=restoring_profiles,
        extracting_profiles=extracting_profiles,
        recovery_drill_profiles=recovery_drill_profiles,
        diagnostic_capture_profiles=diagnostic_capture_profiles,
        reviewed_cleanup_plans=reviewed_cleanup_plans,
        critical_update_operations=critical_update_operations,
        get_db=get_db,
        current=current,
        mutation=mutation,
        display_roots=display_roots,
        backup_payload=backup_payload,
        configured_backup_destinations=configured_backup_destinations,
        overlapping_profiles=overlapping_profiles,
        refuse_profile_overlap=refuse_profile_overlap,
        refresh_profile_facts=refresh_profile_facts,
        profile_directory=profile_directory,
        eula_accepted=eula_accepted,
        launch_spec=launch_spec,
        start_profile=start_profile,
        update_install_in_progress=update_install_in_progress,
        critical_update_operation_in_progress=critical_update_operation_in_progress,
        update_status=update_status,
        queue_update=queue_update,
        check_for_update=check_for_update,
        players_online_now=players_online_now,
        remember_status_probe=remember_status_probe,
        collect_metric_sample=collect_metric_sample,
        verify_protection_point=verify_protection_point,
        command_provider_context=command_provider_context,
        require_server_stopped=require_server_stopped,
        queue_alerts=queue_alerts,
        diagnostics_payload=diagnostics_payload,
        pending_restart_for=pending_restart_for,
        sample_performance=sample_performance,
        crash_restart_attempts=crash_restart_attempts,
        crash_loop_halted=crash_loop_halted,
    )
    app.state.app_context = ctx

    background_crash_tasks: set[asyncio.Task[None]] = set()

    async def run_crash_auto_restart(
        profile_id: str, attempt_number: int, max_retries: int, delay: float
    ) -> None:
        try:
            await asyncio.sleep(delay)
            async with update_lock:
                if (
                    update_install_in_progress()
                    or profile_id in restoring_profiles
                    or profile_id in ctx.crash_loop_halted
                ):
                    return
                if (
                    manager.snapshot()["state"] != ProcessState.CRASHED
                    or app.state.active_profile_id != profile_id
                ):
                    return
                with factory() as db:
                    profile = db.get(Profile, profile_id)
                    admin_id = db.scalar(
                        select(Administrator.id).order_by(Administrator.created_at)
                    )
                    if profile is None or not profile.auto_restart_on_crash:
                        return
                    profile_name = profile.name
                    try:
                        await start_profile(profile, "normal")
                    except (InvalidTransition, HTTPException) as exc:
                        if admin_id is not None:
                            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                            db.add(
                                AuditEvent(
                                    admin_id=admin_id,
                                    profile_id=profile.id,
                                    category="crash_auto_restart",
                                    result="failed",
                                    safe_detail=(
                                        f"Automatic restart attempt {attempt_number}/{max_retries}"
                                        f" failed for {profile_name}: {detail}"
                                    ),
                                )
                            )
                            db.commit()
                        return
                    if admin_id is not None:
                        db.add(
                            AuditEvent(
                                admin_id=admin_id,
                                profile_id=profile.id,
                                category="crash_auto_restart",
                                result="accepted",
                                safe_detail=(
                                    f"Automatically restarted {profile_name} after crash "
                                    f"(attempt {attempt_number}/{max_retries})"
                                ),
                            )
                        )
                        db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Crash auto-restart task failed for profile %s", profile_id)

    async def handle_server_crash(profile_id: str | None, reason: str) -> None:
        with factory() as db:
            admin_id = db.scalar(select(Administrator.id).order_by(Administrator.created_at))
            if admin_id is not None:
                db.add(
                    AuditEvent(
                        admin_id=admin_id,
                        profile_id=profile_id,
                        category="server_crash",
                        result="failed",
                        safe_detail=reason,
                    )
                )
                db.commit()
            if (
                not isinstance(profile_id, str)
                or profile_id in restoring_profiles
                or update_install_in_progress()
            ):
                return
            profile = db.get(Profile, profile_id)
            if profile is None or not profile.auto_restart_on_crash:
                return
            profile_name = profile.name
            max_retries = max(1, min(5, int(profile.auto_restart_max_retries)))

        now = time.monotonic()
        window_start = now - 600.0
        attempts = [
            ts for ts in ctx.crash_restart_attempts.get(profile_id, []) if ts >= window_start
        ]
        if len(attempts) >= max_retries:
            ctx.crash_restart_attempts[profile_id] = attempts
            ctx.crash_loop_halted.add(profile_id)
            with factory() as db:
                admin_id = db.scalar(select(Administrator.id).order_by(Administrator.created_at))
                if admin_id is not None:
                    db.add(
                        AuditEvent(
                            admin_id=admin_id,
                            profile_id=profile_id,
                            category="crash_auto_restart",
                            result="halted",
                            safe_detail=(
                                f"Paused automatic crash restarts for {profile_name} after "
                                f"{max_retries} crashes within 10 minutes."
                            ),
                        )
                    )
                    db.commit()
            events.publish(
                "server_state",
                {
                    **manager.snapshot(),
                    "profile_id": profile_id,
                    "auto_restart_halted": True,
                },
            )
            return

        attempt_number = len(attempts) + 1
        attempts.append(now)
        ctx.crash_restart_attempts[profile_id] = attempts
        base_delay = float(getattr(app.state, "crash_restart_base_delay_seconds", 5.0))
        delay = min(60.0, max(0.0, base_delay) * (2 ** (attempt_number - 1)))
        prior = ctx.crash_watchdog_task
        if prior is not None and not prior.done():
            prior.cancel()
        ctx.crash_watchdog_profile_id = profile_id
        ctx.crash_watchdog_task = asyncio.create_task(
            run_crash_auto_restart(profile_id, attempt_number, max_retries, delay)
        )

    def on_process_state_change(
        previous: ProcessState, target: ProcessState, reason: str
    ) -> None:
        snapshot = manager.snapshot()
        active_profile = app.state.active_profile_id or snapshot.get("profile_id")
        events.publish(
            "server_state",
            {
                **snapshot,
                "profile_id": active_profile,
            },
        )
        if target == ProcessState.CRASHED and previous != ProcessState.CRASHED:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            pid = active_profile if isinstance(active_profile, str) else None
            task = loop.create_task(handle_server_crash(pid, reason))
            background_crash_tasks.add(task)
            task.add_done_callback(background_crash_tasks.discard)

    manager.add_state_listener(on_process_state_change)

    from .routes import (
        auth,
        backups,
        extensions,
        maintenance,
        profiles,
        server_runtime,
        settings_files,
        system_integrations,
    )

    for module in (
        auth,
        profiles,
        backups,
        extensions,
        maintenance,
        server_runtime,
        settings_files,
        system_integrations,
    ):
        app.include_router(module.register(ctx))

    static_dir = resolve_static_dir(config.static_dir)
    if static_dir is None:
        log.warning(
            "The built dashboard was not found; serving the API only. "
            "Build frontend/dist or set BLOCKSTEAD_STATIC_DIR."
        )
    else:
        app.mount("/", SpaStaticFiles(directory=static_dir, html=True), name="frontend")
    return app


app = create_app()
