import os
from pathlib import Path

from moumou.config import LLM_PROFILES, _dotenv_items

KEY_NAMES = {key for profile in LLM_PROFILES.values() for key in profile.api_key_env} | {
    "TAVILY_API_KEY", "SERPAPI_API_KEY",
}


def runtime_config(env_file: Path) -> dict[str, str]:
    names = KEY_NAMES | {"MOUMOU_SEARCH_PROVIDER"}
    file_values = dict(_dotenv_items(env_file, names=names))
    return {name: os.environ.get(name, file_values.get(name, "")) for name in names}
