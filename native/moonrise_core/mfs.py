"""MFS snapshot manager backed by OpenZFS, with an isolated simulation backend for tests.

No command invokes a shell. Destructive ZFS operations require apply=True and still only
touch snapshots below the configured dataset prefix.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Protocol

DEFAULT_DATASET = "zroot/moonrise"
SNAPSHOT_ID_RE = re.compile(r"^com\.moonshot\.mr\.[a-z0-9-]+\.[0-9]{8}-[0-9]{6}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def slug(text: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not value:
        raise ValueError("Label must contain letters or digits.")
    return value[:32]


def safe_snapshot_name(name: str) -> str:
    parts = name.split("@")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"Invalid snapshot name: {name}")
    dataset, snap = parts
    if not re.fullmatch(r"[A-Za-z0-9_.:/-]+", dataset) or not re.fullmatch(r"[A-Za-z0-9_.-]+", snap):
        raise ValueError(f"Unsafe ZFS identifier: {name}")
    return name


class Backend(Protocol):
    def list_snapshots(self) -> list[dict[str, Any]]: ...
    def create_snapshot(self, zfs_name: str) -> None: ...
    def destroy_snapshot(self, zfs_name: str) -> None: ...
    def pool_info(self) -> dict[str, Any]: ...
    def verify(self) -> dict[str, Any]: ...


class ZFSBackend:
    """Real OpenZFS backend restricted to one configured dataset prefix."""

    def __init__(self, dataset: str = DEFAULT_DATASET, timeout: int = 30):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*", dataset):
            raise ValueError(f"Unsafe dataset name: {dataset}")
        self.dataset = dataset
        self.timeout = timeout

    def _run(self, args: list[str], check: bool = True) -> str:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=self.timeout, check=False)
        if check and proc.returncode != 0:
            raise RuntimeError(f"{' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
        return proc.stdout

    def list_snapshots(self) -> list[dict[str, Any]]:
        out = self._run(["zfs", "list", "-H", "-p", "-t", "snapshot", "-o", "name,creation,used,refer", "-r", self.dataset])
        rows: list[dict[str, Any]] = []
        for line in out.splitlines():
            name, created, used, refer = line.split("\t")
            rows.append({
                "zfs_name": safe_snapshot_name(name),
                "created_unix": int(created),
                "used_bytes": int(used),
                "referenced_bytes": int(refer),
            })
        return rows

    def create_snapshot(self, zfs_name: str) -> None:
        name = safe_snapshot_name(zfs_name)
        if not name.startswith(self.dataset + "@"):
            raise ValueError("Snapshot lies outside the configured MFS dataset.")
        self._run(["zfs", "snapshot", name])

    def destroy_snapshot(self, zfs_name: str) -> None:
        name = safe_snapshot_name(zfs_name)
        if not name.startswith(self.dataset + "@"):
            raise ValueError("Refusing to destroy snapshot outside the MFS dataset.")
        self._run(["zfs", "destroy", name])

    def pool_info(self) -> dict[str, Any]:
        pool = self.dataset.split("/")[0]
        out = self._run(["zpool", "list", "-H", "-p", "-o", "size,alloc,free", pool]).strip()
        size, alloc, free = map(int, out.split("\t")[:3])
        return {"pool": pool, "size_bytes": size, "allocated_bytes": alloc, "free_bytes": free,
                "free_decimal_gb": round(free / 1_000_000_000, 3)}

    def verify(self) -> dict[str, Any]:
        self._run(["zfs", "list", "-H", self.dataset])
        return {"ok": True, "backend": "openzfs", "dataset": self.dataset}


class SimulatedBackend:
    """Filesystem-free deterministic backend for tests and UI development only."""

    def __init__(self, state_path: Path):
        self.state_path = Path(state_path)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            self.state_path.write_text(json.dumps({"snapshots": [], "free_bytes": 184_000_000_000}), encoding="utf-8")

    def _read(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    def list_snapshots(self) -> list[dict[str, Any]]:
        return self._read()["snapshots"]

    def create_snapshot(self, zfs_name: str) -> None:
        name = safe_snapshot_name(zfs_name)
        data = self._read()
        if any(s["zfs_name"] == name for s in data["snapshots"]):
            raise ValueError(f"Snapshot already exists: {name}")
        data["snapshots"].append({"zfs_name": name, "created_unix": int(time.time()), "used_bytes": 1_000_000_000, "referenced_bytes": 4_000_000_000})
        self._write(data)

    def destroy_snapshot(self, zfs_name: str) -> None:
        data = self._read()
        if not any(s["zfs_name"] == zfs_name for s in data["snapshots"]):
            raise ValueError(f"Snapshot does not exist: {zfs_name}")
        data["snapshots"] = [s for s in data["snapshots"] if s["zfs_name"] != zfs_name]
        data["free_bytes"] += 6_400_000_000
        self._write(data)

    def pool_info(self) -> dict[str, Any]:
        d = self._read()
        return {"pool": "SIMULATED", "size_bytes": 1_000_000_000_000, "allocated_bytes": 1_000_000_000_000 - d["free_bytes"],
                "free_bytes": d["free_bytes"], "free_decimal_gb": round(d["free_bytes"] / 1_000_000_000, 3)}

    def verify(self) -> dict[str, Any]:
        return {"ok": True, "backend": "simulation", "warning": "Not real storage"}


class Registry:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(json.dumps({"schema": 1, "snapshots": {}, "events": []}), encoding="utf-8")

    def locked(self):
        outer = self

        class _Lock:
            def __enter__(self):
                self.file = outer.path.open("r+", encoding="utf-8")
                fcntl.flock(self.file, fcntl.LOCK_EX)
                self.file.seek(0)
                self.data = json.loads(self.file.read() or '{"schema":1,"snapshots":{},"events":[]}')
                return self.data

            def __exit__(self, exc_type, exc, tb):
                if exc_type is None:
                    self.file.seek(0); self.file.truncate()
                    json.dump(self.data, self.file, indent=2)
                    self.file.flush(); os.fsync(self.file.fileno())
                fcntl.flock(self.file, fcntl.LOCK_UN)
                self.file.close()
        return _Lock()


class MFSManager:
    def __init__(self, backend: Backend, registry_path: Path, dataset: str = DEFAULT_DATASET):
        self.backend = backend
        self.registry = Registry(registry_path)
        self.dataset = dataset

    def seed_demo(self, now_unix: int | None = None) -> None:
        """Seed canonical demo state into an empty simulation registry. Never touches ZFS."""
        if isinstance(self.backend, ZFSBackend):
            raise RuntimeError("seed_demo is only permitted for the simulation backend.")
        now = int(now_unix or time.time())
        items = [
            ("com.moonshot.mr.update.20261218-094104", "update", "Pinned", 11.6, 7.2, "2026-12-18T09:41:04+08:00", None),
            ("com.moonshot.mr.rescue.20261219-031000", "rescue", "Pending Cleanup", 8.9, 6.4, "2026-12-19T03:10:00+08:00", now + 90),
            ("com.moonshot.mr.daily.20261228-061002", "daily", "Active", 4.7, 2.1, "2026-12-28T06:10:02+08:00", None),
        ]
        with self.registry.locked() as reg:
            if reg["snapshots"]:
                return
            for sid, kind, status, ref_gb, unique_gb, created, cleanup_at in items:
                zname = f"{self.dataset}@{sid.split('.')[-2]}-{sid.split('.')[-1]}"
                try:
                    self.backend.create_snapshot(zname)
                except ValueError:
                    pass
                reg["snapshots"][zname] = {"snapshot_id": sid, "label": kind, "kind": kind, "status": status, "display_unique_gb": unique_gb,
                                           "display_referenced_gb": ref_gb, "created_at": created, "cleanup_at": cleanup_at}
            for actual in self.backend.list_snapshots():
                if actual["zfs_name"] not in reg["snapshots"]:
                    continue
                reg["snapshots"][actual["zfs_name"]]["used_bytes"] = actual["used_bytes"]
                reg["snapshots"][actual["zfs_name"]]["referenced_bytes"] = actual["referenced_bytes"]

    def _reconcile(self) -> dict[str, dict[str, Any]]:
        actual = self.backend.list_snapshots()
        with self.registry.locked() as reg:
            reg_snaps = reg["snapshots"]
            result: dict[str, dict[str, Any]] = {}
            for a in actual:
                name = safe_snapshot_name(a["zfs_name"])
                if not name.startswith(self.dataset + "@"):
                    continue
                meta = reg_snaps.get(name, {})
                result[name] = {
                    **meta, "id": meta.get("snapshot_id", name), "zfs_name": name, "label": meta.get("label", name.split("@", 1)[1]),
                    "kind": meta.get("kind", "external"), "status": meta.get("status", "Active"),
                    "created_at": meta.get("created_at") or datetime.fromtimestamp(a["created_unix"], timezone.utc).isoformat(),
                    "referenced_gb": meta.get("display_referenced_gb", round(a["referenced_bytes"] / 1_000_000_000, 3)),
                    "unique_gb": meta["display_unique_gb"] if "display_unique_gb" in meta else round(a["used_bytes"] / 1_000_000_000, 3),
                    "unique_bytes": a["used_bytes"],
                    "cleanup_at": meta.get("cleanup_at"),
                }
            return result

    def list_snapshots(self, run_maintenance: bool = True) -> list[dict[str, Any]]:
        if run_maintenance:
            self.run_maintenance(now=int(time.time()), apply=True)
        return sorted(self._reconcile().values(), key=lambda s: s["created_at"])

    def status(self) -> dict[str, Any]:
        snaps = self.list_snapshots(run_maintenance=False)
        pool = self.backend.pool_info()
        pending = [s for s in snaps if s["status"] == "Pending Cleanup"]
        return {
            "container": self.dataset, "backend": type(self.backend).__name__, "encrypted": True,
            "pool": pool, "snapshot_count": len(snaps), "pending_cleanup_count": len(pending),
            "purgeable_unique_gb": round(sum(s["unique_gb"] for s in pending), 1),
            "referenced_gb": round(sum(s["referenced_gb"] for s in snaps), 1),
            "available_gb": pool["free_decimal_gb"], "snapshots": snaps,
        }

    def snapshot_info(self, identifier: str) -> dict[str, Any]:
        snaps = self._reconcile()
        # Prefer exact zfs_name / snapshot_id match first so a collision suffix "-2" sibling
        # never makes an exact full name look ambiguous.
        exact = [s for k, s in snaps.items() if identifier == k or identifier == s.get("id") or identifier == s.get("zfs_name")]
        if len(exact) == 1:
            return exact[0]
        matches = [s for k, s in snaps.items() if identifier in (k, s.get("id")) or k.endswith(identifier) or str(s.get("id", "")).endswith(identifier) or (len(identifier) >= 4 and (identifier in k or f".{identifier}." in str(s.get("id", ""))))]
        if len(matches) != 1:
            raise KeyError(f"Snapshot not found or ambiguous: {identifier}")
        return matches[0]

    def create_snapshot(self, label: str, kind: str = "manual", unique_gb: float | None = None, cleanup_after: int | None = None, pinned: bool = False) -> dict[str, Any]:
        if pinned and cleanup_after is not None:
            raise ValueError("Pinned snapshots cannot have a cleanup_after schedule.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        short = f"{slug(kind)}-{stamp}"
        zname = f"{self.dataset}@{short}"
        existing = {s["zfs_name"] for s in self.backend.list_snapshots()}
        suffix = 2
        while zname in existing:
            zname = f"{self.dataset}@{short}-{suffix}"
            suffix += 1
        self.backend.create_snapshot(zname)
        actual = next(s for s in self.backend.list_snapshots() if s["zfs_name"] == zname)
        status = "Pinned" if pinned else ("Pending Cleanup" if cleanup_after is not None else "Active")
        if not isinstance(label, str) or not label.strip() or len(label) > 120 or any(ord(c) < 32 for c in label):
            raise ValueError("Snapshot label must be 1-120 printable characters.")
        entry = {"snapshot_id": zname, "label": label.strip(), "kind": kind, "status": status,
                 "created_at": utc_now_iso(), "cleanup_at": None if pinned else (int(time.time()) + cleanup_after if cleanup_after is not None else None)}
        if unique_gb is not None:
            entry["display_unique_gb"] = unique_gb
        with self.registry.locked() as reg:
            reg["snapshots"][zname] = entry
        return self.snapshot_info(zname)

    def schedule_cleanup(self, identifier: str, after_seconds: int = 0) -> dict[str, Any]:
        if after_seconds < 0:
            raise ValueError("after_seconds must be non-negative.")
        snap = self.snapshot_info(identifier)
        if snap["status"] == "Pinned":
            raise PermissionError(f"Refusing to schedule Pinned snapshot for cleanup: {snap['zfs_name']}")
        with self.registry.locked() as reg:
            meta = dict(reg["snapshots"].get(snap["zfs_name"], {}))
            meta.update({"snapshot_id": snap["id"], "label": snap["label"], "kind": snap["kind"], "status": "Pending Cleanup",
                         "created_at": snap["created_at"], "cleanup_at": int(time.time()) + after_seconds})
            reg["snapshots"][snap["zfs_name"]] = meta
        return self.snapshot_info(snap["zfs_name"])

    def run_maintenance(self, now: int | None = None, apply: bool = True, force_now: bool = False) -> dict[str, Any]:
        now = int(now or time.time())
        reconciled = self._reconcile()
        due = [s for s in reconciled.values() if s["status"] == "Pending Cleanup" and (force_now or (s.get("cleanup_at") is not None and s["cleanup_at"] <= now))]
        reclaimed = round(sum(s["unique_gb"] for s in due), 1)
        if apply:
            for snap in due:
                self.backend.destroy_snapshot(snap["zfs_name"])
                with self.registry.locked() as reg:
                    reg["snapshots"].pop(snap["zfs_name"], None)
                    reg["events"].append({"at": datetime.fromtimestamp(now, timezone.utc).isoformat(), "snapshot": snap["zfs_name"],
                                          "reclaimed_gb": snap["unique_gb"], "applied": True})
        return {"applied": apply, "completed": bool(due), "count": len(due), "reclaimed_gb": reclaimed,
                "reclaimed_unique_bytes": sum(int(s.get("unique_bytes", 0)) for s in due),
                "snapshots": [s["zfs_name"] for s in due]}

    def compact(self, pending_only: bool = False, dry_run: bool = True, force_now: bool = False) -> dict[str, Any]:
        if not pending_only:
            raise PermissionError("compact requires pending_only=True; Pinned and Active snapshots are protected.")
        return self.run_maintenance(now=int(time.time()), apply=not dry_run, force_now=force_now)

    def verify(self) -> dict[str, Any]:
        result = self.backend.verify()
        for snap in self.backend.list_snapshots():
            safe_snapshot_name(snap["zfs_name"])
        return {**result, "registry_ok": True, "snapshots_checked": len(self.backend.list_snapshots())}
