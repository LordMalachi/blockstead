import time
from pathlib import Path

from fastapi.testclient import TestClient


def wait_for_state(client: TestClient, state: str) -> dict[str, object]:
    for _ in range(100):
        response = client.get("/api/v1/server/state")
        if response.json()["state"] == state:
            return response.json()
        time.sleep(0.01)
    raise AssertionError(f"Server did not reach {state}")


def test_authenticated_fixture_lifecycle(client: TestClient, auth: dict[str, str]) -> None:
    fixture = Path(__file__).parents[2] / "fixtures" / "servers" / "vanilla-fixture"
    scan = client.post("/api/v1/imports/scan", headers=auth, json={"path": str(fixture)})
    assert scan.status_code == 200
    assert scan.json()["plan"][0] == "Leave the folder in place"

    profile = client.post(
        "/api/v1/profiles",
        headers=auth,
        json={"name": "Fixture", "path": str(fixture)},
    )
    assert profile.status_code == 201
    assert profile.json()["is_fixture"] is True

    assert client.post(
        "/api/v1/server/start", headers=auth, json={"profile_id": profile.json()["id"]}
    ).status_code == 202
    wait_for_state(client, "RUNNING")
    command = client.post(
        "/api/v1/server/command",
        headers=auth,
        json={"command": "say API integration works"},
    )
    assert command.status_code == 202
    assert client.post("/api/v1/server/stop", headers=auth).status_code == 202
    assert wait_for_state(client, "STOPPED")["exit_code"] == 0


def test_logs_endpoint_names_the_profile_that_produced_each_line(
    client: TestClient, auth: dict[str, str]
) -> None:
    fixture = Path(__file__).parents[2] / "fixtures" / "servers" / "vanilla-fixture"
    profile_id = client.post(
        "/api/v1/profiles", headers=auth, json={"name": "Fixture", "path": str(fixture)}
    ).json()["id"]

    assert (
        client.post(
            "/api/v1/server/start", headers=auth, json={"profile_id": profile_id}
        ).status_code
        == 202
    )
    wait_for_state(client, "RUNNING")
    assert client.post("/api/v1/server/stop", headers=auth).status_code == 202
    wait_for_state(client, "STOPPED")

    # The buffer outlives the run, so a reader needs every line to say who produced it.
    # ProcessManager covers the two-profile case; this pins the wire format the console
    # filters on, since only one profile may exist per server directory.
    events = client.get("/api/v1/server/logs", headers=auth).json()
    assert events
    assert {event["profile_id"] for event in events} == {profile_id}


def test_log_socket_replays_then_streams_without_gaps_or_repeats(
    client: TestClient, auth: dict[str, str]
) -> None:
    fixture = Path(__file__).parents[2] / "fixtures" / "servers" / "vanilla-fixture"
    profile_id = client.post(
        "/api/v1/profiles", headers=auth, json={"name": "Fixture", "path": str(fixture)}
    ).json()["id"]
    assert (
        client.post(
            "/api/v1/server/start", headers=auth, json={"profile_id": profile_id}
        ).status_code
        == 202
    )
    wait_for_state(client, "RUNNING")
    try:
        backlog = client.get("/api/v1/server/logs", headers=auth).json()
        with client.websocket_connect(
            "/api/v1/server/logs/ws", headers={"Origin": auth["Origin"]}
        ) as socket:
            received = [socket.receive_json() for _ in backlog]
            assert [event["sequence"] for event in received] == [
                event["sequence"] for event in backlog
            ]
            client.post("/api/v1/server/command", headers=auth, json={"command": "say live"})
            while not received[-1]["line"].endswith("[Server] live"):
                received.append(socket.receive_json())
        sequences = [event["sequence"] for event in received]
        assert sequences == list(range(sequences[0], sequences[0] + len(sequences)))
    finally:
        client.post("/api/v1/server/stop", headers=auth)
        wait_for_state(client, "STOPPED")


def test_log_socket_batched_mode_sends_single_replay_frame(
    client: TestClient, auth: dict[str, str]
) -> None:
    fixture = Path(__file__).parents[2] / "fixtures" / "servers" / "vanilla-fixture"
    profile_id = client.post(
        "/api/v1/profiles", headers=auth, json={"name": "Batch Fixture", "path": str(fixture)}
    ).json()["id"]
    assert (
        client.post(
            "/api/v1/server/start", headers=auth, json={"profile_id": profile_id}
        ).status_code
        == 202
    )
    wait_for_state(client, "RUNNING")
    try:
        backlog = client.get("/api/v1/server/logs", headers=auth).json()
        with client.websocket_connect(
            "/api/v1/server/logs/ws?batch=1", headers={"Origin": auth["Origin"]}
        ) as socket:
            replay_frame = socket.receive_json()
            assert replay_frame["type"] == "replay"
            assert [event["sequence"] for event in replay_frame["events"]] == [
                event["sequence"] for event in backlog
            ]
            client.post("/api/v1/server/command", headers=auth, json={"command": "say batched"})
            while True:
                event = socket.receive_json()
                if event["line"].endswith("[Server] batched"):
                    break
    finally:
        client.post("/api/v1/server/stop", headers=auth)
        wait_for_state(client, "STOPPED")


def test_events_socket_pushes_server_state_transitions(
    client: TestClient, auth: dict[str, str]
) -> None:
    fixture = Path(__file__).parents[2] / "fixtures" / "servers" / "vanilla-fixture"
    profile_id = client.post(
        "/api/v1/profiles", headers=auth, json={"name": "Events Fixture", "path": str(fixture)}
    ).json()["id"]
    with client.websocket_connect(
        "/api/v1/events/ws", headers={"Origin": auth["Origin"]}
    ) as socket:
        assert (
            client.post(
                "/api/v1/server/start", headers=auth, json={"profile_id": profile_id}
            ).status_code
            == 202
        )
        seen_states: list[str] = []
        while "RUNNING" not in seen_states:
            message = socket.receive_json()
            if message["type"] == "server_state":
                seen_states.append(str(message["payload"]["state"]))
        assert seen_states
    client.post("/api/v1/server/stop", headers=auth)
    wait_for_state(client, "STOPPED")
