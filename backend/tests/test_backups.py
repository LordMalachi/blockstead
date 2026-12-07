import hashlib
import json
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from blockstead.backups import (
    BackupError,
    backup_directory,
    create_backup_archive,
    mirror_backup_archive,
    prune_unreferenced_blobs,
)


def make_archive(server: Path, data: Path, backup_id: str = "12345678-abcd"):  # noqa: ANN201
    return create_backup_archive(
        "profile-1",
        server,
        data,
        backup_id,
        datetime(2026, 7, 17, 14, 30, tzinfo=timezone.utc),  # noqa: UP017
        profile_name="Fixture",
        distribution="vanilla",
        minecraft_version="1.21.9",
        application_version="0.1.0",
        trigger="manual",
    )


def test_backup_archives_world_directories_without_links(tmp_path: Path) -> None:
    server = tmp_path / "server"
    (server / "world" / "region").mkdir(parents=True)
    (server / "world_nether").mkdir()
    (server / "world" / "level.dat").write_bytes(b"world data")
    (server / "world_nether" / "level.dat").write_bytes(b"nether data")
    secret = tmp_path / "secret.txt"
    secret.write_text("do not archive")
    (server / "world" / "linked-secret").symlink_to(secret)

    result = make_archive(server, tmp_path / "data")

    archive_path = tmp_path / "data" / "backups" / "profile-1" / result.file_name
    assert result.included_paths == ("world", "world_nether")
    assert result.excluded_links == 1
    if os.name == "posix":
        assert archive_path.stat().st_mode & 0o777 == 0o600
    with tarfile.open(archive_path) as archive:
        names = archive.getnames()
    assert "world/level.dat" in names
    assert "world_nether/level.dat" in names
    assert "world/linked-secret" not in names


def test_backup_writes_matching_manifest(tmp_path: Path) -> None:
    server = tmp_path / "server"
    (server / "world").mkdir(parents=True)
    (server / "world" / "level.dat").write_bytes(b"world data")

    result = make_archive(server, tmp_path / "data")

    folder = tmp_path / "data" / "backups" / "profile-1"
    manifest_path = folder / result.manifest_name
    if os.name == "posix":
        assert manifest_path.stat().st_mode & 0o777 == 0o600
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 1
    assert manifest["profile_id"] == "profile-1"
    assert manifest["profile_name"] == "Fixture"
    assert manifest["distribution"] == "vanilla"
    assert manifest["minecraft_version"] == "1.21.9"
    assert manifest["application_version"] == "0.1.0"
    assert manifest["trigger"] == "manual"
    assert manifest["included_paths"] == ["world"]
    assert manifest["archive"]["file_name"] == result.file_name
    archive_bytes = (folder / result.file_name).read_bytes()
    assert manifest["archive"]["size_bytes"] == len(archive_bytes)
    assert manifest["archive"]["sha256"] == hashlib.sha256(archive_bytes).hexdigest()
    assert result.sha256 == manifest["archive"]["sha256"]


def test_backup_requires_a_world_directory(tmp_path: Path) -> None:
    server = tmp_path / "server"
    server.mkdir()

    with pytest.raises(BackupError, match="No world directory"):
        make_archive(server, tmp_path / "data")

    assert not (tmp_path / "data" / "backups").exists()


def test_backup_honors_configured_level_name(tmp_path: Path) -> None:
    """Paper-style servers with level-name=survival keep suffixed dimension
    folders that the vanilla world* convention would miss."""

    server = tmp_path / "server"
    for name in ("survival", "survival_nether", "survival_the_end", "world", "plugins"):
        (server / name).mkdir(parents=True)
        (server / name / "marker.dat").write_bytes(b"data")
    (server / "server.properties").write_text(
        "#Minecraft server properties\nlevel-name=survival\nmotd=Home\n",
        encoding="utf-8",
    )

    result = make_archive(server, tmp_path / "data")

    assert result.included_paths == (
        "survival",
        "survival_nether",
        "survival_the_end",
        "world",
    )


def test_backup_ignores_unsafe_level_name(tmp_path: Path) -> None:
    server = tmp_path / "server"
    (server / "world").mkdir(parents=True)
    (server / "world" / "level.dat").write_bytes(b"data")
    (server / "server.properties").write_text(
        "level-name=../escape\n", encoding="utf-8"
    )

    result = make_archive(server, tmp_path / "data")

    assert result.included_paths == ("world",)


