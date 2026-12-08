"""Two model endpoints, one switch.

The course gateway and the official platform are not interchangeable: the
gateway enforces a ~240 s proxy limit and serves a course-specific model id,
while the official endpoint is the reference used to tell "the architecture is
weak" from "this endpoint is slow". A run must record which one it used, and the
debug profile must never silently reuse the gateway's key.
"""

from __future__ import annotations

import pytest

from moumou.config import (
    DEFAULT_PROFILE,
    LLM_PROFILES,
    LLMSettings,
    resolve_profile,
)

OFFICIAL = ("DEEPSEEK_API_KEY_OFFICIAL", "MOUMOU_DEEPSEEK_API_KEY")
GATEWAY = "DEEPSEEK_API_KEY"
ALL = (*OFFICIAL, GATEWAY, "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL", "MOUMOU_LLM_PROFILE")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ALL:
        monkeypatch.delenv(name, raising=False)


def test_default_profile_is_the_hkgai_course_gateway():
    s = LLMSettings.from_env(dotenv=".env.does-not-exist")
    assert s.profile == DEFAULT_PROFILE == "hkgai"
    assert (s.base_url, s.model) == ("https://api1.hkgai.net/v1", "t2_hkgai-v3_fp8_1m_e7")
    assert (LLMSettings().base_url, LLMSettings().model) == (s.base_url, s.model)


def test_debug_profile_uses_the_official_endpoint_and_its_own_key(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY_OFFICIAL", "sk-official")
    s = LLMSettings.from_env(dotenv=".env.does-not-exist", profile="deepseek")

    assert s.profile == "deepseek"
    assert s.base_url.startswith("https://api.deepseek.com")
    assert s.model == "deepseek-flash"
    assert s.api_key == "sk-official"
    assert s.api_key_env == "DEEPSEEK_API_KEY_OFFICIAL"


def test_debug_profile_never_borrows_the_gateway_key(monkeypatch):
    """Sending the gateway key to the official API would look like an auth bug."""
    monkeypatch.setenv(GATEWAY, "sk-gateway")
    s = LLMSettings.from_env(dotenv=".env.does-not-exist", profile="deepseek")

    assert s.api_key == ""
    with pytest.raises(RuntimeError) as excinfo:
        s.require_key()
    message = str(excinfo.value)
    assert "DEEPSEEK_API_KEY_OFFICIAL" in message
    assert "api.deepseek.com" in message


def test_gateway_profile_still_honours_the_legacy_variables(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("DEEPSEEK_MODEL", "custom-model")
    monkeypatch.setenv(GATEWAY, "sk-gateway")
    s = LLMSettings.from_env(dotenv=".env.does-not-exist", profile="hkgai")

    assert (s.base_url, s.model, s.api_key) == (
        "https://gateway.example/v1", "custom-model", "sk-gateway")


def test_profile_can_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("MOUMOU_LLM_PROFILE", "deepseek")
    assert resolve_profile().name == "deepseek"
    assert resolve_profile("hkgai").name == "hkgai"      # explicit still wins


def test_unknown_profile_is_rejected_with_the_valid_choices():
    with pytest.raises(ValueError) as excinfo:
        resolve_profile("openai")
    assert "deepseek" in str(excinfo.value) and "hkgai" in str(excinfo.value)


def test_each_profile_declares_where_its_key_lives():
    for name, profile in LLM_PROFILES.items():
        assert profile.api_key_env, f"{name} must name its key variable"
        assert profile.base_url.startswith("https://")
    assert GATEWAY not in LLM_PROFILES["deepseek"].api_key_env
