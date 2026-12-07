"""Create, verify, and restore private, profile-scoped world archives."""

import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Literal, cast

from .host_fs import atomic_write_text, describe_os_error, fsync_path, restrict_to_owner, rmtree

MANIFEST_VERSION = 1
DEDUP_MANIFEST_VERSION = 2
VALID_BACKUP_COMPRESSIONS = frozenset({"fast", "balanced", "none"})
BackupCompression = Literal["fast", "balanced", "none"]
_BLOBS_DIR = ".blobs"
_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}\Z")
#: Extra free space demanded beyond the extracted size before a restore begins.
RESTORE_DISK_MARGIN_BYTES = 64 * 1024 * 1024
_STAGING_NAME = ".blockstead-restore.partial"
#: Standard-library extraction hardening where this Python provides it; our own
#: member validation in _validated_members remains the primary gate.
_DATA_FILTER = getattr(tarfile, "data_filter", None)


class BackupError(RuntimeError):
    """A backup could not be created; messages are safe to show to an owner."""


class RestoreError(RuntimeError):
    """A restore was refused or failed; messages are safe to show to an owner."""


def _store_blob_single_pass(source_file: Path, blobs_root: Path) -> tuple[str, int]:
    """Stream ``source_file`` into a temp file while hashing, then place in ``blobs_root``."""
    blobs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(prefix=".blob-", suffix=".partial", dir=blobs_root)
    temporary = Path(tmp_name)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as sink, source_file.open("rb") as src:
            while chunk := src.read(1024 * 1024):
                digest.update(chunk)
                sink.write(chunk)
                size += len(chunk)
            sink.flush()
            os.fsync(sink.fileno())
        file_sha = digest.hexdigest()
        dest_file = blobs_root / file_sha[:2] / file_sha
        if dest_file.is_file():
            temporary.unlink(missing_ok=True)
        else:
            dest_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            restrict_to_owner(temporary)
            os.replace(temporary, dest_file)
        return file_sha, size
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _copy_blob_atomic(source_file: Path, dest_file: Path) -> None:
    dest_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = dest_file.with_name(f".{dest_file.name}.partial")
    try:
        shutil.copyfile(source_file, temporary)
        fsync_path(temporary)
        restrict_to_owner(temporary)
        os.replace(temporary, dest_file)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _mirror_file_atomic(source_file: Path, dest_dir: Path, name: str) -> None:
    temporary = dest_dir / f".{name}.partial"
    try:
        shutil.copyfile(source_file, temporary)
        # copyfile does not fsync; force the mirrored copy to disk
        # before it becomes visible under its real name, since a
        # mirror destination is often removable or network storage.
        fsync_path(temporary)
        restrict_to_owner(temporary)
        os.replace(temporary, dest_dir / name)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def mirror_backup_archive(
    source_root: Path,
    profile_id: str,
    archive: "BackupArchive",
    destinations: list[Path],
) -> tuple[list[str], list[str]]:
    """Copy an archive (or deduplicated snapshot + blobs) and manifest to approved folders."""

    source = backup_directory(source_root, profile_id)
    is_dedup = archive.file_name == archive.manifest_name
    referenced_hashes: list[str] = []
    if is_dedup:
        try:
            loaded = json.loads((source / archive.manifest_name).read_text(encoding="utf-8"))
            files = loaded.get("files") if isinstance(loaded, dict) else None
            if isinstance(files, list):
                seen_hashes: set[str] = set()
                for entry in files:
                    if isinstance(entry, dict):
                        sha = entry.get("sha256")
                        if (
                            isinstance(sha, str)
                            and _HEX_SHA256.fullmatch(sha)
                            and sha not in seen_hashes
                        ):
                            seen_hashes.add(sha)
                            referenced_hashes.append(sha)
        except (OSError, ValueError):
            return [], [str(root) for root in destinations]

    copied: list[str] = []
    failed: list[str] = []
    for root in destinations:
        try:
            target = root / "blockstead-backups" / profile_id
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            if is_dedup:
                for sha in referenced_hashes:
                    blob_dst = target / _BLOBS_DIR / sha[:2] / sha
                    if not blob_dst.is_file():
                        _copy_blob_atomic(source / _BLOBS_DIR / sha[:2] / sha, blob_dst)
                _mirror_file_atomic(source / archive.manifest_name, target, archive.manifest_name)
            else:
                for name in (archive.file_name, archive.manifest_name):
                    _mirror_file_atomic(source / name, target, name)
            copied.append(str(root))
        except OSError:
            failed.append(str(root))
    return copied, failed


