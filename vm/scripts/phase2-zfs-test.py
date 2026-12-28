#!/usr/bin/env python3
"""Phase 2 real OpenZFS + MRPackage integration test.

RUNS ONLY INSIDE A DISPOSABLE FREEBSD VM AS ROOT.
Creates a dedicated FILE-BACKED vdev pool named `mrtestpool` and uses dataset
`mrtestpool/moonrise`. Never touches the system root pool `zroot` and never destroys
any pre-existing pool. Standard library only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import stat
import subprocess
import sys
import time
import zipfile

POOL = "mrtestpool"
DATASET = "mrtestpool/moonrise"
OUTSIDE_DS = "mrtestpool/outside"
VSDEV_PATH = Path("/var/tmp/mrtestpool.vdev")
WORK = Path("/root/phase2-work")
RESULTS = Path("/root/phase2-results")
PROJECT = Path("/root/moonrise")
REGISTRY = WORK / "mfs-registry.json"

TRANSCRIPT_LINES: list[str] = []
ENTRIES: list[dict] = []


def log_line(s: str) -> None:
    TRANSCRIPT_LINES.append(s)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "phase2-transcript.log").write_text("\n".join(TRANSCRIPT_LINES) + "\n", encoding="utf-8")


def run(args: list[str], env_extra: dict | None = None, timeout: int = 600, label: str = "") -> dict:
    env = dict(os.environ)
    env["MFS_DATASET"] = DATASET
    env["MFS_REGISTRY"] = str(REGISTRY)
    if env_extra:
        env.update(env_extra)
    shown = shlex.join(args)
    log_line(f"\n$ {shown}" + (f"  # {label}" if label else ""))
    t0 = time.monotonic()
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env, cwd=str(WORK))
        rc, out, err = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        rc = -9
        out = (e.stdout or "") if isinstance(e.stdout, str) else ""
        err = f"TIMEOUT after {timeout}s: {e}"
    dt = round(time.monotonic() - t0, 3)
    log_line(f"[rc={rc}, duration={dt}s]")
    if out:
        log_line("--- stdout ---\n" + out.rstrip("\n"))
    if err:
        log_line("--- stderr ---\n" + err.rstrip("\n"))
    entry = {"cmd": args, "label": label, "rc": rc, "duration_s": dt, "stdout": out, "stderr": err}
    ENTRIES.append(entry)
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "commands.json").write_text(json.dumps(ENTRIES, indent=2, ensure_ascii=False), encoding="utf-8")
    return entry


def parse_json_out(entry: dict) -> dict:
    txt = entry["stdout"].strip()
    if not txt:
        raise ValueError(f"No stdout JSON from {entry['cmd']}: rc={entry['rc']} stderr={entry['stderr']}")
    return json.loads(txt)


def zfs_snap_names(dataset_prefix: str) -> set[str]:
    e = run(["zfs", "list", "-H", "-t", "snapshot", "-o", "name", "-r", dataset_prefix], label=f"List ZFS snapshots under {dataset_prefix}")
    return {line.strip() for line in e["stdout"].splitlines() if line.strip()}


def zpool_free_alloc() -> dict:
    e = run(["zpool", "list", "-H", "-p", "-o", "size,alloc,free", POOL], label="Exact pool size/alloc/free in bytes")
    size, alloc, free = [int(x) for x in e["stdout"].strip().split("\t")[:3]]
    return {"size_bytes": size, "alloc_bytes": alloc, "free_bytes": free}


def write_rand_file(path: Path, mib: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        for _ in range(mib):
            f.write(os.urandom(1024 * 1024))
    os.sync()


def main() -> int:
    # Hard safety boundaries.
    if platform.system() != "FreeBSD":
        print("Refusing: phase2-zfs-test.py must run inside a FreeBSD VM.", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("Refusing: must run as root inside the disposable FreeBSD VM.", file=sys.stderr)
        return 3
    if POOL == "zroot" or DATASET.startswith("zroot"):
        raise RuntimeError("Hardcoded pool invariant violated.")

    for d in (WORK, RESULTS):
        d.mkdir(parents=True, exist_ok=True)

    # Never touch a pre-existing pool of that name.
    pre = subprocess.run(["zpool", "list", "-H", POOL], capture_output=True, text=True)
    if pre.returncode == 0:
        print("Refusing: pool mrtestpool already exists; refusing to destroy or reuse it.", file=sys.stderr)
        return 5

    py_bin = shutil.which("python3") or "/usr/local/bin/python3"
    bin_dir = WORK / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "mfs").write_text(
        f"#!/bin/sh\nexport PYTHONPATH={PROJECT / 'native'}\nexport MFS_DATASET={DATASET}\nexport MFS_REGISTRY={REGISTRY}\nexec {py_bin} -m moonrise_core.cli \"$@\"\n",
        encoding="utf-8",
    )
    (bin_dir / "mrpkg").write_text(
        f"#!/bin/sh\nexport PYTHONPATH={PROJECT / 'native'}\nexec {py_bin} -c 'import sys; from moonrise_core.cli import mrpkg_main; sys.exit(mrpkg_main())' \"$@\"\n",
        encoding="utf-8",
    )
    os.chmod(bin_dir / "mfs", 0o755)
    os.chmod(bin_dir / "mrpkg", 0o755)
    path_env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}

    checks: dict[str, bool] = {}
    summary: dict = {"started_unix": int(time.time()), "checks": checks}

    try:
        log_line("=== ENVIRONMENT AND POOL SETUP ===")
        run(["uname", "-a"])
        run(["freebsd-version"])
        run(["uname", "-m"])
        run(["zfs", "version"], label="OpenZFS version in guest")
        run([py_bin, "--version"])
        run(["pkg", "config", "abi"], label="pkg ABI string on FreeBSD 15.2")
        run(["zpool", "list"], label="Pools before creating test pool (must contain zroot, not test pool)")
        run(["zfs", "list"], label="ZFS datasets before test setup")
        # Verify /Applications absence on stock system for later sandbox escape check.
        apps_root_before = Path("/Applications").exists()
        summary["root_applications_existed_before"] = apps_root_before

        log_line("\n--- Creating sparse file-backed vdev (1 GiB) and mrtestpool ---")
        with VSDEV_PATH.open("wb") as f:
            f.truncate(1 * 1024**3)
        run(["ls", "-lh", str(VSDEV_PATH)])
        e = run(["zpool", "create", "-O", "mountpoint=/var/tmp/mrtestpool", POOL, str(VSDEV_PATH)], timeout=180)
        if e["rc"] != 0:
            raise RuntimeError(f"zpool create failed: {e['stderr']}")
        run(["zfs", "create", DATASET])
        run(["zfs", "create", OUTSIDE_DS])
        run(["zpool", "list"])
        run(["zpool", "list", "-H", "-p", "-o", "name,size,alloc,free"])
        run(["zfs", "list", "-o", "name,mountpoint,used,avail"])
        run(["zfs", "get", "mountpoint", POOL, DATASET, OUTSIDE_DS])

        mount_ds = run(["zfs", "get", "-H", "-o", "value", "mountpoint", DATASET])["stdout"].strip()
        mount_out = run(["zfs", "get", "-H", "-o", "value", "mountpoint", OUTSIDE_DS])["stdout"].strip()
        ds_dir = Path(mount_ds)
        out_dir = Path(mount_out)
        (out_dir / "keep.txt").write_text("outside dataset must never be touched\n", encoding="utf-8")
        run(["zfs", "snapshot", f"{OUTSIDE_DS}@keep-me"], label="Create external snapshot outside MFS dataset")

        log_line("\n=== ITEM 1: create-snapshot produces real ZFS snapshots ===")
        write_rand_file(ds_dir / "pinned_data.bin", 32)
        e = run(["mfs", "--json", "create-snapshot", "Pinned Update Recovery", "--kind", "update", "--pinned"], env_extra=path_env)
        pinned = parse_json_out(e)
        pinned_z = pinned["zfs_name"]
        summary["pinned"] = pinned

        # Create snapshots that MUST SURVIVE (F1, A1) BEFORE writing doomed files,
        # so their snapshots never reference the blocks exclusive to D1 and D2.
        write_rand_file(ds_dir / "future_pending.bin", 24)
        e = run(["mfs", "--json", "create-snapshot", "Future Pending Keep", "--kind", "futurep", "--cleanup-after", "1800"], env_extra=path_env)
        f1 = parse_json_out(e)

        write_rand_file(ds_dir / "active_keep.bin", 24)
        e = run(["mfs", "--json", "create-snapshot", "Active Daily Keep", "--kind", "activekeep"], env_extra=path_env)
        a1 = parse_json_out(e)

        # D1: write unique 64 MiB, snapshot, then remove from live FS immediately -> blocks exclusive to D1.
        write_rand_file(ds_dir / "doomed1.bin", 64)
        e = run(["mfs", "--json", "create-snapshot", "Due Pending One", "--kind", "dueone", "--cleanup-after", "3600"], env_extra=path_env)
        d1 = parse_json_out(e)
        (ds_dir / "doomed1.bin").unlink()
        os.sync()

        # D2: write unique 64 MiB, snapshot, then remove from live FS immediately -> blocks exclusive to D2.
        write_rand_file(ds_dir / "doomed2.bin", 64)
        e = run(["mfs", "--json", "create-snapshot", "Due Pending Two", "--kind", "duetwo", "--cleanup-after", "0"], env_extra=path_env)
        d2 = parse_json_out(e)
        (ds_dir / "doomed2.bin").unlink()
        os.sync()
        time.sleep(1)
        run(["zfs", "list", "-o", "name,used,avail,refer"])
        znames_item1 = zfs_snap_names(DATASET)
        expected_created = {pinned_z, d1["zfs_name"], d2["zfs_name"], f1["zfs_name"], a1["zfs_name"]}
        checks["1_create_snapshot_visible_in_zfs"] = expected_created.issubset(znames_item1)
        log_line(f"CHECK 1 expected subset present: {checks['1_create_snapshot_visible_in_zfs']}")

        log_line("\n=== ITEM 2: schedule-cleanup Pending state and Pinned rejection ===")
        before_sched = run(["mfs", "--json", "snapshot-info", d1["zfs_name"]], env_extra=path_env)
        d1_before = parse_json_out(before_sched)
        e_sc = run(["mfs", "--json", "schedule-cleanup", d1["zfs_name"], "--after", "0"], env_extra=path_env)
        d1_after = parse_json_out(e_sc)
        checks["2a_schedule_cleanup_sets_pending_after_0"] = (
            e_sc["rc"] == 0
            and d1_after["status"] == "Pending Cleanup"
            and d1_after["cleanup_at"] <= int(time.time()) + 2
        )

        e_pinned = run(["mfs", "schedule-cleanup", pinned_z, "--after", "0"], env_extra=path_env, label="Pinned schedule MUST fail")
        pinned_after = parse_json_out(run(["mfs", "--json", "snapshot-info", pinned_z], env_extra=path_env))
        e_outside = run(["mfs", "schedule-cleanup", f"{OUTSIDE_DS}@keep-me", "--after", "0"], env_extra=path_env, label="Outside dataset schedule MUST fail")
        checks["2b_pinned_schedule_rejected"] = e_pinned["rc"] != 0 and pinned_after["status"] == "Pinned"
        checks["2c_outside_dataset_schedule_rejected"] = e_outside["rc"] != 0 and f"{OUTSIDE_DS}@keep-me" in zfs_snap_names(OUTSIDE_DS)
        summary["pinned_schedule_error_stderr"] = e_pinned["stderr"].strip()

        log_line("\n=== ITEM 3: compact --pending-only defaults to preview only ===")
        # Ensure an additional non-due Pending does not obscure dry-run vs apply checks.
        snaps_before_preview = zfs_snap_names(DATASET)
        e_prev = run(["mfs", "--json", "compact", "--pending-only"], env_extra=path_env, label="Preview compact (no --apply)")
        snaps_after_preview = zfs_snap_names(DATASET)
        prev_json = parse_json_out(e_prev) if e_prev["rc"] == 0 else {}
        checks["3a_preview_does_not_delete_snapshots"] = snaps_before_preview == snaps_after_preview and prev_json.get("applied") is False
        e_nop = run(["mfs", "--json", "compact"], env_extra=path_env, label="compact without --pending-only MUST fail")
        checks["3b_compact_without_pending_only_rejected"] = e_nop["rc"] != 0
        summary["preview_result"] = prev_json

        # Save pre-apply status and exact pool counters.
        status_before_apply = parse_json_out(run(["mfs", "--json", "status"], env_extra=path_env, label="mfs status before apply"))
        pool_before_apply = zpool_free_alloc()
        run(["zfs", "list", "-o", "name,used,refer,avail", "-r", POOL], label="zfs list before apply")

        log_line("\n=== ITEM 4 & 5: compact --pending-only --apply deletes only due Pending ===")
        e_apply = run(["mfs", "--json", "compact", "--pending-only", "--apply"], env_extra=path_env, label="Apply compact pending-only")
        apply_json = parse_json_out(e_apply)
        snaps_after_apply = zfs_snap_names(DATASET)
        all_pool_snaps = zfs_snap_names(POOL)
        # OpenZFS async_destroy frees blocks asynchronously; poll pool counters and `freeing` up to 45s.
        pool_after_apply = pool_before_apply
        for poll_i in range(23):
            os.sync()
            time.sleep(2)
            pool_after_apply = zpool_free_alloc()
            freeing_e = run(["zpool", "get", "-H", "-o", "value", "freeing", POOL], label="Check OpenZFS async free queue bytes")
            freeing_val = freeing_e["stdout"].strip() if freeing_e["rc"] == 0 else "0"
            if pool_after_apply["free_bytes"] > pool_before_apply["free_bytes"] and freeing_val in ("0", "-"):
                break
        status_after_apply = parse_json_out(run(["mfs", "--json", "status"], env_extra=path_env, label="mfs status after apply"))
        run(["zfs", "list", "-o", "name,used,refer,avail", "-r", POOL], label="zfs list after apply")
        run(["zpool", "list", "-H", "-p", "-o", "name,size,alloc,free"], label="Pool exact counters after apply")

        deleted_in_zfs = pinned_z in snaps_after_apply and d1["zfs_name"] in snaps_after_apply and d2["zfs_name"] in snaps_after_apply
        only_due_pending_deleted = (
            e_apply["rc"] == 0
            and d1["zfs_name"] not in snaps_after_apply
            and d2["zfs_name"] not in snaps_after_apply
            and pinned_z in snaps_after_apply
            and a1["zfs_name"] in snaps_after_apply
            and f1["zfs_name"] in snaps_after_apply
            and f"{OUTSIDE_DS}@keep-me" in all_pool_snaps
        )
        checks["4_apply_deletes_only_due_pending_and_keeps_pinned_active_future"] = only_due_pending_deleted
        free_delta = pool_after_apply["free_bytes"] - pool_before_apply["free_bytes"]
        alloc_delta = pool_before_apply["alloc_bytes"] - pool_after_apply["alloc_bytes"]
        summary["space_measurement"] = {
            "pool_before_apply": pool_before_apply,
            "pool_after_apply": pool_after_apply,
            "free_bytes_increased": free_delta,
            "alloc_bytes_decreased": alloc_delta,
            "free_decimal_gb_increased": round(free_delta / 1_000_000_000, 4),
            "mfs_available_gb_before": status_before_apply["available_gb"],
            "mfs_available_gb_after": status_after_apply["available_gb"],
            "cli_reclaimed_gb_estimate": apply_json.get("reclaimed_gb"),
            "note": "CLI unique_gb/reclaimed_gb is a model estimate from snapshot used_bytes at creation; pool free_bytes_increased above is the actual measured OpenZFS reclaim.",
        }
        checks["5_real_pool_free_space_increased"] = free_delta > 0
        summary["status_before_apply"] = status_before_apply
        summary["status_after_apply"] = status_after_apply
        summary["apply_result"] = apply_json
        run(["mfs", "history"], env_extra=path_env, label="mfs history events")
        run(["mfs", "verify"], env_extra=path_env)

        # Display real ZFS list + mfs status on the VM console for a framebuffer screenshot.
        run(["/bin/sh", "-c", f"clear > /dev/console; echo '=== Moonrise Phase 2 real OpenZFS proof ===' > /dev/console; zfs list -t snapshot -r {POOL} > /dev/console; mfs status > /dev/console"], env_extra=path_env)

        log_line("\n=== ITEM 6: MRPackage sandbox prefix tests ===")
        mr_dir = WORK / "mrpkg"
        mr_dir.mkdir(exist_ok=True)
        dev_key = mr_dir / "dev.key"
        wrong_key = mr_dir / "wrong.key"
        run(["mrpkg", "generate-key", str(dev_key)], env_extra=path_env)
        run(["mrpkg", "generate-key", str(wrong_key)], env_extra=path_env)
        mode_dev = stat.S_IMODE(dev_key.stat().st_mode)
        mode_wrong = stat.S_IMODE(wrong_key.stat().st_mode)
        checks["6a_key_generation_mode_0600"] = mode_dev == 0o600 and mode_wrong == 0o600
        run(["ls", "-l", str(dev_key), str(wrong_key)])

        def make_pkg(pid: str, name: str, deps: dict | None = None) -> Path:
            manifest = mr_dir / f"{pid}-manifest.json"
            manifest.write_text(json.dumps({
                "id": pid, "name": name, "version": "1.2.0", "publisher": "Moonrise QA",
                "architecture": "arm64", "dependencies": deps or {},
            }), encoding="utf-8")
            payload = mr_dir / f"{pid}-payload"
            (payload / "Contents").mkdir(parents=True, exist_ok=True)
            (payload / "Contents" / "Info.txt").write_text(f"{name} sandbox payload\n", encoding="utf-8")
            (payload / "Contents" / "run.sh").write_text(f"#!/bin/sh\necho {name} ok\n", encoding="utf-8")
            out = mr_dir / f"{pid}.mrpkg"
            e = run(["mrpkg", "build", "--manifest", str(manifest), "--payload", str(payload), "--output", str(out), "--key", str(dev_key)], env_extra=path_env)
            if e["rc"] != 0:
                raise RuntimeError(f"mrpkg build failed for {pid}: {e['stderr']}")
            return out

        pkg_dep = make_pkg("engine", "Engine")
        pkg_app = make_pkg("editor", "Editor", {"engine": ">=1.0.0"})
        prefix = WORK / "sandbox-prefix"

        e_missing_dep = run(["mrpkg", "install", str(pkg_app), "--prefix", str(prefix), "--key", str(dev_key)], env_extra=path_env, label="Install app before dependency MUST fail")
        checks["6b_missing_dependency_rejected_no_partial_install"] = e_missing_dep["rc"] != 0 and not (prefix / "Applications" / "Editor.app").exists()

        e_wrong_verify = run(["mrpkg", "verify", str(pkg_app), "--key", str(wrong_key)], env_extra=path_env, label="Wrong key verify MUST fail")
        e_wrong_install = run(["mrpkg", "install", str(pkg_app), "--prefix", str(prefix), "--key", str(wrong_key)], env_extra=path_env, label="Wrong key install MUST fail")
        checks["6c_wrong_key_rejected"] = e_wrong_verify["rc"] != 0 and e_wrong_install["rc"] != 0 and not (prefix / "Applications" / "Editor.app").exists()

        tampered = mr_dir / "tampered.mrpkg"
        with zipfile.ZipFile(pkg_app, "r") as zin, zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                body = zin.read(info.filename)
                if info.filename.startswith("payload/"):
                    body = b"TAMPERED PAYLOAD BYTES"
                zout.writestr(info, body)
        e_tamper_verify = run(["mrpkg", "verify", str(tampered), "--key", str(dev_key)], env_extra=path_env, label="Tampered verify MUST fail")
        e_tamper_install = run(["mrpkg", "install", str(tampered), "--prefix", str(prefix), "--key", str(dev_key)], env_extra=path_env, label="Tampered install MUST fail")
        checks["6d_tampering_rejected_before_writes"] = e_tamper_verify["rc"] != 0 and e_tamper_install["rc"] != 0 and not (prefix / "Applications").exists()

        e_in_dep = run(["mrpkg", "install", str(pkg_dep), "--prefix", str(prefix), "--key", str(dev_key)], env_extra=path_env)
        e_in_app = run(["mrpkg", "install", str(pkg_app), "--prefix", str(prefix), "--key", str(dev_key)], env_extra=path_env)
        installed_ok = (
            e_in_dep["rc"] == 0 and e_in_app["rc"] == 0
            and (prefix / "Applications" / "Engine.app" / "Contents" / "Info.txt").is_file()
            and (prefix / "Applications" / "Editor.app" / "Contents" / "Info.txt").is_file()
        )
        e_rm_blocked = run(["mrpkg", "remove", "engine", "--prefix", str(prefix)], env_extra=path_env, label="Removing depended-on package MUST fail")
        checks["6e_install_and_dependency_removal_protection"] = (
            installed_ok and e_rm_blocked["rc"] != 0 and (prefix / "Applications" / "Engine.app").exists()
        )
        e_rm_app = run(["mrpkg", "remove", "editor", "--prefix", str(prefix)], env_extra=path_env)
        e_rm_dep = run(["mrpkg", "remove", "engine", "--prefix", str(prefix)], env_extra=path_env)
        checks["6f_clean_removal_order_and_isolation"] = (
            e_rm_app["rc"] == 0 and e_rm_dep["rc"] == 0
            and not (prefix / "Applications" / "Editor.app").exists()
            and not (prefix / "Applications" / "Engine.app").exists()
            and Path("/Applications").exists() == apps_root_before
        )
        summary["mrpkg_wrong_key_stderr"] = e_wrong_install["stderr"].strip()
        summary["mrpkg_tamper_stderr"] = e_tamper_install["stderr"].strip()
        summary["mrpkg_dep_remove_stderr"] = e_rm_blocked["stderr"].strip()

    finally:
        log_line("\n=== TEST POOL CLEANUP (only mrtestpool) ===")
        run(["zpool", "list"], label="Pools before destroying test pool")
        run(["zpool", "destroy", POOL], label="Destroy ONLY test pool mrtestpool")
        run(["zpool", "list"], label="Pools after test pool cleanup (zroot must remain)")
        if VSDEV_PATH.exists():
            VSDEV_PATH.unlink()
        summary["zroot_still_present"] = subprocess.run(["zpool", "list", "-H", "zroot"], capture_output=True).returncode == 0
        checks["root_pool_zroot_untouched_present"] = summary["zroot_still_present"]
        summary["all_passed"] = all(checks.values())
        summary["finished_unix"] = int(time.time())
        (RESULTS / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        log_line("\n=== SUMMARY JSON ===\n" + json.dumps(summary, indent=2, ensure_ascii=False))
        (RESULTS / "ALL_PASSED.txt").write_text("PASS\n" if summary["all_passed"] else "FAIL\n", encoding="utf-8")
        print("Phase 2 overall result:", "ALL PASSED" if summary["all_passed"] else "FAILED", json.dumps(checks, indent=2))

    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
