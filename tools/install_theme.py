#!/usr/bin/env python3
"""Install or verify the single Verdant Mint Typora theme."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[1]
THEME_FILES = (
    Path("verdant-mint.css"),
    Path("verdant") / "base.css",
)


ARTIFACT_TITLES = {
    "previews/markdown-overview.png": "三种版面并排对比",
    "previews/markdown/company.png": "公司版面预览",
    "previews/markdown/original.png": "原版版面预览",
    "previews/markdown/personal.png": "个人版面预览",
    "previews/software-overview.png": "编辑器主题概念图",
    "previews/software/verdant-mint.png": "薄荷编辑器主题",
    "previews/typora-code-block-fixed.png": "代码块修好后的样子",
    "previews/typora-live-mint.png": "Typora 里的实际效果",
}


def default_theme_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA is unavailable; pass --theme-dir explicitly")
    return Path(appdata) / "Typora" / "themes"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_text = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    os.close(file_descriptor)
    temporary = Path(temporary_text)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def backup_existing(target: Path, theme_dir: Path, timestamp: str) -> Path:
    relative = target.relative_to(theme_dir)
    directory = theme_dir / "old-themes" / relative.parent
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(
        dir=directory, prefix=f"{relative.name}.{timestamp}.", suffix=".bak"
    )
    os.close(fd)
    backup = Path(name)
    try:
        shutil.copy2(target, backup)
    except OSError:
        backup.unlink(missing_ok=True)
        raise
    return backup


def restore_replaced(
    target: Path, backup: Path | None, previous_hash: str | None, item: dict[str, object]
) -> None:
    if not target.is_file() or sha256_file(target) != item["source_sha256"]:
        return
    if backup is None:
        target.unlink()
    else:
        atomic_copy(backup, target)
    item.update(changed=False, installed_sha256=previous_hash)


def install_files(theme_dir: Path, rollback: ExitStack) -> list[dict[str, object]]:
    files: list[dict[str, object]] = []
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for relative in THEME_FILES:
        source = ROOT / "themes" / relative
        target = theme_dir / relative
        source_hash = sha256_file(source)
        existing_hash = sha256_file(target) if target.is_file() else None
        item: dict[str, object] = {
            "relative_path": relative.as_posix(),
            "changed": existing_hash != source_hash,
            "source_sha256": source_hash,
            "backup": None,
        }
        if item["changed"]:
            backup = backup_existing(target, theme_dir, timestamp) if existing_hash else None
            item["backup"] = str(backup) if backup else None
            atomic_copy(source, target)
            rollback.callback(restore_replaced, target, backup, existing_hash, item)
        item["installed_sha256"] = sha256_file(target)
        files.append(item)
    return files


def install(theme_dir: Path) -> dict[str, object]:
    theme_dir = theme_dir.expanduser().resolve()
    theme_dir.mkdir(parents=True, exist_ok=True)
    with ExitStack() as rollback:
        files = install_files(theme_dir, rollback)
        verified = all(item["source_sha256"] == item["installed_sha256"] for item in files)
        if verified:
            rollback.pop_all()
    return {
        "schema": "typora-theme-pack.install.v1",
        "action": "install",
        "theme_dir": str(theme_dir),
        "license_state_touched": False,
        "files": files,
        "verified": verified,
    }


def verify(theme_dir: Path) -> dict[str, object]:
    theme_dir = theme_dir.expanduser().resolve()
    files: list[dict[str, object]] = []
    for relative in THEME_FILES:
        source = ROOT / "themes" / relative
        target = theme_dir / relative
        source_hash = sha256_file(source)
        installed_hash = sha256_file(target) if target.is_file() else None
        files.append(
            {
                "relative_path": relative.as_posix(),
                "exists": target.is_file(),
                "source_sha256": source_hash,
                "installed_sha256": installed_hash,
                "matches": installed_hash == source_hash,
            }
        )
    return {
        "schema": "typora-theme-pack.install.v1",
        "action": "verify",
        "theme_dir": str(theme_dir),
        "license_state_touched": False,
        "files": files,
        "verified": all(item["matches"] for item in files),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Install or verify the Verdant Mint Typora theme without touching licensing."
    )
    parser.add_argument("action", choices=("install", "verify"))
    parser.add_argument("--theme-dir", type=Path)
    parser.add_argument("--live-output", type=Path, help="Write a small read-only installation snapshot with verify")
    parser.add_argument("--profile-data", type=Path)
    parser.add_argument("--host-python-registry", type=Path)
    parser.add_argument("--installation-root", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.live_output and (args.action != "verify" or not args.profile_data or not args.host_python_registry):
        parser.error("--live-output requires verify, --profile-data and --host-python-registry")

    theme_dir = args.theme_dir or default_theme_dir()
    report = install(theme_dir) if args.action == "install" else verify(theme_dir)
    if args.live_output:
        target = args.live_output
        target.parent.mkdir(parents=True, exist_ok=True)
        snapshot = live_snapshot(report, args)
        stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                             prefix=f".{target.name}.", suffix=".tmp", delete=False)
        try:
            with stream:
                json.dump(snapshot, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            os.replace(stream.name, target)
        finally:
            Path(stream.name).unlink(missing_ok=True)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["verified"] else 1


def git(*arguments):
    return subprocess.check_output(["git", "-C", str(ROOT), *arguments], encoding="utf-8", creationflags=0x08000000 if os.name == "nt" else 0)


def tracked_files():
    return [Path(p) for p in git("ls-files", "-z").split("\0") if p and (ROOT / p).is_file()]


def source_size(tracked=None):
    tracked = tracked_files() if tracked is None else tracked
    return dict(docs_chars=sum(len("".join((ROOT/p).read_text("utf-8-sig").split())) for p in tracked if p.suffix == ".md"),
        code_lines=sum(len((ROOT/p).read_text("utf-8-sig").splitlines()) for p in tracked if p.suffix in {".py", ".ps1", ".css", ".js", ".gs"}))


def live_snapshot(report, args):
    """Existing verifier's on-demand result; never exports settings or private documents."""
    from configure_typora_menu import ENTRIES
    from export_pdf import ConverterConfigurationError, read_local_converter
    root = args.installation_root.resolve()
    config_path = root / ".typora-theme-pack.local.json"
    config_invalid = False
    converter: Path | None = None
    try:
        raw_converter = read_local_converter(config_path)
    except ConverterConfigurationError:
        config_invalid = True
        raw_converter = None
    if raw_converter:
        candidate = Path(raw_converter).expanduser()
        if not candidate.is_absolute():
            candidate = config_path.parent / candidate
        converter = candidate.resolve()

    profile: dict | None = None
    profile_invalid = False
    try:
        loaded_profile = json.loads(bytes.fromhex(args.profile_data.read_text("ascii")).decode("utf-8"))
        if isinstance(loaded_profile, dict):
            profile = loaded_profile
        else:
            profile_invalid = True
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        profile_invalid = True

    python_path: Path | None = None
    try:
        loaded_py = json.loads(args.host_python_registry.read_text("utf-8-sig"))
        if isinstance(loaded_py, dict) and isinstance(loaded_py.get("executable"), str) and loaded_py["executable"].strip():
            python_path = Path(loaded_py["executable"].strip())
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        python_path = None

    launcher = root / "tools/typora_export_launcher.ps1"
    ready = (
        not config_invalid
        and python_path is not None
        and converter is not None
        and all(p.is_file() for p in (python_path, converter, launcher, root / "tools/export_pdf.py"))
    )

    connected: list[str] = []
    menus_invalid = config_invalid or profile_invalid
    if not menus_invalid and profile is not None:
        raw_custom = profile.get("customExport")
        if raw_custom is None:
            raw_custom = []
        if not isinstance(raw_custom, list) or any(not isinstance(row, dict) or not isinstance(row.get("key"), str) for row in raw_custom):
            menus_invalid = True
        else:
            menus = {row["key"]: row for row in raw_custom}
            connected = [label for key, (label, mode) in ENTRIES.items() if ready and menus.get(key, {}).get("name") == label
                and isinstance(profile.get(f"export.{key}"), dict)
                and profile.get(f"export.{key}", {}).get("command") == f'pwsh -NoProfile -ExecutionPolicy Bypass -File "{launcher}" -InputPath "${{currentPath}}" -Mode {mode}']
    tracked = tracked_files()
    products = [p for p in tracked if p.parts[0] in {"exports", "previews"} and p.suffix in {".pdf", ".png"}]
    at = datetime.now(timezone.utc).isoformat()
    files = report["files"]
    theme_raw = profile.get("theme") if isinstance(profile, dict) else None
    theme_name = "未取得" if profile_invalid else ("Verdant Mint" if theme_raw == "verdant-mint.css" else theme_raw)
    return dict(v=1, at=at, scope="Current installed theme and configured menus; export was not run",
        metrics=dict(theme=theme_name,
            theme_files=f'{sum(p["matches"] for p in files)}/2（缺 {sum(not p["exists"] for p in files)}、被改 {sum(p["exists"] and not p["matches"] for p in files)}）',
            menus="未取得" if menus_invalid else f"{len(connected)}/3",
            menu_list=[] if menus_invalid else [dict(label=label, text=label, state_text="已接好") for label in connected],
            pdfs=sum(p.suffix == ".pdf" for p in products), previews=sum(p.suffix == ".png" for p in products),
            samples_changed=git("log", "-1", "--format=%cI", "--", "exports/*.pdf").strip()),
        size=dict(at=at, **source_size(tracked)),
        artifacts=[dict(at=git("log", "-1", "--format=%cI", "--", p.as_posix()).strip(), kind="pdf" if p.suffix == ".pdf" else "image",
            title=ARTIFACT_TITLES.get(p.as_posix(), p.stem), status="completed", public="same", open=dict(source="typora.artifact."+hashlib.sha256(p.as_posix().encode()).hexdigest()[:12],
                href="https://raw.githubusercontent.com/wlyaaaaa/typora-theme-pack/main/"+quote(p.as_posix()))) for p in products])


if __name__ == "__main__":
    raise SystemExit(main())
