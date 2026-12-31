"""Isolated Compose fixture and cgroup measurements for the capacity benchmark."""

import importlib.util
import json
import os
import random
import struct
import subprocess
import zlib
from ipaddress import IPv4Network
from pathlib import Path
from secrets import token_hex

from staging_smoke_support import ROOT, LocalStack

# MiB, including the mock and maintenance jobs; CPU caps are shared via cpuset.
MEMORY = {
    2: (128, 640, 640, 2048, 256, 96, 144, 144),
    4: (192, 1152, 1280, 3072, 384, 128, 256, 256),
    8: (256, 2048, 2560, 6144, 768, 192, 512, 512),
}
SERVICES = ("web", "api", "db", "asr", "transcription", "meta-mock", "migrate", "ops")


def load_fixture(filename: str):
    spec = importlib.util.spec_from_file_location(filename, ROOT / "deploy" / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(
    directory: Path, sample: Path, cpus: str, port: int, concurrency: int, subnet: IPv4Network,
) -> LocalStack:
    endpoint = subprocess.check_output(
        ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], text=True,
    ).strip()
    if not os.environ.get("DOCKER_CONTEXT"):
        endpoint = os.environ.get("DOCKER_HOST", endpoint)
    if not endpoint.startswith("unix://") or not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        raise ValueError("Use a local Linux Docker engine with cgroup v2.")
    for key in tuple(os.environ):
        if key.startswith(("BI3LI_", "META_", "COMPOSE_", "ASR_")):
            del os.environ[key]
    count = len(cpus.split(","))
    env = load_fixture("staging-smoke.py").provision(
        directory, sample, "staging-12.4", ROOT / ".local/deploy-models", port, subnet,
    )
    settings = {
        "ASR_MAX_AUDIO_SECONDS": "120",
        "ASR_CONCURRENCY": str(concurrency),
        "BI3LI_ASR_THREADS": str(min(3, count)),
        "BI3LI_ASR_CPUS": str(min(3, count)),
        "BI3LI_MEDIA_MAX_UPLOAD_BYTES": "16000000",
        "BI3LI_MEDIA_MAX_STORAGE_BYTES": "10000000000",
        "BI3LI_PROTECTION_WEBSOCKET_PER_OWNER": "6",
        "BI3LI_PROTECTION_EXPENSIVE_ATTEMPTS": "60",
        "BI3LI_OPS_DISK_MIN_FREE_PERCENT": "1",
    }
    lines = [line for line in env.read_text().splitlines() if line.split("=", 1)[0] not in settings]
    lines.extend(f"{key}={value}" for key, value in settings.items())
    env.write_text("\n".join(lines) + "\n")
    assets = directory / "capacity-media"
    assets.mkdir()
    limits = {}
    for service, memory in zip(SERVICES, MEMORY[count], strict=True):
        limits[service] = {"cpuset": cpus, "mem_limit": f"{memory}m", "memswap_limit": f"{memory}m"}
    limits["asr"]["ulimits"] = {"core": 0}
    limits["meta-mock"]["volumes"] = [f"{assets}:/capacity-media:ro,z"]
    limits["api"]["environment"] = {"META_OUTBOUND_ENABLED": "false", "DEEPSEEK_ENABLED": "false"}
    overlay = directory / "capacity.json"
    overlay.write_text(json.dumps({"services": limits}))
    (directory / "repository-key").write_text(token_hex(32))
    (directory / "repository-key").chmod(0o444)
    (directory / "gpg-home").mkdir(mode=0o700)
    return LocalStack(env, [str(directory / "mock.yaml"), str(overlay)], directory,
                      directory / "repository", f"bi3li-capacity-{token_hex(4)}", port, restore=False)


def encode(source: Path, destination: Path, *, copies: int = 1) -> float:
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-stream_loop", str(copies - 1),
         "-i", str(source), "-c:a", "libopus", "-b:a", "24k", str(destination)],
        check=True,
    )
    return float(subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", destination],
        text=True,
    ))


def build_assets(assets: Path, sample: Path) -> dict[str, float]:
    durations = {str(2000 + i): encode(sample, assets / f"{2000+i}.ogg", copies=count)
                 for i, count in enumerate((2, 5, 10))}
    random_bytes = random.Random(1245)

    def chunk(name: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    for media_id, side in ((3000, 320), (3001, 640)):
        pixels = b"".join(b"\0" + random_bytes.randbytes(side * 3) for _ in range(side))
        header = struct.pack(">2I5B", side, side, 8, 2, 0, 0, 0)
        (assets / f"{media_id}.png").write_bytes(
            b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels))
            + chunk(b"IEND", b""),
        )
    return durations


def cgroups(stack: LocalStack) -> dict[str, Path]:
    paths = {}
    for service in SERVICES[:6]:
        container = stack.compose("ps", "-q", service, capture=True)
        pid = int(stack.run("docker", "inspect", "-f", "{{.State.Pid}}", container, capture=True))
        relative_path = Path(f"/proc/{pid}/cgroup").read_text().strip().removeprefix("0::/")
        paths[service] = Path("/sys/fs/cgroup") / relative_path
    return paths


def counters(path: Path) -> dict[str, int]:
    cpu = dict(line.split() for line in (path / "cpu.stat").read_text().splitlines())
    events = dict(line.split() for line in (path / "memory.events").read_text().splitlines())
    usage = int((path / "memory.current").read_text())
    cache = dict(line.split() for line in (path / "memory.stat").read_text().splitlines())
    io_bytes = sum(
        int(field.partition("=")[2]) for line in (path / "io.stat").read_text().splitlines()
        for field in line.split()[1:] if field.startswith(("rbytes=", "wbytes="))
    )
    return {"cpu_us": int(cpu["usage_usec"]), "throttled_us": int(cpu["throttled_usec"]),
            "oom_kill": int(events["oom_kill"]), "memory_bytes": usage,
            "working_bytes": usage - int(cache["inactive_file"]), "io_bytes": io_bytes}
