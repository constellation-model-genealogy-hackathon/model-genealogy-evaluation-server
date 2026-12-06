#!/usr/bin/python3
"""Enroll a hackathon VM and send its latest resource usage to the evaluator."""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

CONFIG = Path("/etc/genealogy-hackathon/node-registration.json")
MODEL_CACHE = Path("/var/cache/genealogy-hackathon/hub")


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send(origin, path, key, payload, method):
    request = Request(
        origin + path,
        method=method,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "GenealogyNode/1.0",
        },
    )
    try:
        with build_opener(NoRedirects()).open(request, timeout=10) as response:
            return json.load(response) if response.status != 204 else None
    except HTTPError as error:
        raise SystemExit(f"Evaluator {method} {path} failed (HTTP {error.code}).") from None
    except (URLError, OSError, ValueError):
        raise SystemExit("Could not reach the evaluator or read its response.") from None


def private_write(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(value)
            handle.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def install():
    config = json.loads(sys.stdin.read(4096))
    origin = config["origin"].rstrip("/")
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not re.fullmatch(r"https://[a-zA-Z0-9.:-]+", origin)
    ):
        raise SystemExit("Use the evaluator's HTTPS origin.")
    node_id = str(UUID(config["node_id"]))
    team_id = str(UUID(config["team_id"]))
    key = config["node_key"]
    if not re.fullmatch(r"[a-f0-9]{64}", key):
        raise SystemExit("The scoped telemetry credential is required.")
    private_write(
        CONFIG,
        json.dumps({"origin": origin, "node_id": node_id, "team_id": team_id, "node_key": key})
        + "\n",
    )
    subprocess.run(["systemctl", "enable", "--now", "genealogy-node-telemetry.timer"], check=True)
    subprocess.run(
        ["systemctl", "start", "--no-block", "genealogy-node-telemetry.service"], check=True
    )


def cpu_sample():
    with open("/proc/stat") as handle:
        values = list(map(int, handle.readline().split()[1:9]))
    return sum(values), values[3] + values[4]


def cpu_usage():
    started, idle_before = cpu_sample()
    sleep(0.35)
    ended, idle_after = cpu_sample()
    elapsed = ended - started
    if elapsed <= 0:
        return None
    busy = 100 * (1 - (idle_after - idle_before) / elapsed)
    return round(min(100, max(0, busy)), 1)


def memory_usage():
    values = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        label, _, value = line.partition(":")
        if label in ("MemTotal", "MemAvailable"):
            values[label] = int(value.split()[0]) * 1024
    return {
        "used_bytes": values["MemTotal"] - values["MemAvailable"],
        "total_bytes": values["MemTotal"],
    }


def storage_usage():
    root = Path("/")
    drives = [("Root disk", root)]
    if MODEL_CACHE.exists() and MODEL_CACHE.stat().st_dev != root.stat().st_dev:
        drives.append(("Model cache", MODEL_CACHE))
    values = []
    for label, path in drives:
        stat = os.statvfs(path)
        values.append(
            {
                "label": label,
                "available_bytes": stat.f_bavail * stat.f_frsize,
                "used_bytes": (stat.f_blocks - stat.f_bfree) * stat.f_frsize,
                "total_bytes": stat.f_blocks * stat.f_frsize,
            }
        )
    return values


def gpu_usage():
    fields = "index,name,utilization.gpu,memory.used,memory.total,temperature.gpu"
    try:
        result = subprocess.run(
            ["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
            capture_output=True,
            check=True,
            text=True,
            timeout=8,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    devices = []
    for index, name, utilization, used, total, temperature in csv.reader(
        result.stdout.splitlines(), skipinitialspace=True
    ):
        if not index.isdecimal():
            continue
        memory = None
        if used.isdecimal() and total.isdecimal() and 0 < int(total) and int(used) <= int(total):
            memory = {"used_bytes": int(used) * 1024**2, "total_bytes": int(total) * 1024**2}
        devices.append(
            {
                "index": int(index),
                "name": name.strip(),
                "memory": memory,
                "utilization_percent": int(utilization) if utilization.isdecimal() else None,
                "temperature_c": int(temperature) if temperature.isdecimal() else None,
            }
        )
    return devices


def report(config_path):
    config = json.loads(config_path.read_text())
    metrics = {
        "cpu_percent": cpu_usage(),
        "memory": memory_usage(),
        "storage": storage_usage(),
        "gpus": gpu_usage(),
    }
    send(
        config["origin"],
        f"/v1/nodes/{config['node_id']}/metrics",
        config["node_key"],
        metrics,
        "PUT",
    )


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("report").add_argument("--config", type=Path, default=CONFIG)
    subcommands.add_parser("install")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("Run node setup as the organizer using sudo.")
    if args.command == "install":
        install()
    else:
        report(args.config)


if __name__ == "__main__":
    main()
