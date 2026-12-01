"""Where files are read from and saved to. Folder locations come from the settings file (``.env``), not from code."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

FOLDER_NAME = "anonymized files"
ENV_FILE_VAR = "PII_ANONYMIZER_ENV"  # point at a different settings file (tests use this to switch it off)

_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def project_root() -> Path | None:
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").exists() else None


def env_file_path() -> Path | None:
    """The settings file: ``$PII_ANONYMIZER_ENV``, else ``<project>/.env``, else ``./.env``."""
    explicit = os.environ.get(ENV_FILE_VAR)
    if explicit:
        return Path(explicit).expanduser()
    for base in (project_root(), Path.cwd()):
        if base and (base / ".env").is_file():
            return base / ".env"
    return None


def parse_env_file(path: Path) -> dict[str, str]:
    """Read ``KEY=value`` lines (``#`` comments, optional quotes and ``export``). ``${OTHER}`` is replaced by another
    setting, so one base folder can be written once."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    values: dict[str, str] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.removeprefix("export ").partition("=")
        key, val = key.strip(), val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        values[key] = _VAR_RE.sub(lambda m: os.environ.get(m.group(1)) or values.get(m.group(1), ""), val)
    return values


def setting(name: str) -> str | None:
    """A setting from the real environment, else from the settings file. Blank means not set."""
    value = os.environ.get(name)
    if value is None:
        file = env_file_path()
        value = parse_env_file(file).get(name) if file else None
    return value.strip() or None if value else None


def path_setting(name: str) -> Path | None:
    value = setting(name)
    return Path(value).expanduser() if value else None


def default_input_dir() -> Path | None:
    """``PII_ANONYMIZER_INPUT``: the folder the originals are pulled from when no files are given."""
    return path_setting("PII_ANONYMIZER_INPUT")


def default_output_dir() -> Path:
    """``PII_ANONYMIZER_OUT``, else ``<project>/anonymized files`` (``./anonymized files`` if not run from a checkout)."""
    configured = path_setting("PII_ANONYMIZER_OUT")
    if configured:
        return configured
    root = project_root()
    return (root or Path.cwd()) / FOLDER_NAME


def is_inside(path: Path, folder: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
        return True
    except ValueError:
        return False


def open_in_file_manager(folder: Path, reveal: Path | None = None) -> None:
    """Open ``folder`` in Finder / Explorer / the default file manager; with ``reveal`` highlight that file.

    Arguments are passed as a list (never through a shell) and the paths come from the app, not from the browser.
    """
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        cmd = ["open", "-R", str(reveal)] if reveal and reveal.exists() else ["open", str(folder)]
    elif sys.platform.startswith("win"):
        cmd = ["explorer", f"/select,{reveal}"] if reveal and reveal.exists() else ["explorer", str(folder)]
    else:
        cmd = ["xdg-open", str(folder)]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603 - fixed argv, no shell
