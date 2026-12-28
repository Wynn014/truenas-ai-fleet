"""Read-only homelab status helper for the Discord AI Fleet.

Provides both structured data (for rich Discord embeds in /homelab and /brief)
and plain-text status (for !homelab / CLI), with a 30-second in-memory TTL cache
so repeated checks are instant.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

NAS = os.environ.get("HOMELAB_NAS_IP", "YOUR_TRUENAS_IP")
ARCH_LAN = os.environ.get("HOMELAB_ARCH_LAN_IP", "YOUR_LAPTOP_LAN_IP")
ARCH_TS = os.environ.get("HOMELAB_ARCH_TAILSCALE_IP", "YOUR_LAPTOP_TAILSCALE_IP")
POOL_MOUNT = os.environ.get("HOMELAB_POOL_MOUNT", "/mnt/YOUR_POOL")
PROMETHEUS = f"http://{NAS}:9090"
TIMEOUT = 2.5
CACHE_TTL = 30.0
TZ = ZoneInfo("Asia/Manila")

HEALTH_LOG_CANDIDATES = [
    Path(os.environ.get("HOMELAB_HEALTH_LOG", "")) if os.environ.get("HOMELAB_HEALTH_LOG") else None,
    Path.home() / ".local/state/homelab-ops/truenas-health.log",
    Path("/app/data/homelab-ops/truenas-health.log"),
]

# (label, port, url, optional Host header)
SERVICES: list[tuple[str, int, str, str | None]] = [
    ("Grafana", 3030, f"http://{NAS}:3030/", None),
    ("Prometheus", 9090, f"http://{NAS}:9090/-/healthy", None),
    ("Blackbox", 9115, f"http://{NAS}:9115/metrics", None),
    ("Forgejo", 3020, f"http://{NAS}:3020/", None),
    ("Syncthing", 8384, f"http://{NAS}:8384/", None),
    ("AdGuard Home", 8083, f"http://{NAS}:8083/", None),
    ("HOMELAB NOC", 3010, f"http://{NAS}:3010/", None),
    ("n8n", 5678, f"http://{NAS}:5678/", None),
    ("Caddy Proxy", 8080, f"http://{NAS}:8080/", "noc.home"),
    ("Homepage", 3000, f"http://{NAS}:3000/", None),
    ("Uptime Kuma", 3001, f"http://{NAS}:3001/", None),
    ("Immich", 2283, f"http://{NAS}:2283/", None),
    ("Jellyfin", 8096, f"http://{NAS}:8096/", None),
    ("FileBrowser", 8085, f"http://{NAS}:8085/", None),
    ("ntfy", 8088, f"http://{NAS}:8088/", None),
]

_cache_ts: float = 0.0
_cache_data: dict[str, Any] | None = None


def _latest_health_line() -> str | None:
    for path in HEALTH_LOG_CANDIDATES:
        if path is None:
            continue
        try:
            lines = [ln.strip() for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
        except OSError:
            continue
        if lines:
            return lines[-1]
    return None


def _prom_query(expr: str) -> list[dict[str, Any]]:
    url = f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
        data = json.load(resp)
    if data.get("status") != "success":
        return []
    return data.get("data", {}).get("result", [])


def _prometheus_metrics() -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "pool_free_gib": None,
        "ram_avail_mib": None,
        "blackbox": {},
        "targets_up": 0,
        "targets_total": 0,
        "error": None,
    }
    try:
        avail = _prom_query(f'node_filesystem_avail_bytes{{job="truenas-node",mountpoint="{POOL_MOUNT}"}}')
        if avail:
            out["pool_free_gib"] = round(float(avail[0]["value"][1]) / 1024**3, 1)
        mem = _prom_query('node_memory_MemAvailable_bytes{job="truenas-node"}')
        if mem:
            out["ram_avail_mib"] = round(float(mem[0]["value"][1]) / 1024**2)
        up = _prom_query("up")
        if up:
            out["targets_total"] = len(up)
            out["targets_up"] = sum(1 for x in up if x.get("value", [0, "0"])[1] == "1")
        bb = _prom_query("probe_success")
        bb_counts: dict[str, list[int]] = {}
        for item in bb:
            job = item.get("metric", {}).get("job", "blackbox")
            short = job.replace("blackbox-", "").upper()
            pair = bb_counts.setdefault(short, [0, 0])
            pair[1] += 1
            if item.get("value", [0, "0"])[1] == "1":
                pair[0] += 1
        out["blackbox"] = {k: f"{v[0]}/{v[1]}" for k, v in sorted(bb_counts.items())}
        out["ok"] = True
    except Exception as exc:  # noqa: BLE001
        out["error"] = type(exc).__name__
    return out


def _probe_service(label: str, port: int, url: str, host: str | None) -> dict[str, Any]:
    req = urllib.request.Request(url, method="GET")
    if host:
        req.add_header("Host", host)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except Exception as exc:  # noqa: BLE001
        return {"name": label, "port": port, "up": False, "code": 0, "ms": 0, "err": type(exc).__name__}
    ms = int((time.monotonic() - t0) * 1000)
    return {"name": label, "port": port, "up": code < 500, "code": code, "ms": ms, "err": None}


def _check_tcp(host: str, port: int, timeout: float = 1.2) -> tuple[bool, int]:
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, int((time.monotonic() - t0) * 1000)
    except OSError:
        return False, 0


def _arch_status() -> dict[str, Any]:
    lan_ok, lan_ms = _check_tcp(ARCH_LAN, 8080)
    if lan_ok:
        return {"online": True, "via": "LAN", "ip": ARCH_LAN, "ms": lan_ms}
    ts_ok, ts_ms = _check_tcp(ARCH_TS, 8080)
    if ts_ok:
        return {"online": True, "via": "Tailscale", "ip": ARCH_TS, "ms": ts_ms}
    return {"online": False, "via": None, "ip": ARCH_LAN, "ms": 0}


async def homelab_status_data(force: bool = False) -> dict[str, Any]:
    """Return structured homelab status with 30s TTL caching."""
    global _cache_ts, _cache_data
    now = time.monotonic()
    if not force and _cache_data is not None and (now - _cache_ts) < CACHE_TTL:
        cached = dict(_cache_data)
        cached["cached"] = True
        return cached

    health_task = asyncio.to_thread(_latest_health_line)
    prom_task = asyncio.to_thread(_prometheus_metrics)
    arch_task = asyncio.to_thread(_arch_status)
    probe_tasks = [asyncio.to_thread(_probe_service, *svc) for svc in SERVICES]

    results = await asyncio.gather(health_task, prom_task, arch_task, *probe_tasks)
    latest_health = results[0]
    prom = results[1]
    arch = results[2]
    services = list(results[3:])

    up_count = sum(1 for s in services if s["up"])
    data = {
        "checked_at": datetime.now(TZ).strftime("%b %d, %I:%M %p PHT"),
        "nas_ip": NAS,
        "up": up_count,
        "total": len(services),
        "latest_health": latest_health,
        "prometheus": prom,
        "arch": arch,
        "services": services,
        "cached": False,
    }
    _cache_ts = now
    _cache_data = data
    return data


async def homelab_status(force: bool = False) -> str:
    """Plain-text homelab status fallback (used by !homelab / CLI)."""
    d = await homelab_status_data(force=force)
    prom = d["prometheus"]
    arch = d["arch"]
    arch_txt = f"ONLINE via {arch['via']} ({arch['ms']}ms)" if arch["online"] else "Asleep / Offline"
    lines = [
        f"Homelab Status ({d['up']}/{d['total']} services UP) · {d['checked_at']}",
        f"TrueNAS: {d['nas_ip']} | Arch Laptop: {arch_txt}",
    ]
    if prom["ok"]:
        parts = []
        if prom["pool_free_gib"] is not None:
            parts.append(f"Storage pool free: {prom['pool_free_gib']:,.1f} GiB")
        if prom["ram_avail_mib"] is not None:
            parts.append(f"Avail RAM: {prom['ram_avail_mib']:,} MiB")
        if prom["blackbox"]:
            bb_str = " · ".join(f"{k} {v}" for k, v in prom["blackbox"].items())
            parts.append(f"Blackbox: {bb_str}")
        if parts:
            lines.append(" | ".join(parts))
    lines.append("Services:")
    for s in d["services"]:
        icon = "UP" if s["up"] else "DOWN"
        detail = f"HTTP {s['code']}, {s['ms']}ms" if s["up"] else (s["err"] or "unreachable")
        lines.append(f"- {s['name']} (:{s['port']}): {icon} ({detail})")
    return "\n".join(lines)


if __name__ == "__main__":
    print(asyncio.run(homelab_status(force=True)))

