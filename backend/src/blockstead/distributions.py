"""Distribution adapters for recognized server folder layouts.

Recognition and launch planning only ever read the folder; nothing here
executes, moves, or rewrites imported files.
"""

import os
from dataclasses import dataclass
from pathlib import Path


class LaunchPlanError(ValueError):
    """The folder does not contain a launchable layout for its distribution."""


VALID_GC_PRESETS = frozenset({"default", "aikar_g1gc"})

_AIKAR_COMMON_PREFIX = (
    "-XX:+UseG1GC",
    "-XX:+ParallelRefProcEnabled",
    "-XX:MaxGCPauseMillis=200",
    "-XX:+UnlockExperimentalVMOptions",
    "-XX:+DisableExplicitGC",
    "-XX:+AlwaysPreTouch",
)
_AIKAR_STANDARD_TIER = (
    "-XX:G1NewSizePercent=30",
    "-XX:G1MaxNewSizePercent=40",
    "-XX:G1HeapRegionSize=8M",
    "-XX:G1ReservePercent=20",
    "-XX:G1MixedGCLiveThresholdPercent=90",
    "-XX:InitiatingHeapOccupancyPercent=15",
)
_AIKAR_LARGE_TIER = (
    "-XX:G1NewSizePercent=40",
    "-XX:G1MaxNewSizePercent=50",
    "-XX:G1HeapRegionSize=16M",
    "-XX:G1ReservePercent=15",
    "-XX:G1MixedGCLiveThresholdPercent=90",
    "-XX:InitiatingHeapOccupancyPercent=20",
)
_AIKAR_COMMON_SUFFIX = (
    "-XX:G1HeapWastePercent=5",
    "-XX:G1MixedGCCountTarget=4",
    "-XX:G1RSetUpdatingPauseTimePercent=5",
    "-XX:SurvivorRatio=32",
    "-XX:+PerfDisableSharedMem",
    "-XX:MaxTenuringThreshold=1",
)


def build_jvm_flags(
    min_memory_mb: int | None,
    max_memory_mb: int | None,
    gc_preset: str = "default",
) -> list[str]:
    """Construct validated JVM heap and garbage-collector flags."""
    if gc_preset not in VALID_GC_PRESETS:
        raise ValueError(f"Unsupported JVM GC preset: {gc_preset}")
    if min_memory_mb is not None and max_memory_mb is not None and min_memory_mb > max_memory_mb:
        raise ValueError("Minimum heap memory cannot exceed maximum heap memory.")
    flags: list[str] = []
    if min_memory_mb is not None:
        flags.append(f"-Xms{min_memory_mb}M")
    if max_memory_mb is not None:
        flags.append(f"-Xmx{max_memory_mb}M")
    if gc_preset == "aikar_g1gc":
        large_heap = max_memory_mb is not None and max_memory_mb >= 12288
        flags.extend(_AIKAR_COMMON_PREFIX)
        flags.extend(_AIKAR_LARGE_TIER if large_heap else _AIKAR_STANDARD_TIER)
        flags.extend(_AIKAR_COMMON_SUFFIX)
    return flags


@dataclass(frozen=True)
class DistributionInfo:
    key: str
    label: str
    extension_directory: str | None  # "plugins", "mods", or None


DISTRIBUTIONS: dict[str, DistributionInfo] = {
    "vanilla": DistributionInfo("vanilla", "Vanilla Minecraft", None),
    "paper": DistributionInfo("paper", "Paper", "plugins"),
    "fabric": DistributionInfo("fabric", "Fabric", "mods"),
    "forge": DistributionInfo("forge", "Forge", "mods"),
    "quilt": DistributionInfo("quilt", "Quilt", "mods"),
    "neoforge": DistributionInfo("neoforge", "NeoForge", "mods"),
    "unknown": DistributionInfo("unknown", "Unknown", None),
}

PAPER_MARKERS = frozenset({"paper.yml", "paper-global.yml", "config"})


def detect_distribution(folder: Path) -> str:
    """Classify a server folder by its marker files. Read-only."""
    names = {entry.name for entry in folder.iterdir()}
    if "paper.yml" in names or "paper-global.yml" in names:
        return "paper"
    if (folder / "config" / "paper-global.yml").is_file():
        return "paper"
    if "fabric-server-launch.jar" in names or "fabric-server-launcher.properties" in names:
        return "fabric"
    if "quilt-server-launch.jar" in names or "quilt-server-launcher.properties" in names:
        return "quilt"
    if any(name.startswith("neoforge-") and name.endswith(".jar") for name in names):
        return "neoforge"
    if (folder / "libraries" / "net" / "neoforged" / "neoforge").is_dir():
        return "neoforge"
    if any(name.startswith("forge-") and name.endswith(".jar") for name in names):
        return "forge"
    if (folder / "libraries" / "net" / "minecraftforge" / "forge").is_dir():
        return "forge"
    if "server.properties" in names and ("server.jar" in names or "fake-server.json" in names):
        return "vanilla"
    return "unknown"


