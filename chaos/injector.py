"""Bounded, opt-in fault drills for an isolated local Compose project."""
import argparse
import os
import signal
import time
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

import docker
import pymysql
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parent
Category = Literal["db", "cache_mq", "code_jvm", "network_config", "cascading"]


class Injection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["lock", "slow", "pause", "delay", "config"]
    duration_sec: int = Field(ge=1, le=30)
    delay_ms: int | None = Field(None, ge=1, le=1500)
    row_id: int | None = Field(None, ge=1, le=1000)
    profile: str | None = Field(None, pattern=r"^[a-z][a-z0-9_]{1,48}$")

    @model_validator(mode="after")
    def check_parameters(self):
        required = {"lock": "row_id", "delay": "delay_ms", "config": "profile"}
        for action, key in required.items():
            if (self.action == action) != (getattr(self, key) is not None):
                raise ValueError(f"Invalid {key} for {self.action}")
        return self


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)
    id: str = Field(pattern=r"^l[123]_[a-z0-9_]+$")
    level: Literal["L1", "L2", "L3"]
    title: str
    category: Category
    target_service: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    injection_spec: Injection
    expected_root_cause_category: Category
    expected_keywords: list[str] = Field(min_length=1)
    signal: str


def scenarios():
    items = {}
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        item = Scenario.model_validate(yaml.safe_load(path.read_text(encoding="utf-8-sig")))
        if path.stem != item.id or not item.id.startswith(item.level.lower() + "_"):
            raise ValueError(path)
        items[item.id] = item
    return items


def database(container, spec):
    bindings = container.ports.get("3306/tcp") or []
    if len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
        raise ValueError("Require loopback-only MySQL mapping")
    with pymysql.connect(host="127.0.0.1", port=int(bindings[0]["HostPort"]),
                         database="opsgraph_lab", user="chaos_lab",
                         password=os.environ["CHAOS_LAB_PASSWORD"], autocommit=False,
                         connect_timeout=3, read_timeout=spec.duration_sec + 4) as db:
        try:
            with db.cursor() as cursor:
                cursor.execute("SET SESSION innodb_lock_wait_timeout=2")
                if spec.action == "slow":
                    cursor.execute("SELECT SLEEP(%s)", (spec.duration_sec,))
                else:
                    cursor.execute("SELECT id FROM probes WHERE id=%s FOR UPDATE", (spec.row_id,))
                    if not cursor.fetchone():
                        raise RuntimeError("Missing lab probe row")
                    time.sleep(spec.duration_sec)
        finally:
            db.rollback()


def apply(container, spec):
    if container.status != "running":
        raise RuntimeError("Target is not running")
    if spec.action in ("lock", "slow"):
        database(container, spec)
    elif spec.action == "pause":
        container.pause()
        try:
            time.sleep(spec.duration_sec)
        finally:
            container.unpause()
    else:
        # The target owns the reversible profile and expires it independently.
        token = uuid4().hex
        def control(*args):
            result = container.exec_run(["/opt/opsgraph/faultctl", *args])
            if result.exit_code:
                raise RuntimeError(f"faultctl {args[0]} failed for lease {token}")

        try:
            control("apply", token, spec.action, str(spec.profile or spec.delay_ms),
                    str(spec.duration_sec))
            time.sleep(spec.duration_sec)
        finally:
            control("reset", token)


def inject(item, mode="mock", dry_run=False, project=None):
    spec = item.injection_spec
    print(item.id, item.target_service, spec.model_dump(exclude_none=True), mode, "dry-run" if dry_run else "")
    if mode == "mock" or dry_run:
        return
    if mode != "live" or not project or not project.endswith("-lab"):
        raise ValueError("Explicit isolated --project NAME-lab required")
    socket = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
    labels = [f"com.docker.compose.project={project}",
              f"com.docker.compose.service={item.target_service}", "opsgraph.chaos=enabled"]
    with closing(docker.DockerClient(base_url=socket, timeout=10)) as client:
        matches = client.containers.list(filters={"label": labels})
        if len(matches) != 1:
            raise RuntimeError("Require exactly one opted-in Compose target")
        apply(matches[0], spec)


if __name__ == "__main__":
    items = scenarios()
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", required=True, choices=items)
    parser.add_argument("--mode", choices=["live", "mock"], default="mock")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--project")
    args = parser.parse_args()

    def stop(*_):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, stop)
    inject(items[args.scenario], args.mode, args.dry_run, args.project)
