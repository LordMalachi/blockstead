"""System metrics, activity, notifications, Discord, diagnostics, and updates routes."""

import json
import logging
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, cast

import httpx
import psutil
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import app as app_mod
from .. import updates
from ..activity import (
    incident_payload,
    list_activity,
    preferences_for,
    preferences_payload,
    recovery_path,
)
from ..app_context import (
    AppContext,
    discord_event_time,
    discord_json_list,
    discord_snowflake,
    utc_timestamp,
)
from ..discord_bot import discord_configuration
from ..discord_relay import RelayError, RelayIdentity, relay_configuration
from ..import_scan import directory_overlap
from ..models import (
    AppSecret,
    AuditEvent,
    AutomationRun,
    BackupRecord,
    DiscordConnection,
    DiscordPairing,
    NotificationDelivery,
    NotificationIntegration,
    Profile,
)
from ..notification_integrations import (
    WebhookValidationError,
    safe_payload,
    send_discord,
    serialize_payload,
)
from ..schemas import (
    DiscordConnectionUpdateRequest,
    DiscordPairingCreateRequest,
    NotificationIntegrationRequest,
    NotificationIntegrationToggleRequest,
    NotificationPreferencesRequest,
)
from ..security import digest, require_role

log = logging.getLogger("blockstead.api")


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/system/metrics")
    def system_metrics(request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(str(ctx.config.data_dir))
        process: dict[str, object] = {"uptime_seconds": None, "memory_bytes": None}
        pid = ctx.manager.snapshot()["pid"]
        if isinstance(pid, int):
            try:
                process["memory_bytes"] = psutil.Process(pid).memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            if ctx.manager.started_at is not None:
                now = datetime.now(timezone.utc)  # noqa: UP017
                process["uptime_seconds"] = max(
                    0.0, (now - ctx.manager.started_at).total_seconds()
                )
        return {
            "cpu_percent": psutil.cpu_percent(interval=None),
            "memory": {
                "total_bytes": memory.total,
                "used_bytes": memory.used,
                "percent": memory.percent,
            },
            "disk": {"total_bytes": disk.total, "used_bytes": disk.used, "percent": disk.percent},
            "process": process,
            "storage": {
                "data_dir": ctx.config.host_data_dir_display or str(ctx.config.data_dir),
                "server_root": ctx.config.host_server_root_display or str(ctx.config.server_root),
            },
        }

    @router.get("/api/v1/activity")
    def activity_feed(
        request: Request,
        db: Db,
        profile_id: str | None = None,
        category: str | None = None,
        result: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, object]:
        ctx.current(request, db)
        if limit < 1 or limit > 100 or offset < 0:
            raise HTTPException(422, "Activity pagination is outside the supported range.")
        if profile_id is not None and db.get(Profile, profile_id) is None:
            raise HTTPException(404, "That server profile was not found.")
        return list_activity(
            db,
            profile_id=profile_id,
            group=category,
            result=result,
            limit=limit,
            offset=offset,
        )

    @router.get("/api/v1/activity/{event_id}/report")
    async def activity_report(event_id: str, request: Request, db: Db) -> Response:
        ctx.current(request, db)
        event = db.get(AuditEvent, event_id)
        if event is None:
            raise HTTPException(404, "That activity event was not found.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")  # noqa: UP017
        report = await ctx.diagnostics_payload(db, focus_event=event)
        return Response(
            content=json.dumps(report, indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="blockstead-event-{event.id[:8]}-{stamp}.json"'
                )
            },
        )

    @router.get("/api/v1/activity/{event_id}/incident")
    def activity_incident(event_id: str, request: Request, db: Db) -> dict[str, object]:
        admin, _ = ctx.current(request, db)
        event = db.get(AuditEvent, event_id)
        if event is None:
            raise HTTPException(404, "That activity event was not found.")
        log_entries = [
            {
                "at": entry.get("at"),
                "level": entry.get("level"),
                "logger": app_mod.redact(str(entry.get("logger") or "blockstead")),
                "message": app_mod.redact(str(entry.get("message") or "")),
            }
            for entry in ctx.diagnostics.window(event.created_at)
        ]
        result = incident_payload(db, anchor=event, log_entries=log_entries)
        if admin.role == "viewer":
            result["log_context"] = {
                "detail": (
                    "Raw log context and downloadable reports are available to the owner only."
                ),
                "entries": [],
            }
            cast(dict[str, object], result["anchor"])["report_url"] = ""
        return result

    def integration_payload(integration: NotificationIntegration) -> dict[str, object]:
        return {
            "id": integration.id,
            "kind": integration.kind,
            "enabled": integration.enabled,
            "webhook_configured": True,
            "webhook_display": "https://discord.com/api/webhooks/••••••••",
            "created_at": integration.created_at.astimezone(UTC).isoformat(),
            "updated_at": integration.updated_at.astimezone(UTC).isoformat(),
        }

    def discord_pairing_payload(
        pairing: DiscordPairing, profile: Profile | None
    ) -> dict[str, object]:
        expires_at = pairing.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)  # noqa: UP017
        status = pairing.status
        if status == "pending" and expires_at <= datetime.now(UTC):
            status = "expired"
        return {
            "id": pairing.id,
            "profile_id": pairing.profile_id,
            "profile_name": profile.name if profile else "Unknown profile",
            "relay_pairing_id": pairing.relay_pairing_id,
            "status": status,
            "expires_at": expires_at.astimezone(UTC).isoformat(),  # noqa: UP017
            "claimed": pairing.claimed_at is not None,
            "claimed_application_id": pairing.claimed_application_id,
            "claimed_guild_id": pairing.claimed_guild_id,
            "claimed_channel_id": pairing.claimed_channel_id,
            "claimed_user_id": pairing.claimed_user_id,
            "claimed_role_ids": discord_json_list(pairing.claimed_role_ids),
            "claimed_at": utc_timestamp(pairing.claimed_at),
            "confirmed_at": utc_timestamp(pairing.confirmed_at),
        }

    def discord_connection_payload(
        connection: DiscordConnection, profile: Profile | None
    ) -> dict[str, object]:
        active_connector = getattr(ctx.app.state, "relay_connector", None)
        return {
            "id": connection.id,
            "profile_id": connection.profile_id,
            "profile_name": profile.name if profile else "Unknown profile",
            "application_id": connection.application_id,
            "guild_id": connection.guild_id,
            "channel_id": connection.channel_id,
            "owner_user_id": connection.owner_user_id,
            "authorized_user_ids": discord_json_list(connection.authorized_user_ids)
            or [connection.owner_user_id],
            "authorized_role_ids": discord_json_list(connection.authorized_role_ids),
            "enabled": connection.enabled,
            "share_address": connection.share_address,
            "publish_address": connection.publish_address,
            "status_message_configured": connection.status_message_id is not None,
            "last_delivery_result": connection.last_delivery_result,
            "last_delivery_at": utc_timestamp(connection.last_delivery_at),
            "last_delivery_detail": connection.last_delivery_detail,
            "last_heartbeat_at": utc_timestamp(connection.last_heartbeat_at),
            "relay_connection_id": connection.relay_connection_id,
            "relay_connected": (
                active_connector.connected if active_connector is not None else False
            ),
            "last_relay_heartbeat_at": utc_timestamp(connection.last_relay_heartbeat_at),
            "created_at": utc_timestamp(connection.created_at),
            "updated_at": utc_timestamp(connection.updated_at),
        }

    @router.get("/api/v1/notification-integrations")
    def list_notification_integrations(request: Request, db: Db) -> list[dict[str, object]]:
        owner = require_role(ctx.current(request, db)[0])
        return [
            integration_payload(item)
            for item in db.scalars(
                select(NotificationIntegration)
                .where(NotificationIntegration.admin_id == owner.id)
                .order_by(NotificationIntegration.created_at)
            ).all()
        ]

    @router.get("/api/v1/discord/status")
    def discord_bot_status(request: Request, db: Db) -> dict[str, object]:
        owner = require_role(ctx.current(request, db)[0])
        discord_config = discord_configuration(ctx.config)
        active_connector = getattr(ctx.app.state, "relay_connector", None)
        relay_online = bool(active_connector is not None and active_connector.connected)
        discord_online = bool(ctx.app.state.discord_online)
        valid_application = bool(
            discord_config.get("application_id")
            and discord_config.get("application_error") is None
        )
        relay_config = relay_configuration(ctx.config)
        relay_configured = bool(relay_config.get("configured"))
        configuration = {
            **discord_config,
            **relay_config,
            "relay_configured": relay_configured,
            "relay_url": relay_config.get("url"),
            "relay_online": relay_online,
            "discord_online": discord_online,
            "bot_ready": (
                valid_application and relay_configured and relay_online and discord_online
            ),
            "legacy_token_present": bool(ctx.config.discord_bot_token),
            "connector_environment_managed": ctx.relay_environment_managed,
        }
        pairings = db.scalars(
            select(DiscordPairing)
            .where(DiscordPairing.admin_id == owner.id)
            .order_by(DiscordPairing.created_at.desc())
            .limit(10)
        ).all()
        connections = db.scalars(
            select(DiscordConnection)
            .where(DiscordConnection.admin_id == owner.id)
            .order_by(DiscordConnection.created_at)
        ).all()
        return {
            **configuration,
            "pairings": [
                discord_pairing_payload(item, db.get(Profile, item.profile_id))
                for item in pairings
            ],
            "connections": [
                discord_connection_payload(item, db.get(Profile, item.profile_id))
                for item in connections
            ],
        }

    @router.post("/api/v1/discord/pairings", status_code=201)
    def create_discord_pairing(
        payload: DiscordPairingCreateRequest, request: Request, db: Db
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        active_client = getattr(ctx.app.state, "relay_client", None)
        configuration = relay_configuration(ctx.config)
        if not configuration["configured"]:
            raise HTTPException(
                409,
                "Configure the Discord relay URL and start the host connector before "
                "creating a pairing.",
            )
        if active_client is None:
            raise HTTPException(
                503, "The Blockstead host is not connected to the Discord relay yet."
            )
        profile = db.get(Profile, payload.profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        existing = db.scalar(
            select(DiscordConnection).where(
                DiscordConnection.admin_id == owner.id,
                DiscordConnection.profile_id == profile.id,
            )
        )
        if existing is not None:
            raise HTTPException(
                409,
                "That profile already has a Discord connection; re-enable or revoke it first.",
            )
        now = datetime.now(UTC)
        for previous in db.scalars(
            select(DiscordPairing).where(
                DiscordPairing.admin_id == owner.id,
                DiscordPairing.profile_id == profile.id,
                DiscordPairing.status == "pending",
            )
        ).all():
            previous.status = "replaced"
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(12))
        pairing = DiscordPairing(
            admin_id=owner.id,
            profile_id=profile.id,
            code_hash=digest(code),
            expires_at=now + timedelta(minutes=10),
        )
        try:
            remote = active_client.register_pairing(profile.id, profile.name, code)
        except RelayError as exc:
            raise HTTPException(
                503, "The Discord relay is unavailable; try again shortly."
            ) from exc
        remote_id = remote.get("id")
        if not isinstance(remote_id, str):
            raise HTTPException(503, "The Discord relay returned an invalid pairing response.")
        pairing.relay_pairing_id = remote_id
        db.add(pairing)
        db.add(
            AuditEvent(
                admin_id=owner.id,
                profile_id=profile.id,
                category="discord_pairing",
                result="created",
                safe_detail="Created a short-lived Discord pairing code.",
            )
        )
        db.commit()
        return {
            **discord_pairing_payload(pairing, profile),
            "code": code,
            "detail": (
                "Enter this code with /blockstead pair in the Discord channel you want to connect."
            ),
        }

    @router.post("/api/v1/discord/pairings/{pairing_id}/confirm")
    def confirm_discord_pairing(pairing_id: str, request: Request, db: Db) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        active_client = getattr(ctx.app.state, "relay_client", None)
        pairing = db.get(DiscordPairing, pairing_id)
        if pairing is None or pairing.admin_id != owner.id:
            raise HTTPException(404, "That Discord pairing was not found.")
        expires_at = pairing.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)  # noqa: UP017
        if pairing.status != "pending" or expires_at <= datetime.now(UTC):
            if pairing.status == "pending":
                pairing.status = "expired"
                db.commit()
            raise HTTPException(409, "That pairing is no longer awaiting confirmation.")
        if active_client is None or not pairing.relay_pairing_id:
            raise HTTPException(
                503, "The Blockstead host is not connected to the Discord relay yet."
            )
        if not all(
            isinstance(value, str) and value
            for value in (
                pairing.claimed_application_id,
                pairing.claimed_guild_id,
                pairing.claimed_channel_id,
                pairing.claimed_user_id,
            )
        ):
            raise HTTPException(
                409, "Use /blockstead pair in Discord before confirming this pairing."
            )
        profile = db.get(Profile, pairing.profile_id)
        if profile is None:
            raise HTTPException(404, "The paired Blockstead profile no longer exists.")
        connection = db.scalar(
            select(DiscordConnection).where(DiscordConnection.profile_id == profile.id)
        )
        channel_connection = db.scalar(
            select(DiscordConnection).where(
                DiscordConnection.application_id == pairing.claimed_application_id,
                DiscordConnection.guild_id == pairing.claimed_guild_id,
                DiscordConnection.channel_id == pairing.claimed_channel_id,
            )
        )
        if channel_connection is not None and channel_connection.profile_id != profile.id:
            raise HTTPException(
                409,
                "That Discord channel is already assigned to another Blockstead profile. "
                "Use a separate channel for each Minecraft server.",
            )
        remote_payload: Mapping[str, object] = {}
        try:
            remote = active_client.confirm_pairing(pairing.relay_pairing_id)
        except RelayError as exc:
            raise HTTPException(
                503, "The Discord relay could not confirm this pairing."
            ) from exc
        remote_payload = remote
        raw_relay_connection_id = remote.get("id")
        if not isinstance(raw_relay_connection_id, str):
            raise HTTPException(
                503, "The Discord relay returned an invalid connection response."
            )
        relay_connection_id = raw_relay_connection_id
        claimed_application_id = pairing.claimed_application_id
        claimed_guild_id = pairing.claimed_guild_id
        claimed_channel_id = pairing.claimed_channel_id
        claimed_user_id = pairing.claimed_user_id
        if not (
            claimed_application_id and claimed_guild_id and claimed_channel_id and claimed_user_id
        ):
            raise HTTPException(
                409, "Use /blockstead pair in Discord before confirming this pairing."
            )
        if any(
            remote_payload.get(key) != expected
            for key, expected in (
                ("protocol_version", 1),
                ("installation_id", ctx.relay_identity.installation_id),
                ("connection_id", relay_connection_id),
                ("profile_id", profile.id),
                ("application_id", claimed_application_id),
                ("guild_id", claimed_guild_id),
                ("channel_id", claimed_channel_id),
            )
        ):
            raise HTTPException(503, "The Discord relay returned an invalid connection binding.")
        remote_users = remote_payload.get("authorized_user_ids")
        authorized_user_ids = (
            [item for item in remote_users if discord_snowflake(item) is not None]
            if isinstance(remote_users, list)
            and len(remote_users) <= 64
            and all(discord_snowflake(item) is not None for item in remote_users)
            else []
        )
        authorized_user_ids = list(dict.fromkeys(authorized_user_ids))
        authorized_user_ids = [
            claimed_user_id,
            *(item for item in authorized_user_ids if item != claimed_user_id),
        ]
        remote_roles = remote_payload.get("authorized_role_ids")
        authorized_role_ids = (
            [item for item in remote_roles if discord_snowflake(item) is not None]
            if isinstance(remote_roles, list)
            and len(remote_roles) <= 64
            and all(discord_snowflake(item) is not None for item in remote_roles)
            else []
        )
        authorized_role_ids = list(dict.fromkeys(authorized_role_ids))
        status_message_id = discord_snowflake(remote_payload.get("status_message_id"))
        last_delivery_result = remote_payload.get("last_delivery_result")
        last_delivery_at = discord_event_time(remote_payload.get("last_delivery_at"))
        if last_delivery_result not in {"delivered", "failed"} or last_delivery_at is None:
            last_delivery_result = None
            last_delivery_at = None
        last_delivery_detail = (
            "Status message delivered."
            if last_delivery_result == "delivered"
            else "Status message delivery failed."
            if last_delivery_result == "failed"
            else None
        )
        remote_share = remote_payload.get("share_address") is True
        remote_publish = remote_payload.get("publish_address") is True
        if remote_publish and not remote_share:
            raise HTTPException(503, "The Discord relay returned invalid address settings.")
        if connection is None:
            connection = DiscordConnection(
                admin_id=owner.id,
                profile_id=profile.id,
                application_id=claimed_application_id,
                guild_id=claimed_guild_id,
                channel_id=claimed_channel_id,
                owner_user_id=claimed_user_id,
                authorized_user_ids=json.dumps(authorized_user_ids, separators=(",", ":")),
                authorized_role_ids=json.dumps(authorized_role_ids, separators=(",", ":")),
                share_address=remote_share,
                publish_address=remote_publish,
                status_message_id=status_message_id,
                last_delivery_result=cast(str | None, last_delivery_result),
                last_delivery_at=last_delivery_at,
                last_delivery_detail=last_delivery_detail,
                relay_connection_id=relay_connection_id,
            )
            db.add(connection)
            db.flush()
        else:
            connection.admin_id = owner.id
            connection.application_id = claimed_application_id
            connection.guild_id = claimed_guild_id
            connection.channel_id = claimed_channel_id
            connection.owner_user_id = claimed_user_id
            connection.authorized_user_ids = json.dumps(
                authorized_user_ids, separators=(",", ":")
            )
            connection.authorized_role_ids = json.dumps(
                authorized_role_ids, separators=(",", ":")
            )
            connection.share_address = remote_share
            connection.publish_address = remote_publish
            connection.status_message_id = status_message_id
            connection.last_delivery_result = cast(str | None, last_delivery_result)
            connection.last_delivery_at = last_delivery_at
            connection.last_delivery_detail = last_delivery_detail
            connection.enabled = True
            connection.relay_connection_id = relay_connection_id
            connection.updated_at = datetime.now(UTC)
        pairing.status = "confirmed"
        pairing.confirmed_at = datetime.now(UTC)
        db.add(
            AuditEvent(
                admin_id=owner.id,
                profile_id=profile.id,
                category="discord_pairing",
                result="confirmed",
                safe_detail="Confirmed a Discord channel pairing.",
            )
        )
        db.commit()
        return discord_connection_payload(connection, profile)

    @router.post("/api/v1/discord/connections/{connection_id}/status")
    def update_discord_connection(
        connection_id: str,
        payload: DiscordConnectionUpdateRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        active_client = getattr(ctx.app.state, "relay_client", None)
        connection = db.get(DiscordConnection, connection_id)
        if connection is None or connection.admin_id != owner.id:
            raise HTTPException(404, "That Discord connection was not found.")
        if (
            payload.enabled is None
            and payload.share_address is None
            and payload.publish_address is None
            and payload.authorized_user_ids is None
            and payload.authorized_role_ids is None
        ):
            raise HTTPException(422, "Provide a Discord connection change.")
        if (
            payload.authorized_user_ids is not None
            and connection.owner_user_id not in payload.authorized_user_ids
        ):
            raise HTTPException(422, "The pairing owner must remain an approved Discord user.")
        if active_client is None or connection.relay_connection_id is None:
            raise HTTPException(
                503, "The Blockstead host is not connected to the Discord relay yet."
            )
        resulting_share = (
            payload.share_address
            if payload.share_address is not None
            else connection.share_address
        )
        resulting_publish = (
            payload.publish_address
            if payload.publish_address is not None
            else connection.publish_address
        )
        if payload.share_address is False:
            resulting_publish = False
        if resulting_publish and not resulting_share:
            raise HTTPException(
                422, "Persistent address publication requires address sharing."
            )
        changes = {
            key: value
            for key, value in {
                "enabled": payload.enabled,
                "share_address": payload.share_address,
                "publish_address": (
                    False if payload.share_address is False else payload.publish_address
                ),
                "authorized_user_ids": payload.authorized_user_ids,
                "authorized_role_ids": payload.authorized_role_ids,
            }.items()
            if value is not None
        }
        try:
            active_client.update_connection(connection.relay_connection_id, **changes)
        except RelayError as exc:
            raise HTTPException(
                503, "The Discord relay could not update this connection."
            ) from exc
        if payload.enabled is not None:
            connection.enabled = payload.enabled
        if payload.publish_address is not None:
            connection.publish_address = payload.publish_address
        if payload.share_address is not None:
            connection.share_address = payload.share_address
        if not connection.share_address:
            connection.publish_address = False
            connection.last_status_payload = "{}"
        if payload.authorized_user_ids is not None:
            connection.authorized_user_ids = json.dumps(
                payload.authorized_user_ids, separators=(",", ":")
            )
        if payload.authorized_role_ids is not None:
            connection.authorized_role_ids = json.dumps(
                payload.authorized_role_ids, separators=(",", ":")
            )
        connection.updated_at = datetime.now(UTC)
        if connection.enabled:
            ctx.relay_pending_status.add((connection.id, connection.profile_id))
            ctx.relay_wakeup.set()
        profile = db.get(Profile, connection.profile_id)
        db.add(
            AuditEvent(
                admin_id=owner.id,
                profile_id=connection.profile_id,
                category="discord_connection",
                result="updated",
                safe_detail="Updated Discord connection sharing settings.",
            )
        )
        db.commit()
        return discord_connection_payload(connection, profile)

    @router.delete("/api/v1/discord/connections/{connection_id}")
    def revoke_discord_connection(connection_id: str, request: Request, db: Db) -> Response:
        owner = ctx.mutation(request, db)
        active_client = getattr(ctx.app.state, "relay_client", None)
        connection = db.get(DiscordConnection, connection_id)
        if connection is None or connection.admin_id != owner.id:
            raise HTTPException(404, "That Discord connection was not found.")
        if active_client is None or connection.relay_connection_id is None:
            raise HTTPException(
                503, "The Blockstead host is not connected to the Discord relay yet."
            )
        try:
            active_client.revoke_connection(connection.relay_connection_id)
        except RelayError as exc:
            raise HTTPException(
                503, "The Discord relay could not revoke this connection."
            ) from exc
        profile_id = connection.profile_id
        db.delete(connection)
        db.add(
            AuditEvent(
                admin_id=owner.id,
                profile_id=profile_id,
                category="discord_connection",
                result="revoked",
                safe_detail="Revoked a Discord status connection.",
            )
        )
        db.commit()
        return Response(status_code=204)

    @router.post("/api/v1/discord/connector/rotate")
    async def rotate_discord_connector(request: Request, db: Db) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        active_client = getattr(ctx.app.state, "relay_client", None)
        active_connector = getattr(ctx.app.state, "relay_connector", None)
        if ctx.relay_environment_managed:
            raise HTTPException(
                409,
                "This Discord connector is managed by deployment settings; rotate it there.",
            )
        if active_client is None:
            raise HTTPException(
                503, "The Blockstead host is not connected to the Discord relay yet."
            )
        if active_connector is None or not active_connector.connected:
            raise HTTPException(
                503,
                "The Discord connector must complete its current relay handshake before rotation.",
            )
        old_identity = ctx.relay_identity
        replacement = RelayIdentity(old_identity.installation_id, secrets.token_urlsafe(48))
        try:
            active_client.prepare_rotation(replacement.connector_secret, ttl_seconds=600)
        except RelayError as exc:
            raise HTTPException(
                503, "The Discord relay could not prepare connector rotation."
            ) from exc
        staged_replacement = False
        try:
            app_mod.persist_relay_identity(ctx.config.data_dir, replacement)
            staged_replacement = True
            if active_connector is not None:
                await active_connector.replace_identity(replacement)
            active_client.replace_identity(replacement)
            ctx.relay_identity = replacement
            ctx.config.discord_relay_installation_id = replacement.installation_id
            ctx.config.discord_relay_connector_secret = replacement.connector_secret
        except Exception as exc:
            restored_old = not staged_replacement
            if staged_replacement and active_connector is not None:
                try:
                    await active_connector.replace_identity(old_identity)
                    restored_old = True
                except Exception:
                    log.warning(
                        "Could not restore the previous Discord connector session safely"
                    )
            if restored_old:
                try:
                    app_mod.persist_relay_identity(ctx.config.data_dir, old_identity)
                except OSError:
                    log.warning(
                        "Could not restore the previous Discord connector identity safely"
                    )
                try:
                    active_client.cancel_rotation()
                except Exception:
                    log.warning("Could not cancel pending Discord connector rotation safely")
            detail = (
                "The connector could not be rotated safely; the previous identity remains active."
                if restored_old
                else "The connector could not be verified or rolled back; the staged replacement "
                "will be reconciled before further rotation."
            )
            raise HTTPException(503, detail) from exc
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="discord_connector_rotation",
                result="success",
                safe_detail="Rotated the generated Discord connector identity safely.",
            )
        )
        db.commit()
        return {
            "installation_id": replacement.installation_id,
            "rotation_state": "reconnecting",
            "detail": "The Discord connector identity was replaced and is reconnecting safely.",
        }

    @router.post("/api/v1/notification-integrations", status_code=201)
    def create_notification_integration(
        payload: NotificationIntegrationRequest, request: Request, db: Db
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        existing = db.scalar(
            select(NotificationIntegration).where(NotificationIntegration.admin_id == owner.id)
        )
        if existing is not None:
            raise HTTPException(409, "Only one Discord notification integration is supported.")
        try:
            webhook_url = app_mod.validate_webhook_url(payload.webhook_url)
        except WebhookValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        integration = NotificationIntegration(
            admin_id=owner.id,
            kind="discord_webhook",
            secret_key=f"discord-webhook-{secrets.token_hex(16)}",
        )
        db.add(integration)
        db.flush()
        db.add(AppSecret(key=integration.secret_key, value=webhook_url))
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="notification_integration",
                result="success",
                safe_detail="Configured a Discord notification integration",
            )
        )
        db.commit()
        return integration_payload(integration)

    @router.post("/api/v1/notification-integrations/{integration_id}/status")
    def update_notification_integration_status(
        integration_id: str,
        payload: NotificationIntegrationToggleRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        integration = db.get(NotificationIntegration, integration_id)
        if integration is None or integration.admin_id != owner.id:
            raise HTTPException(404, "That notification integration was not found.")
        integration.enabled = payload.enabled
        integration.updated_at = datetime.now(timezone.utc)  # noqa: UP017
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="notification_integration",
                result="success",
                safe_detail=(
                    f"{'Enabled' if payload.enabled else 'Disabled'} Discord notifications"
                ),
            )
        )
        db.commit()
        return integration_payload(integration)

    @router.delete("/api/v1/notification-integrations/{integration_id}", status_code=204)
    def delete_notification_integration(
        integration_id: str, request: Request, db: Db
    ) -> None:
        owner = ctx.mutation(request, db)
        integration = db.get(NotificationIntegration, integration_id)
        if integration is None or integration.admin_id != owner.id:
            raise HTTPException(404, "That notification integration was not found.")
        secret = db.get(AppSecret, integration.secret_key)
        db.add(
            AuditEvent(
                admin_id=owner.id,
                category="notification_integration",
                result="success",
                safe_detail="Removed the Discord notification integration",
            )
        )
        if secret is not None:
            db.delete(secret)
        db.delete(integration)
        db.commit()

    @router.get("/api/v1/notification-integrations/{integration_id}/deliveries")
    def list_notification_deliveries(
        integration_id: str, request: Request, db: Db
    ) -> list[dict[str, object]]:
        owner = require_role(ctx.current(request, db)[0])
        integration = db.get(NotificationIntegration, integration_id)
        if integration is None or integration.admin_id != owner.id:
            raise HTTPException(404, "That notification integration was not found.")
        return [
            {
                "id": item.id,
                "alert_id": item.alert_id,
                "status": item.status,
                "attempts": item.attempts,
                "response_status": item.response_status,
                "detail": item.detail,
                "created_at": item.created_at.astimezone(UTC).isoformat(),
                "delivered_at": (
                    item.delivered_at.astimezone(UTC).isoformat() if item.delivered_at else None
                ),
            }
            for item in db.scalars(
                select(NotificationDelivery)
                .where(NotificationDelivery.integration_id == integration.id)
                .order_by(NotificationDelivery.created_at.desc())
                .limit(50)
            ).all()
        ]

    @router.post("/api/v1/notification-integrations/{integration_id}/test")
    async def test_notification_integration(
        integration_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        owner = ctx.mutation(request, db)
        integration = db.get(NotificationIntegration, integration_id)
        secret = db.get(AppSecret, integration.secret_key) if integration else None
        if integration is None or integration.admin_id != owner.id or secret is None:
            raise HTTPException(404, "That notification integration was not found.")
        payload = safe_payload(
            {
                "title": "Test notification",
                "severity": "success",
                "detail": "This is a redacted test from Blockstead.",
                "created_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017
                "recovery_to": "/activity",
            }
        )
        delivery = NotificationDelivery(
            integration_id=integration.id,
            alert_id=f"test-{secrets.token_hex(8)}",
            status="pending",
            payload=serialize_payload(payload),
            detail="Test delivery is being sent.",
        )
        db.add(delivery)
        db.commit()
        try:
            status_code, detail = await send_discord(
                app_mod.validate_webhook_url(secret.value), payload
            )
        except (WebhookValidationError, OSError, httpx.HTTPError) as exc:
            status_code, detail = (
                0,
                (
                    str(exc)
                    if isinstance(exc, WebhookValidationError)
                    else "The test delivery failed before it was accepted."
                ),
            )
        delivery.attempts = 1
        delivery.response_status = status_code or None
        delivery.detail = detail
        delivery.status = "delivered" if 200 <= status_code < 300 else "failed"
        delivery.delivered_at = datetime.now(UTC) if delivery.status == "delivered" else None
        db.commit()
        return {
            "status": delivery.status,
            "detail": delivery.detail,
            "response_status": delivery.response_status,
        }

    @router.get("/api/v1/notification-preferences")
    def notification_preferences(request: Request, db: Db) -> dict[str, object]:
        admin, _ = ctx.current(request, db)
        row = preferences_for(db, admin.id, persist=False)
        return preferences_payload(row)

    @router.put("/api/v1/notification-preferences")
    def update_notification_preferences(
        payload: NotificationPreferencesRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        row = preferences_for(db, admin.id)
        for name, value in payload.model_dump().items():
            setattr(row, name, value)
        row.updated_at = datetime.now(timezone.utc)  # noqa: UP017
        db.add(
            AuditEvent(
                admin_id=admin.id,
                category="settings_change",
                result="success",
                safe_detail="Updated local notification preferences",
            )
        )
        db.commit()
        return preferences_payload(row)

    @router.get("/api/v1/notifications")
    def local_notifications(request: Request, db: Db) -> dict[str, object]:
        admin, _ = ctx.current(request, db)
        prefs = preferences_for(db, admin.id, persist=False)
        alerts: list[dict[str, object]] = []
        seen = prefs.last_seen_at

        def after_seen(value: datetime) -> bool:
            candidate = value
            marker = seen
            if candidate.tzinfo is None:
                candidate = candidate.replace(tzinfo=timezone.utc)  # noqa: UP017
            if marker is not None and marker.tzinfo is None:
                marker = marker.replace(tzinfo=timezone.utc)  # noqa: UP017
            return marker is None or candidate > marker

        profiles = list(db.scalars(select(Profile)).all())
        root = ctx.config.server_root.resolve(strict=False)
        resolved_profiles: dict[str, Path] = {}
        for profile in profiles:
            try:
                resolved_profiles[profile.id] = Path(profile.server_directory).resolve(strict=False)
            except OSError:
                continue
        for profile in profiles:
            directory = resolved_profiles.get(profile.id)
            if directory is None:
                unsafe_detail = "Its server folder could not be resolved safely."
            elif directory == root:
                unsafe_detail = (
                    "It points at the entire server root. Remove only this Blockstead record "
                    "and keep the files."
                )
            elif root not in directory.parents:
                unsafe_detail = "Its server folder is outside the configured server root."
            elif any(
                other_id != profile.id and other != root and directory_overlap(directory, other)
                for other_id, other in resolved_profiles.items()
            ):
                unsafe_detail = (
                    "Its folder overlaps another managed server. Keep files when removing the "
                    "duplicate or parent profile record."
                )
            else:
                continue
            alerts.append(
                {
                    "id": f"unsafe-profile-directory-{profile.id}",
                    "kind": "unsafe_profile_directory",
                    "title": f"{profile.name} has an unsafe profile folder",
                    "detail": unsafe_detail,
                    "severity": "danger",
                    "created_at": profile.created_at.isoformat(),
                    "recovery_to": "/servers",
                }
            )

        failed_backups = db.scalars(
            select(BackupRecord)
            .where(BackupRecord.status == "failed")
            .order_by(BackupRecord.created_at.desc())
            .limit(10)
        ).all()
        if prefs.failed_backups:
            for record in failed_backups:
                occurred_at = record.completed_at or record.created_at
                if after_seen(occurred_at):
                    failed_profile = db.get(Profile, record.profile_id)
                    alerts.append(
                        {
                            "id": f"failed-backup-{record.id}",
                            "kind": "failed_backup",
                            "title": "A world backup failed",
                            "detail": record.result,
                            "severity": "danger",
                            "created_at": occurred_at.isoformat(),
                            "recovery_to": (
                                f"/servers/{record.profile_id}/backups"
                                if failed_profile is not None
                                else "/servers"
                            ),
                        }
                    )

        if prefs.failed_automations:
            failed_runs = db.scalars(
                select(AutomationRun)
                .where(AutomationRun.status == "failed")
                .order_by(AutomationRun.started_at.desc())
                .limit(10)
            ).all()
            for run in failed_runs:
                if not after_seen(run.started_at):
                    continue
                automation_profile = db.get(Profile, run.profile_id)
                alerts.append(
                    {
                        "id": f"failed-automation-{run.id}",
                        "kind": "failed_automation",
                        "title": "A server automation failed",
                        "detail": run.detail,
                        "severity": "danger",
                        "created_at": run.started_at.isoformat(),
                        "recovery_to": (
                            f"/servers/{run.profile_id}/schedule"
                            if automation_profile is not None
                            else "/servers"
                        ),
                    }
                )

        snapshot = ctx.manager.snapshot()
        if (
            prefs.server_crashes
            and snapshot["state"] == "CRASHED"
            and after_seen(ctx.manager.state_changed_at)
        ):
            profile_id = ctx.app.state.active_profile_id
            alerts.append(
                {
                    "id": "current-server-crash",
                    "kind": "server_crash",
                    "title": "The Minecraft server crashed",
                    "detail": snapshot["reason"],
                    "severity": "danger",
                    "created_at": (ctx.manager.state_changed_at.isoformat()),
                    "recovery_to": recovery_path("server_crash", profile_id),
                }
            )

        disk = psutil.disk_usage(str(ctx.config.data_dir))
        if prefs.low_disk_space and disk.percent >= 90:
            alerts.append(
                {
                    "id": "low-disk-space",
                    "kind": "low_disk_space",
                    "title": "Disk space is running low",
                    "detail": f"The Blockstead data disk is {disk.percent:.0f}% full.",
                    "severity": "danger" if disk.percent >= 95 else "warning",
                    "created_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017
                    "recovery_to": "/system",
                }
            )

        update = ctx.update_status().get("last_result")
        if (
            prefs.completed_updates
            and isinstance(update, dict)
            and update.get("state") == "succeeded"
        ):
            update_at = datetime.fromisoformat(str(update["at"]).replace("Z", "+00:00"))
            if after_seen(update_at):
                alerts.append(
                    {
                        "id": f"completed-update-{update.get('commit') or update['at']}",
                        "kind": "completed_update",
                        "title": "Blockstead finished updating",
                        "detail": str(update.get("detail") or "The update completed successfully."),
                        "severity": "success",
                        "created_at": update_at.isoformat(),
                        "recovery_to": "/system",
                    }
                )
        alerts.sort(key=lambda item: str(item["created_at"]), reverse=True)
        if admin.role == "owner":
            ctx.queue_alerts(admin.id, alerts, db)
            db.commit()
        return {"alerts": alerts, "unread_count": len(alerts)}

    @router.post("/api/v1/notifications/acknowledge", status_code=204)
    def acknowledge_notifications(request: Request, db: Db) -> None:
        admin = ctx.mutation(request, db)
        row = preferences_for(db, admin.id)
        row.last_seen_at = datetime.now(timezone.utc)  # noqa: UP017
        row.updated_at = row.last_seen_at
        db.commit()
        ctx.events.publish("notifications_changed", {})

    @router.get("/api/v1/system/diagnostics")
    async def system_diagnostics(request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return await ctx.diagnostics_payload(db)

    @router.get("/api/v1/system/diagnostics/report")
    async def system_diagnostics_report(request: Request, db: Db) -> Response:
        ctx.current(request, db)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")  # noqa: UP017
        return Response(
            content=json.dumps(await ctx.diagnostics_payload(db), indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="blockstead-report-{stamp}.json"'
            },
        )

    @router.get("/api/v1/updates/status")
    def updates_status(request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return ctx.update_status()

    @router.post("/api/v1/updates/check")
    async def updates_check(request: Request, db: Db) -> dict[str, object]:
        ctx.mutation(request, db)
        return await ctx.check_for_update()

    @router.post("/api/v1/updates/install")
    async def updates_install(request: Request, db: Db) -> dict[str, object]:
        ctx.mutation(request, db)
        async with ctx.update_lock:
            if not updates.update_capable():
                raise HTTPException(
                    409,
                    "This copy of Blockstead cannot update itself. "
                    "Install it with scripts/install-linux.sh to enable updates.",
                )
            if ctx.update_install_in_progress():
                raise HTTPException(409, "A Blockstead update is already in progress.")
            if ctx.critical_update_operation_in_progress():
                raise HTTPException(
                    409,
                    "Wait for the current backup or restore to finish before updating.",
                )
            latest = ctx.app.state.latest_commit
            if latest is None:
                raise HTTPException(409, "Blockstead has not checked for an update yet.")
            state = updates.read_state(ctx.config.data_dir)
            if not updates.is_behind(
                ctx.installed_build,
                latest,
                baseline=state.baseline_commit,
            ):
                raise HTTPException(409, "Blockstead is already up to date.")
            if ctx.manager.snapshot()["state"] in {
                "RUNNING",
                "STARTING",
                "STOPPING",
                "DEGRADED",
            }:
                raise HTTPException(
                    409,
                    "Stop the Minecraft server before updating, so players are not "
                    "disconnected partway through.",
                )
            ctx.queue_update(
                latest,
                state,
                resume_profile_id=(
                    state.resume_profile_id if state.resume_commit == latest.commit else None
                ),
            )
            ctx.app.state.update_decision = updates.Decision.INSTALL
            return ctx.update_status()

    @router.post("/api/v1/updates/acknowledge")
    async def updates_acknowledge(request: Request, db: Db) -> dict[str, object]:
        ctx.mutation(request, db)
        async with ctx.update_lock:
            updates.acknowledge(ctx.config.data_dir, ctx.installed_build)
            return ctx.update_status()

    return router
