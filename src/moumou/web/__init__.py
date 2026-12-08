import os
from pathlib import Path

from moumou.config import LLM_PROFILES, _dotenv_items
from moumou.tools.search import WebSearchTool

KEY_NAMES = {key for profile in LLM_PROFILES.values() for key in profile.api_key_env} | {
    WebSearchTool.key_env,
    "TAVILY_API_KEY",  # Redact and strip credentials inherited from older installations.
}


def runtime_config(env_file: Path) -> dict[str, str]:
    file_values = dict(_dotenv_items(env_file, names=KEY_NAMES))
    return {name: os.environ.get(name, file_values.get(name, "")) for name in KEY_NAMES}
