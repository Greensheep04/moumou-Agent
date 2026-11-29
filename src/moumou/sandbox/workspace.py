import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from moumou.sandbox.local import LocalJail
from moumou.sandbox.process import SANDBOX_EXEC, run_command

_INSTALL = re.compile(
    r"\b(?:pip(?:\d+(?:\.\d+)?)?|pipx|brew|apt(?:-get)?|cargo|go)\s+install\b"
    r"|\bpython(?:\d+(?:\.\d+)?)?\s+-m\s+(?:pip\s+install|ensurepip)\b"
    r"|\buv\s+(?:pip\s+install|add|sync)\b"
    r"|\b(?:conda|mamba|poetry|npm|pnpm|yarn|bun)\s+(?:install|add|ci)\b"
    r"|\bnpx\b"
)
_QUOTED = re.compile(r"""(['"])(?:\\.|(?!\1).)*\1""")
_ENV_KEYS = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SYSTEMROOT"}
TOOL_TEMP_DIR = ".tool-tmp"


def requests_package_install(text: str) -> bool:
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        unquoted = _QUOTED.sub(" ", line)
        if _INSTALL.search(unquoted):
            return True
    return False


@functools.lru_cache(maxsize=1)
def runtime_environment_summary() -> str:
    """One-line factual summary of package installation capability in this interpreter."""
    has_pip = importlib.util.find_spec("pip") is not None
    preinstalled = [pkg for pkg in ("pytest", "httpx", "pydantic", "yaml")
                    if importlib.util.find_spec(pkg) is not None]
    pkgs = ", ".join(preinstalled) if preinstalled else "standard library only"
    if has_pip:
        return f"Python packages available: {pkgs} (pip is installed)."
    return (
        f"Package installer (pip) is NOT available in this environment; preinstalled: {pkgs}. "
        "Write runtime code using the Python standard library instead of installing third-party packages."
    )


def workspace_sandbox_available() -> bool:
    if sys.platform != "darwin" or not Path(SANDBOX_EXEC).is_file():
        return False
    try:
        result = subprocess.run(
            [SANDBOX_EXEC, "-p", "(version 1) (allow default)", "/usr/bin/true"],
            check=False, capture_output=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


async def run_workspace_command(
    command, cwd: Path, timeout: float, private_root: Path, *, external_access: bool = False,
):
    jail = LocalJail(cwd)
    private_root = private_root.resolve(strict=True)
    if not jail.root.is_relative_to(private_root):
        raise PermissionError("execution workspace is outside the current run")
    scratch = jail.resolve_artifact(TOOL_TEMP_DIR)
    if scratch != jail.root / TOOL_TEMP_DIR:
        raise PermissionError("execution temporary directory aliases another path")
    scratch.mkdir(exist_ok=True)
    env = {key: value for key, value in os.environ.items() if key in _ENV_KEYS}
    env.update(dict.fromkeys(("TMPDIR", "TMP", "TEMP"), str(scratch)))
    env["PIP_CACHE_DIR"] = str(scratch / "pip-cache")
    env["PYTHONNOUSERSITE"] = "1"
    # Keep pytest anchored inside the sandboxed workspace so it never walks up
    # past private_root to a host pyproject.toml or /dev/null and fails scandir with EPERM.
    has_pytest_cfg = any(
        (jail.root / name).is_file()
        for name in ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
    )
    if has_pytest_cfg:
        env["PYTEST_ADDOPTS"] = "--rootdir=."
    else:
        sandbox_ini = scratch / "pytest.ini"
        if not sandbox_ini.exists():
            sandbox_ini.write_text("[pytest]\n", encoding="utf-8")
        env["PYTEST_ADDOPTS"] = f"-c {TOOL_TEMP_DIR}/pytest.ini --rootdir=."
    base = json.dumps(str(private_root), ensure_ascii=False)
    work = json.dumps(str(jail.root), ensure_ascii=False)
    # Allow stat/lstat/realpath metadata traversal ONLY on the exact ancestor directories
    # between private_root and work so SQLite and cd work without exposing directory listings
    # or any sibling files under private_root.
    ancestors: list[str] = []
    cursor = jail.root.parent
    while cursor.is_relative_to(private_root):
        ancestors.append(json.dumps(str(cursor), ensure_ascii=False))
        if cursor == private_root:
            break
        cursor = cursor.parent
    rules = [
        "(version 1)",
        "(allow default)",
        f"(deny file-read* (subpath {base}))",
        *(f"(allow file-read-metadata (literal {item}))" for item in ancestors),
        f"(allow file-read* (subpath {work}))",
        r'(deny file-read-data (regex #"/\.env($|\.)"))',
        "(deny file-write*)",
        f'(allow file-write* (subpath {work}) (literal "/dev/null"))',
        f"(deny file-write-unlink (literal {work}))",
        r'(deny file-write* (regex #"/\.(git|evaluation)(/|$)"))',
        "(deny file-link)",
        "(deny appleevent-send)",
        "(deny signal)",
        "(allow signal (target same-sandbox))",
    ]
    if not external_access:
        rules.extend((
            "(deny network*)",
            '(allow network-bind (local ip "localhost:*"))',
            '(allow network-inbound (local ip "localhost:*"))',
            '(allow network-outbound (remote ip "localhost:*"))',
        ))
    return await run_command(command, jail.root, timeout, env,
                             sandbox_profile="\n".join(rules))
