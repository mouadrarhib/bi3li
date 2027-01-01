"""Local, fixture-only helpers shared with the production recovery drill."""

import importlib.util
import json
import os
import ssl
import subprocess
from ipaddress import IPv4Network
from pathlib import Path
from secrets import token_hex

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = "/api/v1"


class LocalStack:
    def __init__(self, env_file: Path, names: list[str], directory: Path,
                 repo: Path, project: str, port: int, *, restore: bool) -> None:
        files = ["compose.yaml", "compose.backup.yaml", *names]
        if restore:
            files.append("compose.recovery.yaml")
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("BI3LI_", "META_", "COMPOSE_"))
        }
        self.env.update({
            "COMPOSE_FILE": ":".join(files),
            "COMPOSE_PROJECT_NAME": project,
            "BI3LI_CONFIG_ENV": str(env_file),
            "BI3LI_CONFIG_SECRETS": str(directory),
            "BI3LI_BACKUP_REPOSITORY": str(repo),
            "BI3LI_BACKUP_KEY_FILE": str(directory / ("escrow-copy" if restore else "repository-key")),
            "BI3LI_CONFIRM_ISOLATED": "YES" if restore else "",
            "GNUPGHOME": str(directory / "gpg-home"),
        })
        self.env_file = env_file
        self.port = port
        self.repo = repo
        self.directory = directory

    def run(self, *args: str, capture=False, data: bytes | None = None, extra=None) -> str:
        output = subprocess.run(
            args, cwd=ROOT, env={**self.env, **(extra or {})}, check=True,
            stdout=subprocess.PIPE if capture else None, input=data,
        ).stdout
        return output.decode().strip() if output is not None else ""

    def compose(self, *args: str, **kwargs) -> str:
        return self.run("docker", "compose", "--env-file", str(self.env_file), *args, **kwargs)

    def sql(self, query: str) -> str:
        return self.compose("exec", "-T", "--user", "postgres", "db", "psql", "-X", "-qAt",
                            "-U", "postgres", "-d", "bi3li", "-v", "ON_ERROR_STOP=1", "-c", query,
                            capture=True)

    def python(self, code: str, *args: str) -> str:
        return self.compose("exec", "-T", "api", "bi3li-entrypoint", "python", "-", *args,
                            capture=True, data=code.encode())

    def oneoff(self, code: str, *args: str) -> str:
        return self.compose(
            "run", "--rm", "--no-deps", "-T", "-e", "BI3LI_RETENTION_ALLOW_ERASURE=true",
            "ops", "python", "-", *args, capture=True, data=code.encode(),
        )

    def recovery(self, *args: str, remote: str | None = None) -> None:
        self.run("bash", "scripts/bi3li-recovery.sh", *args,
                 extra={"BI3LI_BACKUP_REMOTE": remote} if remote else None)

    def start(self) -> None:
        self.compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120")

    def client(self) -> httpx.Client:
        certificate = self.compose("exec", "-T", "web", "cat",
                                   "/data/caddy/pki/authorities/local/root.crt", capture=True)
        context = ssl.create_default_context(cadata=certificate)
        origin = f"https://localhost:{self.port}"
        return httpx.Client(base_url=origin, verify=context, trust_env=False,
                            headers={"Origin": origin}, timeout=10)

    def verify_page(self, token: str) -> None:
        self.run("node", str(ROOT / "deploy/recovery-browser.mjs"),
                 data=json.dumps({"port": self.port, "token": token}).encode())


def fixtures(
    directory: Path, sample: Path, subnet: IPv4Network, source_port: int, restore_port: int,
    *, release: str,
) -> tuple[LocalStack, LocalStack]:
    context = subprocess.check_output(["docker", "context", "inspect", "--format",
                                       "{{.Endpoints.docker.Host}}"], text=True).strip()
    endpoint = context if os.environ.get("DOCKER_CONTEXT") else os.environ.get("DOCKER_HOST", context)
    if not endpoint.startswith("unix://"):
        raise ValueError("Run the synthetic recovery drill against a local Docker engine.")
    for name in tuple(os.environ):
        if name.startswith(("BI3LI_", "META_", "COMPOSE_")):
            del os.environ[name]
    spec = importlib.util.spec_from_file_location("staging_fixture", ROOT / "deploy/staging-smoke.py")
    assert spec and spec.loader
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    env_file = fixture.provision(directory, sample, release, ROOT / ".local/deploy-models",
                                 source_port, subnet)
    # Use the same fixture credentials and model assets against a distinct cluster.
    env_file.write_text(env_file.read_text() + (
        "BI3LI_PROTECTION_EXPENSIVE_ATTEMPTS=90\nBI3LI_OPS_DISK_MIN_FREE_PERCENT=1\n"
    ))
    other_env = directory / "restored.env"
    alternate = IPv4Network((int(subnet.network_address) + subnet.num_addresses, subnet.prefixlen))
    other_env.write_text(env_file.read_text().replace(
        str(subnet), str(alternate)
    ).replace(str(subnet[2]), str(alternate[2])).replace(str(subnet[3]), str(alternate[3])))
    other_env.write_text(other_env.read_text().replace(
        f":{source_port}\n", f":{restore_port}\n"
    ).replace(
        f"BI3LI_HTTPS_PORT={source_port}\n", f"BI3LI_HTTPS_PORT={restore_port}\n"
    ).replace(
        f"BI3LI_HTTP_PORT={source_port - 1}\n", f"BI3LI_HTTP_PORT={restore_port - 1}\n"
    ))
    target_repo = directory / "copy-repository"
    target_repo.mkdir()
    (directory / "repository-key").write_text(token_hex(32))
    (directory / "repository-key").chmod(0o444)
    (directory / "escrow-copy").write_bytes((directory / "repository-key").read_bytes())
    (directory / "escrow-copy").chmod(0o444)
    (directory / "gpg-home").mkdir(mode=0o700)
    (directory / "accepted").touch()
    (directory / "accepted").chmod(0o666)  # Only the fixture binds it; parent directory is private.
    source_send = directory / "simulated-outbound.yaml"
    source_send.write_text(f"""
services:
  api:
    environment:
      META_OUTBOUND_ENABLED: "true"
  meta-mock:
    environment:
      BI3LI_TEST_AMBIGUOUS_FILE: /fixture/accepted
    volumes:
      - {directory}/accepted:/fixture/accepted:rw,z
""")
    label = f"bi3li-drill-{token_hex(4)}"
    mock = str(directory / "mock.yaml")
    return (
        LocalStack(env_file, [mock, str(source_send)], directory, directory / "source-repository",
                   label + "-source", source_port, restore=False),
        LocalStack(other_env, [mock], directory, target_repo, label + "-restored", restore_port, restore=True),
    )
