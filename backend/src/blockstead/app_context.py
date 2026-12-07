"""Shared application context passed to FastAPI domain routers."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from sqlalchemy.orm import Session, sessionmaker

from . import updates
from .config import Settings
from .diagnostics import DiagnosticLogBuffer
from .discord_relay import RelayIdentity
from .events import EventBroker
from .extensions import ExtensionsView
from .maintenance import BackupPoint
from .models import Administrator, LoginSession, MetricSample, Profile
from .overview import PublicIpDiscovery
from .process import ProcessManager
from .scheduler import Scheduler
from .security import LoginLimiter
from .world_care import CleanupTarget

CURSEFORGE_KEY_NAME = "curseforge_api_key"

RESTART_PENDING_CATEGORIES = frozenset(
    {
        "settings_update",
        "settings_raw_update",
        "mod_config_update",
        "extension_install",
        "extension_update",
        "extension_toggle",
        "extension_remove",
        "extension_upload",
        "runtime_settings",
        "shared_map_profile",
    }
)


@dataclass(frozen=True)
class ReviewedCleanupPlan:
    """A short-lived exact cleanup contract retained only in this process."""

    id: str
    profile_id: str
    created_at: datetime
    expires_at: datetime
    targets: tuple[CleanupTarget, ...]
    verified_backup_id: str


@dataclass
class AppContext:
    app: FastAPI
    config: Settings
    factory: sessionmaker[Session]
    manager: ProcessManager
    events: EventBroker
    limiter: LoginLimiter
    diagnostics: DiagnosticLogBuffer
    http_client: httpx.AsyncClient
    public_ip_discovery: PublicIpDiscovery
    scheduler: Scheduler
    installed_build: updates.Build
    update_lock: asyncio.Lock
    update_wakeup: asyncio.Event
    performance_lock: asyncio.Lock
    discord_pairing_lock: asyncio.Lock
    relay_wakeup: asyncio.Event
    relay_identity: RelayIdentity
    relay_environment_managed: bool
    relay_pending_status: set[tuple[str, str]]
    discord_refresh_times: dict[str, float]
    restoring_profiles: set[str]
    extracting_profiles: set[str]
    recovery_drill_profiles: set[str]
    diagnostic_capture_profiles: set[str]
    reviewed_cleanup_plans: dict[str, ReviewedCleanupPlan]
    critical_update_operations: set[str]
    # Shared helper callbacks wired in create_app
    get_db: Callable[[], Iterator[Session]]
    current: Callable[[Request, Session], tuple[Administrator, LoginSession]]
    mutation: Callable[[Request, Session], Administrator]
    display_roots: Callable[[], tuple[tuple[Path, str | None], tuple[Path, str | None]]]
    backup_payload: Callable[..., dict[str, object]]
    configured_backup_destinations: Callable[[Profile], list[str]]
    overlapping_profiles: Callable[..., list[tuple[Profile, Path]]]
    refuse_profile_overlap: Callable[[Path, Session], None]
    refresh_profile_facts: Callable[[list[Profile], Session], None]
    profile_directory: Callable[[str, Session], Path]
    eula_accepted: Callable[[Path], bool]
    launch_spec: Callable[[Profile, str], tuple[tuple[str, ...], Path, str]]
    start_profile: Callable[[Profile, str], Awaitable[str]]
    update_install_in_progress: Callable[[], bool]
    critical_update_operation_in_progress: Callable[[], bool]
    update_status: Callable[[], dict[str, object]]
    queue_update: Callable[..., updates.State]
    check_for_update: Callable[..., Awaitable[dict[str, object]]]
    players_online_now: Callable[[], Awaitable[int | None]]
    remember_status_probe: Callable[[str, dict[str, object]], None]
    collect_metric_sample: Callable[..., MetricSample]
    verify_protection_point: Callable[
        [str, str, datetime, str, str, str | None, int | None], BackupPoint
    ]
    command_provider_context: Callable[
        [str, Session], tuple[Profile, ExtensionsView, dict[str, str]]
    ]
    require_server_stopped: Callable[[], None]
    queue_alerts: Callable[[str, list[dict[str, object]], Session], None]
    diagnostics_payload: Callable[..., Awaitable[dict[str, object]]]
    pending_restart_for: Callable[[Profile, Session], tuple[bool, str]]
    sample_performance: Callable[[Profile], Awaitable[None]]
    crash_restart_attempts: dict[str, list[float]] = field(default_factory=dict)
    crash_loop_halted: set[str] = field(default_factory=set)
    crash_watchdog_task: asyncio.Task[None] | None = None
    crash_watchdog_profile_id: str | None = None

    def cancel_crash_restart(
        self, profile_id: str | None = None, *, reset_attempts: bool = True
    ) -> None:
        task = self.crash_watchdog_task
        if task is not None and (
            profile_id is None or self.crash_watchdog_profile_id == profile_id
        ):
            if not task.done():
                try:
                    running_loop = asyncio.get_running_loop()
                except RuntimeError:
                    running_loop = None
                task_loop = task.get_loop()
                if running_loop is task_loop:
                    task.cancel()
                else:
                    try:
                        task_loop.call_soon_threadsafe(task.cancel)
                    except RuntimeError:
                        pass
            self.crash_watchdog_task = None
            self.crash_watchdog_profile_id = None
        if profile_id is not None:
            self.crash_loop_halted.discard(profile_id)
            if reset_attempts:
                self.crash_restart_attempts.pop(profile_id, None)


def utc_timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def discord_event_time(value: object) -> datetime | None:
    """Parse a relay timestamp without inventing evidence time."""

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def discord_snowflake(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{17,20}", value):
        return value
    return None


def discord_json_list(value: str) -> list[str]:
    try:
        decoded = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(decoded, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in decoded:
        if (
            isinstance(item, str)
            and re.fullmatch(r"[0-9]{17,20}", item)
            and item not in seen
        ):
            result.append(item)
            seen.add(item)
    return result
