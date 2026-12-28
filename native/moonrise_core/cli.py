"""Command-line entry points: `mfs` and `mrpkg`."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .mfs import DEFAULT_DATASET, MFSManager, SimulatedBackend, ZFSBackend
from .mrpkg import build_package, generate_key, install_package, inspect_package, uninstall_package


def _manager(args: argparse.Namespace) -> MFSManager:
    if getattr(args, "simulate", False):
        state_path = Path(args.sim_state or (Path(os.environ.get("MFS_SIM_DIR", "/tmp")) / "moonrise-sim.json"))
        registry_path = Path(args.registry or (state_path.parent / "mfs-registry.json"))
        if getattr(args, "seed", False):
            manager = MFSManager(SimulatedBackend(state_path), registry_path, args.dataset)
            manager.seed_demo()
            return manager
        return MFSManager(SimulatedBackend(state_path), registry_path, args.dataset)
    registry_path = Path(args.registry or os.environ.get("MFS_REGISTRY", "/var/db/moonrise/mfs-registry.json"))
    return MFSManager(ZFSBackend(args.dataset), registry_path, args.dataset)


def mfs_main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mfs", description="Moonrise MFS Utilities 4.2.1 (OpenZFS backend)")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.add_argument("--dataset", default=os.environ.get("MFS_DATASET", DEFAULT_DATASET))
    p.add_argument("--registry", help="Registry path (defaults to /var/db/moonrise/mfs-registry.json)")
    p.add_argument("--simulate", action="store_true", help="Use isolated simulated storage instead of ZFS")
    p.add_argument("--sim-state", help="Simulation state path")
    p.add_argument("--seed", action="store_true", help="Seed canonical demo state into an empty simulation")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("list-snapshots")
    s = sub.add_parser("snapshot-info"); s.add_argument("id")
    sub.add_parser("verify")
    sub.add_parser("history")
    c = sub.add_parser("compact"); c.add_argument("--pending-only", action="store_true"); c.add_argument("--apply", action="store_true"); c.add_argument("--now", action="store_true")
    c.add_argument("--dry-run", action="store_true", help="Explicitly preview only (default when --apply is absent)")
    s = sub.add_parser("create-snapshot"); s.add_argument("label"); s.add_argument("--kind", default="manual"); s.add_argument("--cleanup-after", type=int); s.add_argument("--pinned", action="store_true", help="Create a Pinned snapshot protected from cleanup scheduling")
    sc = sub.add_parser("schedule-cleanup"); sc.add_argument("id"); sc.add_argument("--after", type=int, default=0)
    mp = sub.add_parser("maintenance"); mp.add_argument("--now", action="store_true"); mp.add_argument("--apply", action="store_true")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    json_anywhere = "--json" in raw_argv
    args = p.parse_args([x for x in raw_argv if x != "--json"])
    if json_anywhere: args.json = True
    manager = _manager(args)
    try:
        if args.cmd == "status": result = manager.status()
        elif args.cmd == "list-snapshots": result = manager.list_snapshots()
        elif args.cmd == "snapshot-info": result = manager.snapshot_info(args.id)
        elif args.cmd == "verify": result = manager.verify()
        elif args.cmd == "history":
            with manager.registry.locked() as reg: result = reg["events"]
        elif args.cmd == "compact":
            result = manager.compact(pending_only=args.pending_only, dry_run=not args.apply or args.dry_run, force_now=args.now)
        elif args.cmd == "create-snapshot": result = manager.create_snapshot(args.label, args.kind, cleanup_after=args.cleanup_after, pinned=args.pinned)
        elif args.cmd == "schedule-cleanup": result = manager.schedule_cleanup(args.id, args.after)
        elif args.cmd == "maintenance": result = manager.run_maintenance(force_now=args.now, apply=args.apply)
        else: raise RuntimeError("Unhandled command")
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif isinstance(result, list):
            for item in result: print(item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))
        elif isinstance(result, dict) and "snapshots" in result and args.cmd == "status":
            print(f"Container: {result['container']} (backend {result['backend']})")
            print(f"Available: {result['available_gb']:.1f} GB · Snapshots: {result['snapshot_count']} · Purgeable unique: {result['purgeable_unique_gb']:.1f} GB")
            for snap in result["snapshots"]:
                print(f"{snap['zfs_name']}  {snap['referenced_gb']:.1f} GB referenced  {snap['status']}")
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except PermissionError as exc:
        print(f"mfs: permission policy rejected operation: {exc}", file=sys.stderr); return 2
    except (KeyError, ValueError, RuntimeError) as exc:
        print(f"mfs: {exc}", file=sys.stderr); return 1


def mrpkg_main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mrpkg", description="MRPackage builder and isolated-prefix installer")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate-key").add_argument("key")
    b = sub.add_parser("build"); b.add_argument("--manifest", required=True); b.add_argument("--payload", required=True); b.add_argument("--output", required=True); b.add_argument("--key", required=True)
    v = sub.add_parser("verify"); v.add_argument("package"); v.add_argument("--key", required=True)
    i = sub.add_parser("install"); i.add_argument("package"); i.add_argument("--prefix", required=True); i.add_argument("--key", required=True)
    r = sub.add_parser("remove"); r.add_argument("id"); r.add_argument("--prefix", required=True)
    args = p.parse_args(argv)
    try:
        if args.cmd == "generate-key": generate_key(Path(args.key)); result = {"key": args.key, "mode": "0600"}
        elif args.cmd == "build": result = {"built": str(build_package(Path(args.manifest), Path(args.payload), Path(args.output), Path(args.key)))}
        elif args.cmd == "verify": result = {"verified": inspect_package(Path(args.package), Path(args.key))[0]["id"]}
        elif args.cmd == "install": result = install_package(Path(args.package), Path(args.prefix), Path(args.key))
        elif args.cmd == "remove": result = uninstall_package(args.id, Path(args.prefix))
        print(json.dumps(result, indent=2)); return 0
    except Exception as exc:
        print(f"mrpkg: {exc}", file=sys.stderr); return 1


if __name__ == "__main__":
    raise SystemExit(mfs_main())