def _version_tuple(minecraft_version: str) -> tuple[int, ...] | None:
    parts = minecraft_version.strip().split(".")
    try:
        return tuple(int(part) for part in parts)
    except ValueError:
        return None


def required_java_major(minecraft_version: str | None) -> int | None:
    """Minimum Java major version for a Minecraft version, or None if unknown."""
    if minecraft_version is None:
        return None
    version = _version_tuple(minecraft_version)
    if version is None or len(version) < 2:
        return None
    # Year-based versions (26.1 and later) replaced the 1.x scheme and must be
    # matched first: (26, 2) also compares greater than every 1.x threshold.
    if version[0] >= 26:
        return 25
    if version >= (1, 20, 5):
        return 21
    if version >= (1, 18):
        return 17
    if version >= (1, 17):
        return 16
    return 8


def _single_top_level_jar(folder: Path, exclude: frozenset[str] = frozenset()) -> Path:
    jars = sorted(
        entry
        for entry in folder.iterdir()
        if entry.is_file() and entry.suffix == ".jar" and entry.name not in exclude
    )
    if not jars:
        raise LaunchPlanError("No server jar was found in this folder.")
    if len(jars) > 1:
        raise LaunchPlanError(
            "Multiple jar files were found; Blockstead cannot decide which one is the server."
        )
    return jars[0]


def _loader_args_file(folder: Path, distribution: str) -> Path:
    coordinates = {
        "forge": ("minecraftforge", "forge"),
        "neoforge": ("neoforged", "neoforge"),
    }
    group, artifact = coordinates[distribution]
    base = folder / "libraries" / "net" / group / artifact
    file_name = "win_args.txt" if os.name == "nt" else "unix_args.txt"
    candidates = sorted(base.glob(f"*/{file_name}")) if base.is_dir() else []
    if not candidates:
        raise LaunchPlanError(
            f"This {DISTRIBUTIONS[distribution].label} folder has no installed launch files. "
            f"Run the {DISTRIBUTIONS[distribution].label} installer in it first."
        )
    if len(candidates) > 1:
        raise LaunchPlanError(
            f"Multiple {DISTRIBUTIONS[distribution].label} versions are installed in this "
            "folder; remove all but one."
        )
    return candidates[0]


def launch_arguments(
    distribution: str,
    folder: Path,
    java_executable: str = "java",
    *,
    min_memory_mb: int | None = None,
    max_memory_mb: int | None = None,
    gc_preset: str = "default",
) -> tuple[str, ...]:
    """Build the exec argument array for a recognized distribution.

    Raises LaunchPlanError when the folder cannot be launched as-is.
    """
    jvm_flags = build_jvm_flags(min_memory_mb, max_memory_mb, gc_preset)
    if distribution == "vanilla":
        jar = folder / "server.jar"
        if not jar.is_file():
            raise LaunchPlanError("This vanilla profile does not contain server.jar.")
        return (java_executable, *jvm_flags, "-jar", str(jar), "nogui")
    if distribution == "paper":
        jar = folder / "server.jar"
        if not jar.is_file():
            jar = _single_top_level_jar(folder)
        return (java_executable, *jvm_flags, "-jar", str(jar), "nogui")
    if distribution == "fabric":
        jar = folder / "fabric-server-launch.jar"
        if not jar.is_file():
            raise LaunchPlanError("This Fabric profile does not contain fabric-server-launch.jar.")
        return (java_executable, *jvm_flags, "-jar", str(jar), "nogui")
    if distribution == "quilt":
        jar = folder / "quilt-server-launch.jar"
        if not jar.is_file():
            raise LaunchPlanError("This Quilt profile does not contain quilt-server-launch.jar.")
        return (java_executable, *jvm_flags, "-jar", str(jar), "nogui")
    if distribution in {"forge", "neoforge"}:
        try:
            args_file = _loader_args_file(folder, distribution)
        except LaunchPlanError:
            # Forge 1.16 and older used a directly launchable universal/server jar.
            if distribution != "forge":
                raise
            legacy = sorted(
                entry
                for entry in folder.glob("forge-*.jar")
                if "installer" not in entry.name and entry.is_file()
            )
            if len(legacy) == 1:
                return (java_executable, *jvm_flags, "-jar", str(legacy[0]), "nogui")
            raise
        arguments = [java_executable, *jvm_flags]
        if (folder / "user_jvm_args.txt").is_file():
            arguments.append("@user_jvm_args.txt")
        arguments.extend((f"@{args_file.relative_to(folder).as_posix()}", "nogui"))
        return tuple(arguments)
    raise LaunchPlanError("Blockstead does not know how to launch this distribution.")