@dataclass(frozen=True)
class BackupArchive:
    file_name: str
    manifest_name: str
    size_bytes: int
    sha256: str
    included_paths: tuple[str, ...]
    excluded_links: int


@dataclass(frozen=True)
class RestorePlan:
    file_name: str
    size_bytes: int
    sha256: str
    included_paths: tuple[str, ...]
    worlds_replaced: tuple[str, ...]
    required_bytes: int
    available_bytes: int
    created_at: str | None
    minecraft_version: str | None


@dataclass(frozen=True)
class RestoreResult:
    restored_paths: tuple[str, ...]
    preserved_paths: tuple[str, ...]


@dataclass(frozen=True)
class RecoveryDrillResult:
    """Evidence from unpacking a verified archive without replacing live worlds."""

    staged_paths: tuple[str, ...]
    staged_bytes: int
    duration_ms: int


def backup_directory(destination_root: Path, profile_id: str) -> Path:
    return destination_root / "backups" / profile_id


def _stored_file(destination_root: Path, profile_id: str, file_name: str) -> Path:
    # File names come from Blockstead's own database, but never trust a stored
    # name enough to let it traverse out of the profile's backup folder.
    if not file_name or "/" in file_name or "\\" in file_name or file_name.startswith("."):
        raise RestoreError("This backup's archive name is not usable.")
    return backup_directory(destination_root, profile_id) / file_name


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


#: The safe shape Blockstead accepts for a configured world folder name; it
#: mirrors the guided editor's level-name rule and contains no glob or path
#: metacharacters.
_LEVEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_PROPERTIES_LIMIT = 1_000_000
#: The name perform_restore gives a replaced world it keeps, e.g. world.pre-restore-...
_PRESERVED_WORLD = re.compile(r"\.pre-restore-\d{8}-\d{6}")


def _configured_level_name(server_directory: Path) -> str | None:
    """The level-name from server.properties, when present and safely shaped."""

    path = server_directory / "server.properties"
    try:
        if not path.is_file() or path.stat().st_size > _PROPERTIES_LIMIT:
            return None
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "!")) or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        if key.strip() == "level-name":
            value = value.strip()
            return value if _LEVEL_NAME.fullmatch(value) else None
    return None


def world_roots(server_directory: Path) -> list[Path]:
    """World folders to protect: level-name based (Paper adds suffixed
    dimension folders) plus safe live discovery when a server has changed its
    level-name outside Blockstead."""

    prefixes = {"world"}
    level_name = _configured_level_name(server_directory)
    if level_name:
        prefixes.add(level_name)
    roots = {
        path
        for prefix in prefixes
        for path in server_directory.glob(f"{prefix}*")
        if path.is_dir() and not path.is_symlink()
    }
    # A server normally keeps level-name in server.properties, but imported
    # servers can carry an old or incomplete copy while their actual generated
    # world is intact. A top-level directory with Minecraft world evidence is
    # safe to include; links and arbitrary folders remain excluded.
    try:
        candidates = server_directory.iterdir()
        roots.update(
            path
            for path in candidates
            if path.is_dir()
            and not path.is_symlink()
            and (
                (path / "level.dat").is_file()
                or (path / "region").is_dir()
                or (path / "DIM-1").is_dir()
                or (path / "DIM1").is_dir()
            )
        )
    except OSError:
        pass
    return sorted(roots, key=lambda path: path.name)


