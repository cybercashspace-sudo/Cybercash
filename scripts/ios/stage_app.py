"""Create a minimal, secret-free source tree for the Kivy iOS toolchain."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
EXPECTED_API_URL = "https://www.cybercash.space"
FILES = (
    "main.py",
    "kivy_app.py",
    "widgets.py",
    "storage.py",
    "sitecustomize.py",
    "app_config.json",
)
DIRECTORIES = (
    "animations",
    "api",
    "assets",
    "core",
    "features",
    "screens",
    "services",
    "theme",
    "utils",
)
EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".git", ".venv", "venv", "tests", "test"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".db", ".sqlite", ".sqlite3", ".log"}
RUNTIME_SUFFIXES = {".py", ".kv", ".json", ".png", ".jpg", ".jpeg", ".atlas", ".ttf", ".otf", ".mp4", ".wav"}


def _copy_runtime_tree(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name.startswith(".env") or item.name in EXCLUDED_DIRS:
            continue
        if item.is_dir():
            _copy_runtime_tree(item, target / item.name)
        elif (
            item.is_file()
            and item.suffix.lower() in RUNTIME_SUFFIXES
            and item.suffix.lower() not in EXCLUDED_SUFFIXES
        ):
            shutil.copy2(item, target / item.name)


def stage(destination: Path) -> None:
    icon_path = ROOT / "assets" / "cybercash_icon.png"
    if not icon_path.is_file():
        raise SystemExit("iOS build stopped: assets/cybercash_icon.png is required for app branding.")

    config_path = ROOT / "app_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    api_url = str(config.get("api_url", "")).strip().rstrip("/")
    if api_url != EXPECTED_API_URL:
        raise SystemExit(
            "iOS build stopped: app_config.json must use the single production API "
            f"endpoint {EXPECTED_API_URL!r}."
        )

    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)

    for name in FILES:
        source = ROOT / name
        if source.is_file():
            shutil.copy2(source, destination / name)
    for name in DIRECTORIES:
        source = ROOT / name
        if source.is_dir():
            _copy_runtime_tree(source, destination / name)

    required = ("main.py", "kivy_app.py", "app_config.json")
    missing = [name for name in required if not (destination / name).is_file()]
    if missing:
        raise SystemExit(f"iOS staging is incomplete; missing: {', '.join(missing)}")

    staged_config = json.loads((destination / "app_config.json").read_text(encoding="utf-8"))
    if staged_config.get("api_url", "").rstrip("/") != EXPECTED_API_URL:
        raise SystemExit("Staged app does not point to the canonical Cyber Cash API.")
    if not (destination / "assets" / "cybercash_icon.png").is_file():
        raise SystemExit("The branded Cyber Cash icon was not staged.")
    if any(destination.rglob(".env*")):
        raise SystemExit("Refusing to package an environment file in the iOS app.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/ios/stage_app.py <destination>")
    stage(Path(sys.argv[1]).expanduser().resolve())
