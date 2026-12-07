import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from blockstead.app import create_app
from blockstead.config import Settings
from blockstead.distributions import build_jvm_flags, launch_arguments
from blockstead.java_runtime import JavaRuntime


def wait_for_crash_audit(
    client: TestClient,
    expected_accepted: int,
    *,
    expect_halted: bool = False,
    timeout: float = 8.0,
) -> list[dict[str, object]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = client.get("/api/v1/activity").json()["events"]
        restarts = [event for event in events if event["category"] == "crash_auto_restart"]
        accepted = [event for event in restarts if event["result"] == "accepted"]
        halted = [event for event in restarts if event["result"] == "halted"]
        if len(accepted) >= expected_accepted and (not expect_halted or len(halted) >= 1):
            return restarts
        time.sleep(0.05)
    raise AssertionError(
        f"Timed out waiting for {expected_accepted} accepted / "
        f"halted={expect_halted} restart audits"
    )


def test_build_jvm_flags_and_aikar_tiers() -> None:
    assert build_jvm_flags(None, None, "default") == []
    assert build_jvm_flags(1024, 2048, "default") == ["-Xms1024M", "-Xmx2048M"]

    small_aikar = build_jvm_flags(4096, 8192, "aikar_g1gc")
    assert small_aikar[:3] == ["-Xms4096M", "-Xmx8192M", "-XX:+UseG1GC"]
    assert "-XX:G1HeapRegionSize=8M" in small_aikar
    assert "-XX:G1NewSizePercent=30" in small_aikar

    large_aikar = build_jvm_flags(12288, 12288, "aikar_g1gc")
    assert "-XX:G1HeapRegionSize=16M" in large_aikar
    assert "-XX:G1NewSizePercent=40" in large_aikar

    with pytest.raises(ValueError, match="exceed"):
        build_jvm_flags(4096, 2048, "default")


def test_launch_arguments_injects_jvm_flags_for_jars_and_forge(tmp_path: Path) -> None:
    vanilla = tmp_path / "vanilla"
    vanilla.mkdir()
    (vanilla / "server.jar").write_bytes(b"jar")
    args = launch_arguments(
        "vanilla",
        vanilla,
        "/opt/java21/bin/java",
        min_memory_mb=2048,
        max_memory_mb=4096,
        gc_preset="aikar_g1gc",
    )
    assert args[0] == "/opt/java21/bin/java"
    assert "-Xms2048M" in args
    assert "-Xmx4096M" in args
    assert "-XX:+UseG1GC" in args
    assert args[-3:] == ("-jar", str(vanilla / "server.jar"), "nogui")


def test_runtime_settings_validation_and_java_runtime_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    servers = tmp_path / "servers"
    paper = servers / "paper-server"
    paper.mkdir(parents=True)
    (paper / "server.jar").write_bytes(b"jar")
    (paper / "paper-global.yml").write_text("", encoding="utf-8")
    (paper / "eula.txt").write_text("eula=true\n", encoding="utf-8")

    runtimes = [
        JavaRuntime(path="/opt/java17/bin/java", version="17.0.10", major=17),
        JavaRuntime(path="/opt/java21/bin/java", version="21.0.5", major=21),
    ]
    monkeypatch.setattr("blockstead.app.discover_java_runtimes", lambda: runtimes)
    monkeypatch.setattr("blockstead.app.required_java_major", lambda _version: 21)
    monkeypatch.setattr(
        "blockstead.routes.profiles.psutil.virtual_memory",
        lambda: SimpleNamespace(total=8192 * 1024 * 1024),
    )

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        server_root=servers,
        allowed_origins="http://testserver",
    )
    with TestClient(create_app(settings)) as client:
        auth_resp = client.post(
            "/api/v1/setup/admin",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        headers = {"Origin": "http://testserver", "X-CSRF-Token": auth_resp.json()["csrf_token"]}
        created = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "Paper Survival", "path": str(paper)},
        )
        assert created.status_code == 201
        profile_id = created.json()["id"]

        initial = client.get(f"/api/v1/profiles/{profile_id}/runtime")
        assert initial.status_code == 200
        assert initial.json()["jvm_gc_preset"] == "default"
        assert initial.json()["auto_restart_max_retries"] == 3
        assert len(initial.json()["available_java_runtimes"]) == 2
        assert initial.json()["safe_max_memory_mb"] == int(8192 * 0.85)

        untrusted_java = client.put(
            f"/api/v1/profiles/{profile_id}/runtime",
            headers=headers,
            json={
                "jvm_min_memory_mb": 2048,
                "jvm_max_memory_mb": 4096,
                "jvm_gc_preset": "default",
                "java_executable": "/bin/sh",
                "auto_restart_on_crash": False,
                "auto_restart_max_retries": 3,
            },
        )
        assert untrusted_java.status_code == 409

        old_java = client.put(
            f"/api/v1/profiles/{profile_id}/runtime",
            headers=headers,
            json={
                "jvm_min_memory_mb": 2048,
                "jvm_max_memory_mb": 4096,
                "jvm_gc_preset": "default",
                "java_executable": "/opt/java17/bin/java",
                "auto_restart_on_crash": False,
                "auto_restart_max_retries": 3,
            },
        )
        assert old_java.status_code == 409

        over_ram = client.put(
            f"/api/v1/profiles/{profile_id}/runtime",
            headers=headers,
            json={
                "jvm_min_memory_mb": 2048,
                "jvm_max_memory_mb": 8000,
                "jvm_gc_preset": "aikar_g1gc",
                "java_executable": "/opt/java21/bin/java",
                "auto_restart_on_crash": False,
                "auto_restart_max_retries": 3,
            },
        )
        assert over_ram.status_code == 409

        min_gt_max = client.put(
            f"/api/v1/profiles/{profile_id}/runtime",
            headers=headers,
            json={
                "jvm_min_memory_mb": 4096,
                "jvm_max_memory_mb": 2048,
                "jvm_gc_preset": "default",
                "java_executable": "/opt/java21/bin/java",
                "auto_restart_on_crash": False,
                "auto_restart_max_retries": 3,
            },
        )
        assert min_gt_max.status_code == 409

        updated = client.put(
            f"/api/v1/profiles/{profile_id}/runtime",
            headers=headers,
            json={
                "jvm_min_memory_mb": 2048,
                "jvm_max_memory_mb": 4096,
                "jvm_gc_preset": "aikar_g1gc",
                "java_executable": "/opt/java21/bin/java",
                "auto_restart_on_crash": True,
                "auto_restart_max_retries": 2,
            },
        )
        assert updated.status_code == 200
        body = updated.json()
        assert body["jvm_min_memory_mb"] == 2048
        assert body["jvm_max_memory_mb"] == 4096
        assert body["jvm_gc_preset"] == "aikar_g1gc"
        assert body["java_executable"] == "/opt/java21/bin/java"
        assert body["auto_restart_on_crash"] is True
        assert body["auto_restart_max_retries"] == 2

        captured_args: list[tuple[str, ...]] = []

        async def fake_start(
            arguments: tuple[str, ...],
            **_kwargs: object,
        ) -> None:
            captured_args.append(arguments)

        monkeypatch.setattr(client.app.state.process_manager, "start", fake_start)
        started = client.post(
            "/api/v1/server/start",
            headers=headers,
            json={"profile_id": profile_id, "mode": "normal"},
        )
        assert started.status_code == 202
        assert captured_args
        assert captured_args[0][0] == "/opt/java21/bin/java"
        assert "-Xms2048M" in captured_args[0]
        assert "-Xmx4096M" in captured_args[0]
        assert "-XX:+UseG1GC" in captured_args[0]