def _is_excluded_cache_path(parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    if parts[-1] == "session.lock":
        return True
    sub = parts[1:]
    if "squaremap" in sub or "bluemap" in sub:
        return True
    for index in range(len(sub) - 2):
        if sub[index : index + 3] == ("dynmap", "web", "tiles"):
            return True
    return False


def _tree_sha256(
    directories: list[str], files: list[tuple[str, str, int]]
) -> str:
    digest = hashlib.sha256()
    for rel_path, sha, size in sorted(files):
        digest.update(f"{rel_path}\0{sha}\0{size}\n".encode())
    for rel_dir in sorted(directories):
        digest.update(f"DIR\0{rel_dir}\n".encode())
    return digest.hexdigest()


def _create_dedup_snapshot(
    roots: list[Path],
    destination: Path,
    *,
    backup_id: str,
    profile_id: str,
    profile_name: str,
    distribution: str,
    minecraft_version: str | None,
    application_version: str,
    trigger: str,
    created_at: datetime,
    stamp: str,
    exclude_caches: bool,
) -> BackupArchive:
    manifest_name = f"{stamp}-{backup_id[:8]}.manifest.json"
    manifest_path = destination / manifest_name
    blobs_root = destination / _BLOBS_DIR
    blobs_root.mkdir(parents=True, exist_ok=True)
    restrict_to_owner(blobs_root)

    excluded_links = 0
    directories: list[str] = []
    file_entries: list[dict[str, object]] = []
    hash_tuples: list[tuple[str, str, int]] = []
    total_size = 0

    for root in roots:
        directories.append(root.name)
        for current, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            current_path = Path(current)
            rel_current = current_path.relative_to(root)
            kept_dirs: list[str] = []
            for dname in sorted(dirnames):
                candidate = current_path / dname
                if candidate.is_symlink():
                    excluded_links += 1
                    continue
                rel_parts = (root.name, *rel_current.parts, dname)
                if exclude_caches and _is_excluded_cache_path(rel_parts):
                    continue
                kept_dirs.append(dname)
                directories.append(PurePosixPath(*rel_parts).as_posix())
            dirnames[:] = kept_dirs

            for fname in sorted(filenames):
                candidate = current_path / fname
                if candidate.is_symlink():
                    excluded_links += 1
                    continue
                rel_parts = (root.name, *rel_current.parts, fname)
                if exclude_caches and _is_excluded_cache_path(rel_parts):
                    continue
                if not candidate.is_file():
                    continue
                rel_posix = PurePosixPath(*rel_parts).as_posix()
                file_sha, file_size = _store_blob_single_pass(candidate, blobs_root)
                total_size += file_size
                hash_tuples.append((rel_posix, file_sha, file_size))
                file_entries.append({"path": rel_posix, "sha256": file_sha, "size": file_size})

    directories.sort()
    file_entries.sort(key=lambda item: str(item["path"]))
    tree_sha = _tree_sha256(directories, hash_tuples)
    manifest = {
        "manifest_version": DEDUP_MANIFEST_VERSION,
        "backup_id": backup_id,
        "profile_id": profile_id,
        "profile_name": profile_name,
        "distribution": distribution,
        "minecraft_version": minecraft_version,
        "loader_version": None,
        "created_at": created_at.astimezone(timezone.utc).isoformat(),  # noqa: UP017
        "method": "world_snapshot_dedup",
        "trigger": trigger,
        "included_paths": [root.name for root in roots],
        "excluded_links": excluded_links,
        "directories": directories,
        "files": file_entries,
        "archive": {
            "file_name": manifest_name,
            "format": "dedup-v2",
            "size_bytes": total_size,
            "file_count": len(file_entries),
            "sha256": tree_sha,
        },
        "application_version": application_version,
    }
    atomic_write_text(
        manifest_path,
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        before_replace=restrict_to_owner,
    )
    return BackupArchive(
        file_name=manifest_name,
        manifest_name=manifest_name,
        size_bytes=total_size,
        sha256=tree_sha,
        included_paths=tuple(root.name for root in roots),
        excluded_links=excluded_links,
    )


def create_backup_archive(
    profile_id: str,
    server_directory: Path,
    destination_root: Path,
    backup_id: str,
    created_at: datetime,
    *,
    profile_name: str,
    distribution: str,
    minecraft_version: str | None,
    application_version: str,
    trigger: str,
    compression: str = "fast",
    exclude_caches: bool = False,
    deduplicate: bool = False,
) -> BackupArchive:
    if compression not in VALID_BACKUP_COMPRESSIONS:
        raise BackupError(f"Unsupported backup compression mode: {compression}")

    # Pre-restore copies look like worlds, but archiving them would double every
    # backup after a restore and nest another copy inside the next restore.
    roots = [
        root for root in world_roots(server_directory) if not _PRESERVED_WORLD.search(root.name)
    ]
    if not roots:
        raise BackupError("No world directory was found for this server.")

    destination = backup_directory(destination_root, profile_id)
    destination.mkdir(parents=True, exist_ok=True)
    restrict_to_owner(destination)
    stamp = created_at.strftime("%Y%m%d-%H%M%S")

    if deduplicate:
        try:
            return _create_dedup_snapshot(
                roots,
                destination,
                backup_id=backup_id,
                profile_id=profile_id,
                profile_name=profile_name,
                distribution=distribution,
                minecraft_version=minecraft_version,
                application_version=application_version,
                trigger=trigger,
                created_at=created_at,
                stamp=stamp,
                exclude_caches=exclude_caches,
            )
        except OSError as exc:
            raise BackupError("The world snapshot could not be written.") from exc

    extension = ".tar" if compression == "none" else ".tar.gz"
    file_name = f"{stamp}-{backup_id[:8]}{extension}"
    manifest_name = f"{stamp}-{backup_id[:8]}.manifest.json"
    archive_path = destination / file_name
    manifest_path = destination / manifest_name
    partial_path = destination / f".{file_name}.partial"

    excluded_links = 0

    def keep_member(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
        # World folders can contain user-created links. Do not preserve links in
        # an archive that is eligible for automated restore.
        nonlocal excluded_links
        if member.issym() or member.islnk():
            excluded_links += 1
            return None
        if exclude_caches and _is_excluded_cache_path(PurePosixPath(member.name).parts):
            return None
        return member

    try:
        if compression == "none":
            with tarfile.open(partial_path, "w:", format=tarfile.PAX_FORMAT) as archive:
                for root in roots:
                    archive.add(root, arcname=root.name, recursive=True, filter=keep_member)
        else:
            level = 1 if compression == "fast" else 6
            with tarfile.open(
                partial_path, "w:gz", compresslevel=level, format=tarfile.PAX_FORMAT
            ) as archive:
                for root in roots:
                    archive.add(root, arcname=root.name, recursive=True, filter=keep_member)
        fsync_path(partial_path)
        restrict_to_owner(partial_path)
        sha256 = _sha256_of(partial_path)
        size_bytes = partial_path.stat().st_size
        manifest = {
            "manifest_version": MANIFEST_VERSION,
            "backup_id": backup_id,
            "profile_id": profile_id,
            "profile_name": profile_name,
            "distribution": distribution,
            "minecraft_version": minecraft_version,
            "loader_version": None,
            "created_at": created_at.astimezone(timezone.utc).isoformat(),  # noqa: UP017
            "method": "world_archive",
            "compression": compression,
            "trigger": trigger,
            "included_paths": [root.name for root in roots],
            "excluded_links": excluded_links,
            "archive": {
                "file_name": file_name,
                "size_bytes": size_bytes,
                "sha256": sha256,
            },
            "application_version": application_version,
        }
        os.replace(partial_path, archive_path)
        try:
            atomic_write_text(
                manifest_path,
                json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                before_replace=restrict_to_owner,
            )
        except OSError:
            archive_path.unlink(missing_ok=True)
            raise
    except (OSError, tarfile.TarError) as exc:
        partial_path.unlink(missing_ok=True)
        raise BackupError("The world archive could not be written.") from exc

    return BackupArchive(
        file_name=file_name,
        manifest_name=manifest_name,
        size_bytes=size_bytes,
        sha256=sha256,
        included_paths=tuple(root.name for root in roots),
        excluded_links=excluded_links,
    )


def _load_manifest(manifest_path: Path) -> dict[str, object]:
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RestoreError(
            "This backup has no manifest, so it cannot be verified for restore."
        ) from exc
    except (OSError, ValueError) as exc:
        raise RestoreError("This backup's manifest could not be read.") from exc
    if not isinstance(loaded, dict) or loaded.get("manifest_version") not in {
        MANIFEST_VERSION,
        DEDUP_MANIFEST_VERSION,
    }:
        raise RestoreError("This backup's manifest has an unsupported format.")
    return loaded


def _safe_snapshot_path(raw: object, allowed_roots: frozenset[str]) -> str:
    if not isinstance(raw, str) or not raw or "\\" in raw or "\x00" in raw or ":" in raw:
        raise RestoreError("This backup's manifest contains an invalid file path.")
    path = PurePosixPath(raw)
    if (
        path.is_absolute()
        or not path.parts
        or any(part in {"..", ""} for part in path.parts)
    ):
        raise RestoreError("This backup contains an unsafe file path and will not be restored.")
    if path.parts[0] not in allowed_roots:
        raise RestoreError(
            "This backup contains files outside its recorded world folders "
            "and will not be restored."
        )
    return path.as_posix()


def _validate_dedup_snapshot(
    destination_root: Path,
    profile_id: str,
    manifest: dict[str, object],
    expected_sha256: str | None,
) -> tuple[list[str], list[tuple[str, str, int]], int]:
    described = manifest.get("archive")
    if (
        not isinstance(described, dict)
        or described.get("format") != "dedup-v2"
        or not isinstance(described.get("size_bytes"), int)
        or not isinstance(described.get("sha256"), str)
    ):
        raise RestoreError("This backup's manifest has an unsupported format.")
    if expected_sha256 is not None and described["sha256"] != expected_sha256:
        raise RestoreError(
            "This backup's manifest does not match Blockstead's records and will not be restored."
        )
    allowed_roots = frozenset(_manifest_roots(manifest))
    raw_dirs = manifest.get("directories")
    raw_files = manifest.get("files")
    if not isinstance(raw_dirs, list) or not isinstance(raw_files, list):
        raise RestoreError("This backup's manifest has an unsupported format.")
    directories = [_safe_snapshot_path(item, allowed_roots) for item in raw_dirs]
    files: list[tuple[str, str, int]] = []
    total_size = 0
    for entry in raw_files:
        if not isinstance(entry, dict):
            raise RestoreError("This backup's manifest has an unsupported format.")
        rel_path = _safe_snapshot_path(entry.get("path"), allowed_roots)
        sha = entry.get("sha256")
        size = entry.get("size")
        if (
            not isinstance(sha, str)
            or not _HEX_SHA256.fullmatch(sha)
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
        ):
            raise RestoreError("This backup's manifest has an unsupported format.")
        files.append((rel_path, sha, size))
        total_size += size
    if total_size != described["size_bytes"]:
        raise RestoreError("This backup's snapshot size does not match its manifest.")
    if _tree_sha256(directories, files) != described["sha256"]:
        raise RestoreError("This backup's snapshot failed tree checksum verification.")

    directory = backup_directory(destination_root, profile_id)
    verified_blobs: dict[str, int] = {}
    for _, sha, size in files:
        expected_blob_size = verified_blobs.get(sha)
        if expected_blob_size is not None:
            if expected_blob_size != size:
                raise RestoreError("This backup's snapshot contains inconsistent blob sizes.")
            continue
        blob_path = directory / _BLOBS_DIR / sha[:2] / sha
        if not blob_path.is_file():
            raise RestoreError("A content blob required by this backup is missing.")
        if blob_path.stat().st_size != size or _sha256_of(blob_path) != sha:
            raise RestoreError(
                "This backup failed blob checksum verification and will not be restored."
            )
        verified_blobs[sha] = size
    return directories, files, total_size


def verify_backup_archive(
    destination_root: Path,
    profile_id: str,
    file_name: str,
    manifest_name: str,
    expected_sha256: str | None = None,
) -> dict[str, object]:
    """Confirm the archive matches its manifest; returns the manifest.

    ``expected_sha256`` is the checksum Blockstead recorded in its own
    database when the backup was created. Requiring it to match means a
    rewritten archive-plus-manifest pair in the backup folder still cannot
    pass verification.
    """

    archive_path = _stored_file(destination_root, profile_id, file_name)
    manifest_path = _stored_file(destination_root, profile_id, manifest_name)
    manifest = _load_manifest(manifest_path)
    if manifest.get("manifest_version") == DEDUP_MANIFEST_VERSION:
        _validate_dedup_snapshot(destination_root, profile_id, manifest, expected_sha256)
        return manifest

    described = manifest.get("archive")
    if (
        not isinstance(described, dict)
        or not isinstance(described.get("size_bytes"), int)
        or not isinstance(described.get("sha256"), str)
    ):
        raise RestoreError("This backup's manifest has an unsupported format.")
    if expected_sha256 is not None and described["sha256"] != expected_sha256:
        raise RestoreError(
            "This backup's manifest does not match Blockstead's records "
            "and will not be restored."
        )
    if not archive_path.is_file():
        raise RestoreError("This backup's archive file no longer exists.")
    size_bytes = archive_path.stat().st_size
    if described.get("file_name") != file_name or described.get("size_bytes") != size_bytes:
        raise RestoreError("This backup's archive does not match its manifest.")
    if _sha256_of(archive_path) != described["sha256"]:
        raise RestoreError(
            "This backup failed checksum verification and will not be restored. "
            "The archive may be damaged."
        )
    return manifest


def _validated_members(
    archive: tarfile.TarFile, allowed_roots: frozenset[str]
) -> list[tarfile.TarInfo]:
    members = []
    for member in archive:
        if "\\" in member.name or "\x00" in member.name or ":" in member.name:
            raise RestoreError("This backup contains an unsafe file path and will not be restored.")
        name = PurePosixPath(member.name)
        if (
            name.is_absolute()
            or not name.parts
            or any(part in {"..", ""} for part in name.parts)
        ):
            raise RestoreError("This backup contains an unsafe file path and will not be restored.")
        if not member.isfile() and not member.isdir():
            raise RestoreError(
                "This backup contains links or special files and will not be restored."
            )
        if name.parts[0] not in allowed_roots:
            raise RestoreError(
                "This backup contains files outside its recorded world folders "
                "and will not be restored."
            )
        members.append(member)
    if not members:
        raise RestoreError("This backup's archive is empty.")
    return members


def _manifest_roots(manifest: dict[str, object]) -> tuple[str, ...]:
    included = manifest.get("included_paths")
    if (
        not isinstance(included, list)
        or not included
        or not all(
            isinstance(item, str)
            # A tampered manifest must not be able to point the world swap at
            # a parent, hidden, or nested path.
            and item
            and not item.startswith(".")
            and "/" not in item
            and "\\" not in item
            for item in included
        )
    ):
        raise RestoreError("This backup's manifest has an unsupported format.")
    return tuple(included)


def _materialize_dedup_snapshot(
    backup_dir: Path,
    directories: list[str],
    files: list[tuple[str, str, int]],
    staging: Path,
) -> int:
    staging_resolved = staging.resolve(strict=False)
    for rel_dir in directories:
        dir_target = staging / rel_dir
        if staging_resolved not in dir_target.resolve(strict=False).parents:
            raise RestoreError(
                "This backup contains an unsafe directory path and will not be restored."
            )
        dir_target.mkdir(parents=True, exist_ok=True)
    staged_bytes = 0
    for rel_path, sha, size in files:
        target = staging / rel_path
        if staging_resolved not in target.resolve(strict=False).parents:
            raise RestoreError("This backup contains an unsafe file path and will not be restored.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(backup_dir / _BLOBS_DIR / sha[:2] / sha, target)
        staged_bytes += size
    return staged_bytes


def plan_restore(
    destination_root: Path,
    profile_id: str,
    file_name: str,
    manifest_name: str,
    server_directory: Path,
    expected_sha256: str | None = None,
) -> RestorePlan:
    manifest = verify_backup_archive(
        destination_root, profile_id, file_name, manifest_name, expected_sha256
    )
    roots = _manifest_roots(manifest)
    total_bytes = 0
    if manifest.get("manifest_version") == DEDUP_MANIFEST_VERSION:
        described_inner = manifest["archive"]
        assert isinstance(described_inner, dict)
        total_bytes = cast(int, described_inner["size_bytes"])
    else:
        archive_path = _stored_file(destination_root, profile_id, file_name)
        try:
            with tarfile.open(archive_path, "r:*") as archive:
                for member in _validated_members(archive, frozenset(roots)):
                    total_bytes += max(member.size, 0)
        except tarfile.TarError as exc:
            raise RestoreError("This backup's archive could not be read.") from exc

    worlds_replaced = tuple(
        name for name in roots if (server_directory / name).exists()
    )
    required = total_bytes + RESTORE_DISK_MARGIN_BYTES
    available = shutil.disk_usage(server_directory).free
    if available < required:
        raise RestoreError(
            "There is not enough free disk space to restore this backup safely. "
            f"About {required // (1024 * 1024)} MB is needed."
        )
    described = manifest["archive"]
    assert isinstance(described, dict)
    described_size = described["size_bytes"]
    described_sha = described["sha256"]
    assert isinstance(described_size, int) and isinstance(described_sha, str)
    created_at = manifest.get("created_at")
    minecraft_version = manifest.get("minecraft_version")
    return RestorePlan(
        file_name=file_name,
        size_bytes=described_size,
        sha256=described_sha,
        included_paths=roots,
        worlds_replaced=worlds_replaced,
        required_bytes=required,
        available_bytes=available,
        created_at=created_at if isinstance(created_at, str) else None,
        minecraft_version=minecraft_version if isinstance(minecraft_version, str) else None,
    )


def perform_restore(
    destination_root: Path,
    profile_id: str,
    file_name: str,
    manifest_name: str,
    server_directory: Path,
    now: datetime,
    expected_sha256: str | None = None,
) -> RestoreResult:
    """Extract to staging, validate, then swap worlds while preserving originals."""

    plan = plan_restore(
        destination_root,
        profile_id,
        file_name,
        manifest_name,
        server_directory,
        expected_sha256,
    )
    manifest = verify_backup_archive(
        destination_root, profile_id, file_name, manifest_name, expected_sha256
    )
    staging = server_directory / _STAGING_NAME
    try:
        if staging.exists():
            rmtree(staging)
        staging.mkdir()
        restrict_to_owner(staging)
    except OSError as exc:
        raise RestoreError(describe_os_error(exc, staging)) from exc

    try:
        if manifest.get("manifest_version") == DEDUP_MANIFEST_VERSION:
            directories, files, _ = _validate_dedup_snapshot(
                destination_root, profile_id, manifest, expected_sha256
            )
            _materialize_dedup_snapshot(
                backup_directory(destination_root, profile_id), directories, files, staging
            )
        else:
            archive_path = _stored_file(destination_root, profile_id, file_name)
            with tarfile.open(archive_path, "r:*") as archive:
                if _DATA_FILTER is not None:
                    archive.extraction_filter = _DATA_FILTER
                for member in _validated_members(archive, frozenset(plan.included_paths)):
                    # Attributes are deliberately not preserved: extracted files get
                    # fresh service-account ownership and umask permissions.
                    archive.extract(member, path=staging, set_attrs=False)
    except (OSError, tarfile.TarError) as exc:
        # A RestoreError is about to be raised regardless of whether this
        # cleanup succeeds, so a failure here is genuinely best-effort.
        try:
            rmtree(staging)
        except OSError:
            pass
        raise RestoreError("The backup could not be unpacked for restore.") from exc

    present = [name for name in plan.included_paths if (staging / name).is_dir()]
    if tuple(present) != plan.included_paths:
        try:
            rmtree(staging)
        except OSError:
            pass
        raise RestoreError("The unpacked backup is missing an expected world folder.")

    stamp = now.strftime("pre-restore-%Y%m%d-%H%M%S")
    preserved: list[str] = []
    swapped: list[str] = []
    try:
        for name in plan.included_paths:
            target = server_directory / name
            keep_name = f"{name}.{stamp}"
            moved_away = False
            if target.exists():
                os.rename(target, server_directory / keep_name)
                moved_away = True
            try:
                os.rename(staging / name, target)
            except OSError:
                # Put this world's original straight back before unwinding.
                if moved_away:
                    os.rename(server_directory / keep_name, target)
                raise
            if moved_away:
                preserved.append(keep_name)
            swapped.append(name)
    except OSError as exc:
        # Walk the completed swaps back so the server keeps its original worlds.
        for name in reversed(swapped):
            restored_target = server_directory / name
            try:
                os.rename(restored_target, staging / name)
            except OSError:
                continue
            keep_name = f"{name}.{stamp}"
            if (server_directory / keep_name).exists():
                try:
                    os.rename(server_directory / keep_name, restored_target)
                except OSError:
                    pass
        raise RestoreError(
            "The restore could not replace the world folders. "
            "The original worlds were kept, some possibly under their "
            f"{stamp} names."
        ) from exc

    # The world swap above already fully succeeded; removing the now-empty
    # staging folder is tidiness, not correctness. A leftover folder is
    # picked up and removed by the next restore's leading cleanup instead.
    try:
        rmtree(staging)
    except OSError:
        pass
    return RestoreResult(restored_paths=tuple(swapped), preserved_paths=tuple(preserved))


def perform_recovery_drill(
    destination_root: Path,
    profile_id: str,
    file_name: str,
    manifest_name: str,
    server_directory: Path,
    drill_root: Path,
    expected_sha256: str | None = None,
) -> RecoveryDrillResult:
    """Verify and unpack a backup into private temporary storage only.

    This deliberately shares restore validation with ``perform_restore`` but
    never points extraction at the server directory and never renames a live
    world. The temporary directory is removed on every exit path.
    """

    started = datetime.now(UTC)
    plan = plan_restore(
        destination_root,
        profile_id,
        file_name,
        manifest_name,
        server_directory,
        expected_sha256,
    )
    try:
        drill_root.mkdir(parents=True, exist_ok=True)
        restrict_to_owner(drill_root)
        available = shutil.disk_usage(drill_root).free
    except OSError as exc:
        raise RestoreError(describe_os_error(exc, drill_root)) from exc
    if available < plan.required_bytes:
        raise RestoreError(
            "There is not enough free disk space to stage this recovery drill safely. "
            f"About {plan.required_bytes // (1024 * 1024)} MB is needed."
        )

    manifest = verify_backup_archive(
        destination_root, profile_id, file_name, manifest_name, expected_sha256
    )
    try:
        with tempfile.TemporaryDirectory(
            prefix=f"recovery-{profile_id[:8]}-", dir=drill_root
        ) as temporary:
            staging = Path(temporary)
            staged_bytes = 0
            try:
                if manifest.get("manifest_version") == DEDUP_MANIFEST_VERSION:
                    directories, files, _ = _validate_dedup_snapshot(
                        destination_root, profile_id, manifest, expected_sha256
                    )
                    staged_bytes = _materialize_dedup_snapshot(
                        backup_directory(destination_root, profile_id),
                        directories,
                        files,
                        staging,
                    )
                else:
                    archive_path = _stored_file(destination_root, profile_id, file_name)
                    with tarfile.open(archive_path, "r:*") as archive:
                        if _DATA_FILTER is not None:
                            archive.extraction_filter = _DATA_FILTER
                        for member in _validated_members(
                            archive, frozenset(plan.included_paths)
                        ):
                            if member.isfile():
                                staged_bytes += max(member.size, 0)
                            archive.extract(member, path=staging, set_attrs=False)
            except (OSError, tarfile.TarError) as exc:
                raise RestoreError(
                    "The backup could not be staged for a recovery drill."
                ) from exc

            present = [name for name in plan.included_paths if (staging / name).is_dir()]
            if tuple(present) != plan.included_paths:
                raise RestoreError("The staged backup is missing an expected world folder.")
    except OSError as exc:
        raise RestoreError("Private recovery staging storage is unavailable.") from exc

    elapsed = datetime.now(UTC) - started
    return RecoveryDrillResult(
        staged_paths=plan.included_paths,
        staged_bytes=staged_bytes,
        duration_ms=max(0, int(elapsed.total_seconds() * 1000)),
    )


@dataclass(frozen=True)
class RetentionEntry:
    backup_id: str
    created_at: datetime
    size_bytes: int


def select_expired(
    entries: list[RetentionEntry],
    now: datetime,
    keep_count: int | None,
    keep_days: int | None,
    max_total_mb: int | None,
) -> list[str]:
    """Choose completed backups that retention should remove.

    ``entries`` must contain only completed backups whose archives still exist.
    The newest entry is never selected: the only known-good backup survives
    every policy.
    """

    ordered = sorted(entries, key=lambda entry: entry.created_at, reverse=True)
    if len(ordered) <= 1:
        return []
    expired: dict[str, bool] = {}
    if keep_count is not None:
        for entry in ordered[max(keep_count, 1):]:
            expired[entry.backup_id] = True
    if keep_days is not None:
        cutoff = now - timedelta(days=keep_days)
        for entry in ordered[1:]:
            if entry.created_at < cutoff:
                expired[entry.backup_id] = True
    if max_total_mb is not None:
        budget = max_total_mb * 1024 * 1024
        used = ordered[0].size_bytes
        for entry in ordered[1:]:
            used += entry.size_bytes
            if used > budget:
                expired[entry.backup_id] = True
    return [entry.backup_id for entry in ordered if entry.backup_id in expired]


def export_portable_archive(
    destination_root: Path,
    profile_id: str,
    manifest_name: str,
    output_path: Path,
    expected_sha256: str | None = None,
) -> None:
    """Materialize a verified deduplicated snapshot into a portable ``.tar.gz``."""

    manifest_path = _stored_file(destination_root, profile_id, manifest_name)
    manifest = _load_manifest(manifest_path)
    if manifest.get("manifest_version") != DEDUP_MANIFEST_VERSION:
        raise RestoreError("Only deduplicated snapshots need portable archive export.")
    directories, files, _ = _validate_dedup_snapshot(
        destination_root, profile_id, manifest, expected_sha256
    )
    directory = backup_directory(destination_root, profile_id)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = output_path.with_name(f".{output_path.name}.partial")
    try:
        with tarfile.open(
            partial_path, "w:gz", compresslevel=1, format=tarfile.PAX_FORMAT
        ) as archive:
            for rel_dir in directories:
                info = tarfile.TarInfo(rel_dir)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
            for rel_path, sha, _ in files:
                blob = directory / _BLOBS_DIR / sha[:2] / sha
                archive.add(blob, arcname=rel_path, recursive=False)
        restrict_to_owner(partial_path)
        os.replace(partial_path, output_path)
    except (OSError, tarfile.TarError) as exc:
        partial_path.unlink(missing_ok=True)
        raise RestoreError("Could not build a portable download archive for this backup.") from exc


def prune_unreferenced_blobs(directory: Path) -> int:
    """Remove deduplicated blobs no longer referenced by any surviving manifest."""

    blobs_root = directory / _BLOBS_DIR
    if not blobs_root.is_dir():
        return 0
    referenced: set[str] = set()
    for manifest_file in directory.glob("*.manifest.json"):
        try:
            loaded = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Keep referenced hashes conservative if any manifest cannot be read.
            return 0
        if not isinstance(loaded, dict) or loaded.get("manifest_version") != DEDUP_MANIFEST_VERSION:
            continue
        files = loaded.get("files")
        if not isinstance(files, list):
            return 0
        for entry in files:
            if isinstance(entry, dict):
                sha = entry.get("sha256")
                if isinstance(sha, str) and _HEX_SHA256.fullmatch(sha):
                    referenced.add(sha)

    removed = 0
    for shard in list(blobs_root.iterdir()):
        if not shard.is_dir() or shard.is_symlink():
            continue
        for blob in list(shard.iterdir()):
            if not blob.is_file() or blob.is_symlink() or blob.name.startswith("."):
                continue
            if blob.name not in referenced:
                try:
                    blob.unlink()
                    removed += 1
                except OSError:
                    continue
        try:
            if not any(shard.iterdir()):
                shard.rmdir()
        except OSError:
            pass
    return removed
