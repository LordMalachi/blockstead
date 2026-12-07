"""Server process lifecycle, logs/events WebSockets, players, commands, and schedules."""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..app_context import AppContext
from ..backups import BackupError
from ..command_catalog import GuidedCommandRequest, catalog_payload, render_guided_command
from ..extension_command_packs import active_provider_ids
from ..models import (
    Administrator,
    AuditEvent,
    AutomationEvent,
    AutomationRun,
    BackupRecord,
    LoginSession,
    Profile,
    Schedule,
)
from ..overview import minecraft_status, read_properties
from ..player_sessions import summarize_sessions
from ..process import GRACEFUL_STOP_TIMEOUT, InvalidTransition
from ..scheduler import automation_steps, next_executions, parse_weekdays
from ..schemas import (
    AutomationEventRequest,
    AutomationRunRequest,
    CommandRequest,
    PlayerActionRequest,
    ScheduleRequest,
    StartRequest,
)
from ..security import SESSION_COOKIE, digest
from ..server_files import build_roster, read_players, roster_names

log = logging.getLogger("blockstead.api")


def register(ctx: AppContext) -> APIRouter:
    router = APIRouter()
    Db = Annotated[Session, Depends(ctx.get_db)]

    @router.get("/api/v1/profiles/{profile_id}/players")
    def profile_players(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return read_players(ctx.profile_directory(profile_id, db)).model_dump()

    @router.get("/api/v1/profiles/{profile_id}/players/roster")
    async def profile_players_roster(
        profile_id: str, request: Request, db: Db
    ) -> dict[str, object]:
        ctx.current(request, db)
        directory = ctx.profile_directory(profile_id, db)
        players = read_players(directory)
        status = None
        snapshot = ctx.manager.snapshot()
        if ctx.app.state.active_profile_id == profile_id and snapshot["state"] == "RUNNING":
            status = await minecraft_status(read_properties(directory))
        names = roster_names(players, status)
        sessions = summarize_sessions(
            db,
            profile_id,
            names,
            datetime.now(timezone.utc),  # noqa: UP017
        )
        return build_roster(players, status, sessions).model_dump()

    @router.get("/api/v1/server/state")
    def process_state(request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        return {**ctx.manager.snapshot(), "profile_id": ctx.app.state.active_profile_id}

    @router.get("/api/v1/server/logs")
    def process_logs(request: Request, db: Db) -> list[dict[str, object]]:
        ctx.current(request, db)
        return [event.__dict__ for event in ctx.manager.logs()]

    @router.get("/api/v1/automation/capabilities")
    def automation_capabilities(request: Request, db: Db) -> dict[str, bool]:
        ctx.current(request, db)
        return {"host_power": ctx.scheduler.power_capable}

    @router.get("/api/v1/schedules")
    def list_schedules(request: Request, db: Db) -> list[dict[str, object]]:
        ctx.current(request, db)

        def event_payload(event: AutomationEvent) -> dict[str, object]:
            return {
                "id": event.id,
                "run_at": event.run_at,
                "backup_before_stop": event.backup_before_stop,
                "power_off_after_stop": event.power_off_after_stop,
                "wake_time": event.wake_time,
                "only_when_empty": event.only_when_empty,
            }

        def run_payload(run: AutomationRun) -> dict[str, object]:
            return {
                "id": run.id,
                "trigger": run.trigger,
                "action": run.action,
                "status": run.status,
                "steps": json.loads(run.steps),
                "detail": run.detail,
                "duration_ms": run.duration_ms,
                "started_at": run.started_at.isoformat(),
                "completed_at": run.completed_at.isoformat(),
            }

        now = datetime.now().astimezone()
        payloads: list[dict[str, object]] = []
        for schedule in db.scalars(select(Schedule)).all():
            events = db.scalars(
                select(AutomationEvent)
                .where(
                    AutomationEvent.profile_id == schedule.profile_id,
                    AutomationEvent.completed_at.is_(None),
                )
                .order_by(AutomationEvent.run_at)
            ).all()
            runs = db.scalars(
                select(AutomationRun)
                .where(AutomationRun.profile_id == schedule.profile_id)
                .order_by(AutomationRun.started_at.desc())
                .limit(20)
            ).all()
            payloads.append(
                {
                    "id": schedule.id,
                    "profile_id": schedule.profile_id,
                    "enabled": schedule.enabled,
                    "start_time": schedule.start_time,
                    "stop_time": schedule.stop_time,
                    "backup_before_stop": schedule.backup_before_stop,
                    "power_off_after_stop": schedule.power_off_after_stop,
                    "wake_time": schedule.wake_time,
                    "weekdays": parse_weekdays(schedule.weekdays),
                    "only_when_empty": schedule.only_when_empty,
                    "power_capable": ctx.scheduler.power_capable,
                    "maintenance_steps": automation_steps(
                        schedule.backup_before_stop, schedule.power_off_after_stop
                    ),
                    "next_executions": next_executions(schedule, events, now),
                    "one_time_events": [event_payload(event) for event in events],
                    "history": [run_payload(run) for run in runs],
                }
            )
        return payloads

    @router.put("/api/v1/schedules/{profile_id}")
    def save_schedule(
        profile_id: str, payload: ScheduleRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if payload.profile_id != profile_id or profile is None:
            raise HTTPException(404, "That profile was not found.")
        if payload.power_off_after_stop and not payload.stop_time:
            raise HTTPException(422, "A computer shutdown needs a server stop time.")
        if payload.power_off_after_stop and not ctx.scheduler.power_capable:
            raise HTTPException(
                422,
                "Linux host shutdown is unavailable because the installer power helper is missing.",
            )
        schedule = db.scalar(select(Schedule).where(Schedule.profile_id == profile_id))
        if schedule is None:
            schedule = Schedule(profile_id=profile_id)
            db.add(schedule)
        values = payload.model_dump(exclude={"weekdays"})
        values["weekdays"] = ",".join(str(day) for day in payload.weekdays)
        for name, value in values.items():
            setattr(schedule, name, value)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=payload.profile_id,
                category="schedule_update",
                result="success",
                safe_detail=f"Updated the schedule for {profile.name}",
            )
        )
        db.commit()
        return {
            "id": schedule.id,
            **payload.model_dump(),
            "power_capable": ctx.scheduler.power_capable,
            "maintenance_steps": automation_steps(
                schedule.backup_before_stop, schedule.power_off_after_stop
            ),
            "next_executions": next_executions(schedule, [], datetime.now().astimezone()),
            "one_time_events": [],
            "history": [],
        }

    @router.post("/api/v1/profiles/{profile_id}/automation-events", status_code=201)
    def create_automation_event(
        profile_id: str,
        payload: AutomationEventRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        run_at_dt = datetime.strptime(payload.run_at, "%Y-%m-%dT%H:%M")
        if run_at_dt <= datetime.now().replace(second=0, microsecond=0):
            raise HTTPException(422, "Choose a one-time maintenance time in the future.")
        if payload.power_off_after_stop and not ctx.scheduler.power_capable:
            raise HTTPException(
                422,
                "Linux host shutdown is unavailable because the installer power helper is missing.",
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
        schedule = db.scalar(select(Schedule).where(Schedule.profile_id == profile_id))
        if schedule is None:
            db.add(Schedule(profile_id=profile_id, enabled=False))
        event = AutomationEvent(profile_id=profile_id, **payload.model_dump())
        db.add(event)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="automation_event",
                result="success",
                safe_detail=f"Scheduled one-time maintenance for {profile.name}",
            )
        )
        db.commit()
        return {"id": event.id, "profile_id": profile_id, **payload.model_dump()}

    @router.delete("/api/v1/profiles/{profile_id}/automation-events/{event_id}", status_code=204)
    def cancel_automation_event(profile_id: str, event_id: str, request: Request, db: Db) -> None:
        admin = ctx.mutation(request, db)
        event = db.get(AutomationEvent, event_id)
        if event is None or event.profile_id != profile_id or event.completed_at is not None:
            raise HTTPException(404, "That pending maintenance event was not found.")
        db.delete(event)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile_id,
                category="automation_event",
                result="success",
                safe_detail=f"Cancelled one-time maintenance for profile {profile_id}",
            )
        )
        db.commit()

    @router.post("/api/v1/schedules/{profile_id}/run")
    async def run_automation(
        profile_id: str,
        payload: AutomationRunRequest,
        request: Request,
        db: Db,
    ) -> dict[str, object]:
        ctx.mutation(request, db)
        if db.get(Profile, profile_id) is None:
            raise HTTPException(404, "That profile was not found.")
        try:
            run = await ctx.scheduler.run_now(
                profile_id, payload.action, confirm_power=payload.confirm_power
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {
            "id": run.id,
            "trigger": run.trigger,
            "action": run.action,
            "status": run.status,
            "steps": json.loads(run.steps),
            "detail": run.detail,
            "duration_ms": run.duration_ms,
            "started_at": run.started_at.isoformat(),
            "completed_at": run.completed_at.isoformat(),
        }

    @router.post("/api/v1/server/start", status_code=202)
    async def process_start(payload: StartRequest, request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        async with ctx.update_lock:
            if ctx.update_install_in_progress():
                raise HTTPException(
                    409, "Blockstead is being updated. Start the server after it finishes."
                )
            profile = db.get(Profile, payload.profile_id)
            if profile is None:
                raise HTTPException(404, "That profile was not found.")
            if profile.id in ctx.restoring_profiles:
                raise HTTPException(
                    409, "A restore is in progress for this server. Wait for it to finish."
                )
            ctx.cancel_crash_restart(profile.id)
            try:
                label = await ctx.start_profile(profile, payload.mode)
            except InvalidTransition as exc:
                raise HTTPException(409, str(exc)) from exc
        log.info("Starting the %s server for profile %s", label, profile.name)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="server_start",
                result="accepted",
                safe_detail=f"Started {profile.distribution} profile {profile.name}",
            )
        )
        db.commit()
        return {**ctx.manager.snapshot(), "profile_id": profile.id}

    @router.post("/api/v1/server/command", status_code=202)
    async def process_command(
        payload: CommandRequest, request: Request, db: Db
    ) -> dict[str, str]:
        admin = ctx.mutation(request, db)
        try:
            await ctx.manager.command(payload.command)
        except (InvalidTransition, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=ctx.app.state.active_profile_id,
                category="console_command",
                result="accepted",
                safe_detail="Sent one Minecraft console command; content omitted",
            )
        )
        db.commit()
        return {"status": "accepted"}

    @router.get("/api/v1/profiles/{profile_id}/commands")
    def guided_commands(profile_id: str, request: Request, db: Db) -> dict[str, object]:
        ctx.current(request, db)
        profile, view, origin_project_ids = ctx.command_provider_context(profile_id, db)
        providers = active_provider_ids(
            profile.distribution,
            view.entries,
            profile.minecraft_version,
            origin_project_ids,
        )
        return catalog_payload(providers)

    @router.post("/api/v1/server/guided-command", status_code=202)
    async def guided_command(
        payload: GuidedCommandRequest, request: Request, db: Db
    ) -> dict[str, str]:
        admin = ctx.mutation(request, db)
        profile = db.get(Profile, payload.profile_id)
        if profile is None:
            raise HTTPException(404, "That profile was not found.")
        if ctx.app.state.active_profile_id != payload.profile_id:
            raise HTTPException(409, "Start this profile before sending it a command.")
        _, view, origin_project_ids = ctx.command_provider_context(payload.profile_id, db)
        providers = active_provider_ids(
            profile.distribution,
            view.entries,
            profile.minecraft_version,
            origin_project_ids,
        )
        try:
            command, safety = render_guided_command(payload.command_id, payload.values, providers)
            if safety != "normal" and not payload.confirmed:
                raise ValueError("Review and confirm this command before sending it.")
            await ctx.manager.command(command)
        except (InvalidTransition, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=payload.profile_id,
                category="guided_command",
                result="accepted",
                safe_detail=f"Sent guided command {payload.command_id}; values omitted",
            )
        )
        db.commit()
        return {"status": "accepted", "command": command}

    @router.post("/api/v1/server/restart", status_code=202)
    async def process_restart(
        payload: StartRequest, request: Request, db: Db
    ) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        async with ctx.update_lock:
            if ctx.update_install_in_progress():
                raise HTTPException(
                    409, "Blockstead is being updated. Restart the server after it finishes."
                )
            try:
                if ctx.app.state.active_profile_id != payload.profile_id:
                    raise InvalidTransition("Restart the profile that is currently running.")
                if not await ctx.manager.stop(GRACEFUL_STOP_TIMEOUT):
                    raise InvalidTransition(
                        "The server did not stop before the timeout. "
                        "Force stop it, then start it again."
                    )
                profile = db.get(Profile, payload.profile_id)
                if profile is None:
                    raise HTTPException(404, "That profile was not found.")
                ctx.cancel_crash_restart(profile.id)
                label = await ctx.start_profile(profile, payload.mode)
            except InvalidTransition as exc:
                raise HTTPException(409, str(exc)) from exc
        log.info("Restarting the %s server for profile %s", label, profile.name)
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=profile.id,
                category="server_restart",
                result="accepted",
                safe_detail=f"Restarted profile {profile.name}",
            )
        )
        db.commit()
        return ctx.manager.snapshot()

    @router.post("/api/v1/server/players", status_code=202)
    async def player_action(
        payload: PlayerActionRequest, request: Request, db: Db
    ) -> dict[str, str]:
        admin = ctx.mutation(request, db)
        try:
            await ctx.manager.command(payload.console_command)
        except (InvalidTransition, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=ctx.app.state.active_profile_id,
                category="player_action",
                result="accepted",
                safe_detail=f"Requested {payload.action} for {payload.player}",
            )
        )
        db.commit()
        return {"status": "accepted", "command": payload.console_command}

    @router.post("/api/v1/server/stop", status_code=202)
    async def process_stop(request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        backup_record: BackupRecord | None = None
        active_profile_id = ctx.app.state.active_profile_id
        if isinstance(active_profile_id, str):
            ctx.cancel_crash_restart(active_profile_id)
        if active_profile_id and ctx.manager.snapshot()["state"] == "RUNNING":
            profile = db.get(Profile, active_profile_id)
            if profile is not None:
                try:
                    backup_record = await ctx.scheduler.backup_before_manual_stop(
                        db,
                        profile,
                        datetime.now(timezone.utc),  # noqa: UP017
                    )
                except (BackupError, InvalidTransition, ValueError) as exc:
                    raise HTTPException(
                        409,
                        f"The pre-stop backup failed, so Blockstead left the server running: {exc}",
                    ) from exc
        try:
            graceful = await ctx.manager.stop(GRACEFUL_STOP_TIMEOUT)
        except InvalidTransition as exc:
            raise HTTPException(409, str(exc)) from exc
        if graceful:
            log.info("Stopped the managed server")
            ctx.app.state.active_profile_id = None
            if active_profile_id:
                stopped_profile = db.get(Profile, active_profile_id)
                if stopped_profile is not None:
                    ctx.refresh_profile_facts([stopped_profile], db)
        else:
            log.warning("The managed server did not stop before the timeout")
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=active_profile_id,
                category="server_stop",
                result="success" if graceful else "failed",
                safe_detail=(
                    "Stopped the managed Minecraft server"
                    if graceful
                    else "The managed Minecraft server did not stop before the timeout"
                ),
            )
        )
        db.commit()
        return {
            **ctx.manager.snapshot(),
            "graceful": graceful,
            "profile_id": ctx.app.state.active_profile_id,
            "backup": ctx.backup_payload(backup_record) if backup_record else None,
        }

    @router.post("/api/v1/server/force-stop", status_code=202)
    async def process_force_stop(request: Request, db: Db) -> dict[str, object]:
        admin = ctx.mutation(request, db)
        active_profile_id = ctx.app.state.active_profile_id
        if isinstance(active_profile_id, str):
            ctx.cancel_crash_restart(active_profile_id)
        try:
            await ctx.manager.force_stop()
        except InvalidTransition as exc:
            raise HTTPException(409, str(exc)) from exc
        log.warning("Force-stopped the managed server")
        ctx.app.state.active_profile_id = None
        db.add(
            AuditEvent(
                admin_id=admin.id,
                profile_id=active_profile_id,
                category="server_stop",
                result="forced",
                safe_detail="Force-stopped the managed Minecraft server",
            )
        )
        db.commit()
        return {**ctx.manager.snapshot(), "profile_id": None}

    def session_is_valid(token: str, *, required_role: str | None = None) -> bool:
        with ctx.factory() as db:
            session = db.scalar(
                select(LoginSession).where(LoginSession.token_hash == digest(token))
            )
            if session is None:
                return False
            now = datetime.now(timezone.utc)  # noqa: UP017
            if session.expires_at.replace(tzinfo=timezone.utc) <= now:  # noqa: UP017
                db.delete(session)
                db.commit()
                return False
            admin = db.get(Administrator, session.admin_id)
            if admin is None or admin.disabled:
                return False
            if required_role == "owner" and admin.role != "owner":
                return False
            return True

    async def authenticate_websocket(
        websocket: WebSocket, *, required_role: str | None = None
    ) -> str | None:
        origin = websocket.headers.get("origin")
        token = websocket.cookies.get(SESSION_COOKIE)
        if (
            origin not in ctx.config.origins
            or not token
            or not await asyncio.to_thread(session_is_valid, token, required_role=required_role)
        ):
            await websocket.close(code=1008)
            return None
        return token

    async def watch_websocket_session(
        websocket: WebSocket, token: str, *, required_role: str | None = None
    ) -> None:
        while True:
            await asyncio.sleep(float(ctx.app.state.websocket_auth_recheck_seconds))
            if not await asyncio.to_thread(session_is_valid, token, required_role=required_role):
                await websocket.close(code=1008)
                return

    @router.websocket("/api/v1/server/logs/ws")
    async def logs_socket(websocket: WebSocket) -> None:
        token = await authenticate_websocket(websocket, required_role="owner")
        if token is None:
            return
        await websocket.accept()
        batched = websocket.query_params.get("batch") == "1"
        subscription: asyncio.Task[None] | None = None
        auth_watch: asyncio.Task[None] | None = None
        try:
            if batched:
                subscription = asyncio.create_task(
                    ctx.manager.subscribe_batched(
                        lambda backlog: websocket.send_json(
                            {
                                "type": "replay",
                                "events": [event.__dict__ for event in backlog],
                            }
                        ),
                        lambda event: websocket.send_json(event.__dict__),
                    )
                )
            else:
                subscription = asyncio.create_task(
                    ctx.manager.subscribe(
                        lambda event: websocket.send_json(event.__dict__), replay=True
                    )
                )
            auth_watch = asyncio.create_task(
                watch_websocket_session(websocket, token, required_role="owner")
            )
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            tasks = [task for task in (subscription, auth_watch) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @router.websocket("/api/v1/events/ws")
    async def events_socket(websocket: WebSocket) -> None:
        token = await authenticate_websocket(websocket)
        if token is None:
            return
        await websocket.accept()
        subscription: asyncio.Task[None] | None = None
        auth_watch: asyncio.Task[None] | None = None
        try:
            subscription = asyncio.create_task(
                ctx.events.subscribe(
                    lambda event: websocket.send_json(
                        {"type": event.type, "payload": event.payload}
                    )
                )
            )
            auth_watch = asyncio.create_task(watch_websocket_session(websocket, token))
            while (await websocket.receive())["type"] != "websocket.disconnect":
                pass
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            tasks = [task for task in (subscription, auth_watch) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return router
