import json
import os
import subprocess
import sys

import pytest

from moumou.contracts import ToolContext
from moumou.eval.search_budget import SearchBudgetTool
from moumou.tools.search import WebSearchTool


@pytest.mark.parametrize("provider,key_name", [("tavily", "TAVILY_API_KEY"),
                                               ("serpapi", "SERPAPI_API_KEY")])
async def test_missing_provider_key_releases_search_allowance(
    tmp_path, monkeypatch, provider, key_name,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(key_name, raising=False)
    tool = SearchBudgetTool(tmp_path / "search", delegate=WebSearchTool(provider=provider))
    context = ToolContext(agent_id="reporter", task_id="news", workspace=tmp_path)

    result = await tool.run({"query": "HKUST", "max_results": 1}, context)

    assert not result.ok and key_name in result.error
    assert json.loads(result.stderr.split("search_budget=", 1)[1])["status"] == "no_request"
    assert tool.stats()["used"] == 0


def test_formal_entry_rejects_unknown_search_provider_before_starting(tmp_path):
    tasks = os.path.abspath("eval/tasks")
    output = tmp_path / "evaluation"
    (tmp_path / ".env").write_text("MOUMOU_SEARCH_PROVIDER=unknown\n", encoding="utf-8")
    environment = os.environ.copy()
    environment.pop("MOUMOU_SEARCH_PROVIDER", None)

    result = subprocess.run(
        [sys.executable, "-m", "moumou", "--tasks", tasks, "--out", str(output)],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=10,
    )

    assert result.returncode == 2
    assert "MOUMOU_SEARCH_PROVIDER" in result.stderr
    assert not output.exists()
