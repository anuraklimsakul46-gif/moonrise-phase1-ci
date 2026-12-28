"""MRPackage build, integrity verification and isolated-prefix installation.

Format: a ZIP file named .mrpkg containing manifest.json and payload/*.
Authentication uses HMAC-SHA256 with a developer key (0600 permissions). The verifier
recomputes file hashes, checks paths and dependencies before writing a single file.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any
import zipfile

FORMAT = "MRPackage/1"


def canonical(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_key(path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(32))
    path.chmod(0o600)
    return path


def validate_manifest(m: dict[str, Any]) -> None:
    if not isinstance(m, dict):
        raise ValueError("Manifest must be an object.")
    required = ["id", "name", "version", "publisher", "architecture"]
    for key in required:
        if not isinstance(m.get(key), str) or not m[key].strip():
            raise ValueError(f"Manifest requires non-empty {key}.")
    if not m["id"].replace("-", "").isalnum() or not m["id"].islower():
        raise ValueError("Package id must use lowercase letters, digits and hyphens.")
    parts = m["version"].split("-")[0].split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError("Version must be semantic x.y.z.")
    if m["architecture"] not in ("arm64", "amd64", "universal"):
        raise ValueError("Unsupported architecture.")
    for dep, rule in (m.get("dependencies") or {}).items():
        if not dep or not isinstance(rule, str) or not rule.startswith((">=", "==")):
            raise ValueError(f"Invalid dependency: {dep} {rule}")


def _version_tuple(v: str) -> tuple[int, int, int]:
    return tuple(int(p) for p in v.split("-")[0].split("."))  # type: ignore[return-value]


def version_satisfies(version: str, rule: str) -> bool:
    target = _version_tuple(rule[2:])
    current = _version_tuple(version)
    return current >= target if rule.startswith(">=") else current == target


def build_package(manifest_path: Path, payload_dir: Path, output: Path, key_path: Path) -> Path:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    validate_manifest(manifest)
    payload_dir = Path(payload_dir)
    if not payload_dir.is_dir():
        raise ValueError(f"Payload directory does not exist: {payload_dir}")
    file_hashes: dict[str, str] = {}
    files: list[tuple[Path, str]] = []
    for path in sorted(payload_dir.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Symlinks are not permitted in MRPackage: {path}")
        if path.is_file():
            rel = path.relative_to(payload_dir).as_posix()
            if rel.startswith("..") or rel.startswith("/"):
                raise ValueError(f"Unsafe path: {rel}")
            file_hashes[rel] = sha256_file(path)
            files.append((path, rel))
    body = {**manifest, "format": FORMAT, "files": file_hashes}
    key = Path(key_path).read_bytes()
    signature = hmac.new(key, canonical(body), hashlib.sha256).hexdigest()
    package_doc = {"manifest": body, "signature_algorithm": "HMAC-SHA256", "signature": signature}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", canonical(package_doc).decode("utf-8"))
        for src, rel in files:
            z.write(src, f"payload/{rel}")
    return output


def inspect_package(package_path: Path, key_path: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    try:
        with zipfile.ZipFile(package_path, "r") as z:
            names = z.namelist()
            if "manifest.json" not in names:
                raise ValueError("Package has no manifest.json.")
            doc = json.loads(z.read("manifest.json"))
            body = doc["manifest"]
            validate_manifest(body)
            if body.get("format") != FORMAT:
                raise ValueError("Unsupported MRPackage format.")
            expected_sig = hmac.new(Path(key_path).read_bytes(), canonical(body), hashlib.sha256).hexdigest()
            if doc.get("signature_algorithm") != "HMAC-SHA256" or not hmac.compare_digest(doc.get("signature", ""), expected_sig):
                raise ValueError("Package signature or developer key is invalid.")
            payload = {k[len("payload/"):]: z.read(k) for k in names if k.startswith("payload/") and not k.endswith("/")}
            for key in payload:
                if key.startswith("/") or ".." in Path(key).parts or "\\" in key:
                    raise ValueError(f"Unsafe payload path: {key}")
            declared = set(body.get("files", {}).keys())
            if declared != set(payload.keys()):
                raise ValueError("Payload files do not match manifest file list.")
            for rel, digest in body["files"].items():
                if hashlib.sha256(payload[rel]).hexdigest() != digest:
                    raise ValueError(f"Payload digest mismatch: {rel}")
            return body, payload
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid ZIP-based MRPackage.") from exc


def _registry_path(prefix: Path) -> Path:
    return Path(prefix) / "var" / "db" / "moonrise" / "packages.json"


def _read_registry(prefix: Path) -> dict[str, Any]:
    path = _registry_path(prefix)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"schema": 1, "packages": {}}


def _write_registry(prefix: Path, data: dict[str, Any]) -> None:
    path = _registry_path(prefix)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def install_package(package_path: Path, prefix: Path, key_path: Path) -> dict[str, Any]:
    manifest, payload = inspect_package(package_path, key_path)
    prefix = Path(prefix).resolve()
    registry = _read_registry(prefix)
    for dep, rule in (manifest.get("dependencies") or {}).items():
        dep_entry = registry["packages"].get(dep)
        if not dep_entry:
            raise ValueError(f"Missing dependency: {dep} ({rule})")
        if not version_satisfies(dep_entry["version"], rule):
            raise ValueError(f"Dependency conflict: {dep} requires {rule}, installed {dep_entry['version']}")
    target = (prefix / "Applications" / f"{manifest['name']}.app").resolve()
    if not str(target).startswith(str(prefix) + os.sep):
        raise ValueError("Install destination escaped the target prefix.")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Stage into a sibling temporary directory, then atomically swap into place.
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "package"
        stage.mkdir()
        for rel, content in payload.items():
            dst = (stage / rel).resolve()
            if not str(dst).startswith(str(stage.resolve()) + os.sep):
                raise ValueError(f"Unsafe destination path: {rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)
        backup = None
        if target.exists():
            backup = target.with_name(target.name + ".old")
            if backup.exists():
                shutil.rmtree(backup)
            target.rename(backup)
        stage.rename(target)
        if backup and backup.exists():
            shutil.rmtree(backup)
    registry["packages"][manifest["id"]] = {**manifest, "install_path": str(target), "integrity": "verified-hmac-sha256"}
    _write_registry(prefix, registry)
    return {"installed": manifest["id"], "version": manifest["version"], "path": str(target)}


def uninstall_package(package_id: str, prefix: Path) -> dict[str, str]:
    prefix = Path(prefix).resolve()
    registry = _read_registry(prefix)
    item = registry["packages"].get(package_id)
    if not item:
        raise KeyError(f"Package is not installed: {package_id}")
    dependents = [p["id"] for p in registry["packages"].values() if package_id in (p.get("dependencies") or {}) and p["id"] != package_id]
    if dependents:
        raise PermissionError(f"Package is required by: {', '.join(dependents)}")
    target = Path(item["install_path"]).resolve()
    if not str(target).startswith(str(prefix) + os.sep) or not target.name.endswith(".app"):
        raise ValueError("Refusing to remove an unregistered path.")
    if target.exists():
        shutil.rmtree(target)
    registry["packages"].pop(package_id)
    _write_registry(prefix, registry)
    return {"removed": package_id}