def test_backup_compression_modes_and_exclude_caches(tmp_path: Path) -> None:
    server = tmp_path / "server"
    (server / "world" / "region").mkdir(parents=True)
    (server / "world" / "level.dat").write_bytes(b"world-data")
    (server / "world" / "region" / "r.0.0.mca").write_bytes(b"chunk-data")
    (server / "world" / "session.lock").write_bytes(b"lock")
    (server / "world" / "squaremap" / "tiles").mkdir(parents=True)
    (server / "world" / "squaremap" / "tiles" / "tile.png").write_bytes(b"png")
    (server / "world" / "bluemap").mkdir(parents=True)
    (server / "world" / "bluemap" / "chunk.bin").write_bytes(b"bm")
    (server / "world" / "dynmap" / "web" / "tiles").mkdir(parents=True)
    (server / "world" / "dynmap" / "web" / "tiles" / "t.jpg").write_bytes(b"jpg")

    data = tmp_path / "data"
    uncompressed = create_backup_archive(
        "profile-1",
        server,
        data,
        "aaaa1111-abcd",
        datetime(2026, 7, 17, 14, 30, tzinfo=timezone.utc),  # noqa: UP017
        profile_name="Fixture",
        distribution="vanilla",
        minecraft_version="1.21.9",
        application_version="0.1.0",
        trigger="manual",
        compression="none",
        exclude_caches=True,
    )
    assert uncompressed.file_name.endswith(".tar")
    archive_path = backup_directory(data, "profile-1") / uncompressed.file_name
    with tarfile.open(archive_path, "r:") as tar:
        names = tar.getnames()
    assert "world/level.dat" in names
    assert "world/region/r.0.0.mca" in names
    assert not any(
        name.endswith("session.lock")
        or "squaremap" in name
        or "bluemap" in name
        or "dynmap/web/tiles" in name
        for name in names
    )


def test_dedup_snapshot_reuses_blobs_mirrors_and_prunes(tmp_path: Path) -> None:
    server = tmp_path / "server"
    (server / "world" / "region").mkdir(parents=True)
    (server / "world" / "level.dat").write_bytes(b"v1-level")
    (server / "world" / "region" / "r.0.0.mca").write_bytes(b"shared-region-bytes")

    data = tmp_path / "data"
    first = create_backup_archive(
        "profile-1",
        server,
        data,
        "11111111-aaaa",
        datetime(2026, 7, 17, 14, 30, tzinfo=timezone.utc),  # noqa: UP017
        profile_name="Fixture",
        distribution="vanilla",
        minecraft_version="1.21.9",
        application_version="0.1.0",
        trigger="manual",
        deduplicate=True,
    )
    assert first.file_name == first.manifest_name
    assert first.file_name.endswith(".manifest.json")

    (server / "world" / "level.dat").write_bytes(b"v2-level")
    second = create_backup_archive(
        "profile-1",
        server,
        data,
        "22222222-bbbb",
        datetime(2026, 7, 17, 14, 35, tzinfo=timezone.utc),  # noqa: UP017
        profile_name="Fixture",
        distribution="vanilla",
        minecraft_version="1.21.9",
        application_version="0.1.0",
        trigger="manual",
        deduplicate=True,
    )

    bdir = backup_directory(data, "profile-1")
    blobs_before = [p for p in (bdir / ".blobs").rglob("*") if p.is_file()]
    # Shared region + v1 level + v2 level = 3 unique blobs.
    assert len(blobs_before) == 3

    mirror_root = tmp_path / "mirror"
    copied, failed = mirror_backup_archive(data, "profile-1", second, [mirror_root])
    assert copied == [str(mirror_root)]
    assert failed == []
    assert (mirror_root / "blockstead-backups" / "profile-1" / second.manifest_name).is_file()

    (bdir / first.manifest_name).unlink()
    removed = prune_unreferenced_blobs(bdir)
    assert removed == 1
    blobs_after = [p for p in (bdir / ".blobs").rglob("*") if p.is_file()]
    assert len(blobs_after) == 2
