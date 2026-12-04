"""One-shot infra setup: apply (or upgrade) the schema, prepare the artifact
store, pull the trial image. Run after `docker compose up -d postgres`:

    python -m breakwater.core.setup

Works from an installed wheel: the schema ships as package data. Re-running it
is safe, and is how an existing database picks up new columns. The artifact
step creates a local directory by default; it only talks to S3/MinIO when
BW_ARTIFACTS is an s3:// location.
"""
import asyncio
import subprocess
import sys
import time
from importlib import resources

import asyncpg

from .config import CFG
from . import db, storage
from .runner import ensure_image


def start_services(services=("postgres",), wait_s: int = 60):
    """Start the local containers the queue needs and wait until they report
    healthy. A container that already exists under its fixed name is started
    as it is, whoever created it; the rest come from the packaged compose file."""
    missing = [s for s in services
               if subprocess.run(["docker", "start", f"breakwater-{s}"],
                                 capture_output=True).returncode]
    if missing:
        compose = str(resources.files("breakwater.core") / "compose.yml")
        subprocess.run(["docker", "compose", "-f", compose, "-p", "breakwater", "up", "-d",
                        "--wait", *missing], check=True)
    for s in set(services) - set(missing):
        for _ in range(wait_s):
            health = subprocess.run(
                ["docker", "inspect", "-f", "{{if .State.Health}}{{.State.Health.Status}}{{end}}",
                 f"breakwater-{s}"], capture_output=True, text=True).stdout.strip()
            if health in ("healthy", ""):         # "" = the container declares no health check
                break
            time.sleep(1)
        else:
            raise SystemExit(f"breakwater-{s} did not become healthy in {wait_s} s")


async def apply_schema():
    for attempt in range(30):
        try:
            conn = await asyncpg.connect(CFG.dsn)
            break
        except Exception:
            if attempt == 29:
                raise
            await asyncio.sleep(1)
    try:
        await db.apply_schema(conn)
    finally:
        await conn.close()
    print("schema applied")


def main():
    asyncio.run(apply_schema())
    print(f"artifact store ready: {storage.ensure_store()}")
    # The subprocess executor (Kubernetes) never talks to a Docker daemon.
    if CFG.executor == "docker":
        ensure_image()
        print(f"image '{CFG.docker_image}' ready")


if __name__ == "__main__":
    sys.exit(main())