def test_crash_auto_restart_recovers_once_and_halts_on_crash_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    servers = tmp_path / "servers"
    vanilla = servers / "crash-loop"
    vanilla.mkdir(parents=True)
    (vanilla / "server.jar").write_bytes(b"jar")
    (vanilla / "server.properties").write_text("", encoding="utf-8")
    (vanilla / "eula.txt").write_text("eula=true\n", encoding="utf-8")

    monkeypatch.setattr(
        "blockstead.app.discover_java_runtimes",
        lambda: [JavaRuntime(path=sys.executable, version="21.0.5", major=21)],
    )
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        server_root=servers,
        allowed_origins="http://testserver",
    )
    with TestClient(create_app(settings)) as client:
        client.app.state.crash_restart_base_delay_seconds = 0.05
        auth_resp = client.post(
            "/api/v1/setup/admin",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct horse battery staple"},
        )
        headers = {"Origin": "http://testserver", "X-CSRF-Token": auth_resp.json()["csrf_token"]}
        created = client.post(
            "/api/v1/profiles",
            headers=headers,
            json={"name": "Crash Loop", "path": str(vanilla)},
        )
        assert created.status_code == 201
        profile_id = created.json()["id"]

        updated = client.put(
            f"/api/v1/profiles/{profile_id}/runtime",
            headers=headers,
            json={
                "jvm_min_memory_mb": None,
                "jvm_max_memory_mb": None,
                "jvm_gc_preset": "default",
                "java_executable": None,
                "auto_restart_on_crash": True,
                "auto_restart_max_retries": 2,
            },
        )
        assert updated.status_code == 200

        # Force every start to exit non-zero immediately so the watchdog exhausts its 2 retries.
        monkeypatch.setattr(
            "blockstead.app.launch_arguments",
            lambda *_args, **_kwargs: (sys.executable, "-c", "import sys; sys.exit(1)"),
        )
        started = client.post(
            "/api/v1/server/start",
            headers=headers,
            json={"profile_id": profile_id, "mode": "normal"},
        )
        assert started.status_code == 202

        audits = wait_for_crash_audit(client, expected_accepted=2, expect_halted=True)
        accepted = [event for event in audits if event["result"] == "accepted"]
        halted = [event for event in audits if event["result"] == "halted"]
        assert len(accepted) == 2
        assert len(halted) == 1
        assert client.get("/api/v1/server/state").json()["state"] == "CRASHED"
