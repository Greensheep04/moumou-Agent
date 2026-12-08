from __future__ import annotations

import os
import tempfile
from pathlib import Path

from moumou.config import (
    LLM_PROFILES,
    _dotenv_items,
    normalize_reasoning_effort,
)
from moumou.tools.search import WebSearchTool

WEB_DEFAULT_PROFILE = "deepseek"

KEY_NAMES = {key for profile in LLM_PROFILES.values() for key in profile.api_key_env} | {
    WebSearchTool.key_env,
    "TAVILY_API_KEY",  # Redact and strip credentials inherited from older installations.
}

MANAGEABLE_SECRET_KEYS: tuple[str, ...] = (
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY_OFFICIAL",
    "MOUMOU_DEEPSEEK_API_KEY",
    WebSearchTool.key_env,
)

MANAGEABLE_PUBLIC_KEYS: set[str] = {"MOUMOU_LLM_PROFILE"} | {
    f"MOUMOU_{name.upper()}_{setting}"
    for name in LLM_PROFILES
    for setting in ("BASE_URL", "MODEL", "REASONING_EFFORT")
}


def runtime_config(env_file: Path) -> dict[str, str]:
    """Read effective credential values, giving non-empty entries in ``env_file`` priority."""
    file_values = dict(_dotenv_items(env_file, names=KEY_NAMES))
    return {name: file_values.get(name) or os.environ.get(name, "") for name in KEY_NAMES}


def read_env_file(env_file: Path) -> dict[str, str]:
    """Read key-value pairs stored directly inside ``env_file``."""
    return dict(_dotenv_items(env_file))


def mask_secret(value: str) -> str:
    """Return a non-reversible masked preview of a secret for UI display."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) > 8:
        prefix = "sk-" if cleaned.startswith("sk-") else cleaned[:2]
        return f"{prefix}••••{cleaned[-4:]}"
    if len(cleaned) >= 5:
        return f"••••{cleaned[-2:]}"
    return "••••"


def _format_env_value(value: str) -> str:
    if any(ch in value for ch in (" ", "\t", "#", '"', "'")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def write_env_updates(env_file: Path, updates: dict[str, str | None]) -> None:
    """Atomically update/delete allowed keys in ``env_file`` with 0600 permissions."""
    allowed = set(MANAGEABLE_SECRET_KEYS) | MANAGEABLE_PUBLIC_KEYS
    normalized: dict[str, str | None] = {}
    for key, raw_val in updates.items():
        if key not in allowed:
            raise ValueError(f"不支持修改配置项：{key}")
        if raw_val is None:
            normalized[key] = None
        else:
            if any(bad in raw_val for bad in ("\r", "\n", "\0")):
                raise ValueError("配置值不能包含换行或控制字符。")
            cleaned = raw_val.strip()
            normalized[key] = cleaned if cleaned else None

    target = env_file.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = (
        target.read_text(encoding="utf-8").splitlines()
        if target.is_file()
        else []
    )

    remaining = dict(normalized)
    out_lines: list[str] = []
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out_lines.append(raw_line.rstrip("\r\n"))
            continue
        k, _, _ = stripped.partition("=")
        key_name = k.strip()
        if key_name in remaining:
            new_val = remaining.pop(key_name)
            if new_val is not None:
                out_lines.append(f"{key_name}={_format_env_value(new_val)}")
        else:
            out_lines.append(raw_line.rstrip("\r\n"))

    for key_name, new_val in remaining.items():
        if new_val is not None:
            out_lines.append(f"{key_name}={_format_env_value(new_val)}")

    content = "\n".join(out_lines) + ("\n" if out_lines else "")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def resolve_effective_public_settings(env_file: Path) -> dict:
    """Resolve current non-secret configuration and masked key status (never returns plaintext keys)."""
    file_vals = read_env_file(env_file)

    raw_profile = (
        file_vals.get("MOUMOU_LLM_PROFILE")
        or os.environ.get("MOUMOU_LLM_PROFILE")
        or WEB_DEFAULT_PROFILE
    ).strip()
    active_profile = raw_profile if raw_profile in LLM_PROFILES else WEB_DEFAULT_PROFILE

    def _pick(name_list: tuple[str, ...]) -> tuple[str, str, str]:
        for name in name_list:
            v = file_vals.get(name, "")
            if v:
                return v, name, "env_file"
        for name in name_list:
            v = os.environ.get(name, "")
            if v:
                return v, name, "environment"
        return "", name_list[0], "none"

    ordered_names = list(dict.fromkeys(("deepseek", "hkgai", *LLM_PROFILES)))
    profiles: dict[str, dict] = {}
    for pname in ordered_names:
        spec = LLM_PROFILES[pname]
        upper = pname.upper()
        base_url = (
            file_vals.get(f"MOUMOU_{upper}_BASE_URL")
            or (file_vals.get("DEEPSEEK_BASE_URL") if pname == "hkgai" else "")
            or os.environ.get(f"MOUMOU_{upper}_BASE_URL")
            or (os.environ.get("DEEPSEEK_BASE_URL") if pname == "hkgai" else "")
            or spec.base_url
        )
        model = (
            file_vals.get(f"MOUMOU_{upper}_MODEL")
            or (file_vals.get("DEEPSEEK_MODEL") if pname == "hkgai" else "")
            or os.environ.get(f"MOUMOU_{upper}_MODEL")
            or (os.environ.get("DEEPSEEK_MODEL") if pname == "hkgai" else "")
            or spec.model
        )
        effort_raw = (
            file_vals.get(f"MOUMOU_{upper}_REASONING_EFFORT")
            or os.environ.get(f"MOUMOU_{upper}_REASONING_EFFORT")
            or ""
        )
        try:
            effort = (
                normalize_reasoning_effort(effort_raw)
                if effort_raw
                else spec.reasoning_effort
            )
        except ValueError:
            effort = spec.reasoning_effort

        raw_key, active_key_env, key_source = _pick(spec.api_key_env)
        profiles[pname] = {
            "name": pname,
            "label": spec.label,
            "base_url": base_url,
            "default_base_url": spec.base_url,
            "model": model,
            "default_model": spec.model,
            "reasoning_effort": effort or "auto",
            "default_reasoning_effort": spec.reasoning_effort or "auto",
            "key_env": active_key_env,
            "primary_key_env": spec.api_key_env[0],
            "configured": bool(raw_key),
            "masked_key": mask_secret(raw_key),
            "source": key_source,
            "in_env_file": any(bool(file_vals.get(k)) for k in spec.api_key_env),
            "in_environment": any(bool(os.environ.get(k)) for k in spec.api_key_env),
        }

    search_env = WebSearchTool.key_env
    search_raw, _, search_source = _pick((search_env,))
    active = profiles[active_profile]
    return {
        "ready": bool(active["configured"]),
        "missing_required": [] if active["configured"] else [active["primary_key_env"]],
        "profile": active_profile,
        "profiles": profiles,
        "search": {
            "key_env": search_env,
            "configured": bool(search_raw),
            "masked_key": mask_secret(search_raw),
            "source": search_source,
            "in_env_file": bool(file_vals.get(search_env)),
            "in_environment": bool(os.environ.get(search_env)),
        },
        "env_file_name": env_file.name,
    }
