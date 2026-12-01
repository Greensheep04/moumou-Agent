import json
import os
import subprocess
import sys

from moumou.contracts import ToolContext
from moumou.eval.search_budget import SearchBudgetTool
from moumou.tools.search import WebSearchTool


async def test_missing_provider_key_releases_search_allowance(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    tool = SearchBudgetTool(tmp_path / "search", delegate=WebSearchTool())
    context = ToolContext(agent_id="reporter", task_id="news", workspace=tmp_path)

    result = await tool.run({"query": "HKUST", "max_results": 1}, context)

    assert not result.ok and "SERPAPI_API_KEY" in result.error
    assert json.loads(result.stderr.split("search_budget=", 1)[1])["status"] == "no_request"
    assert tool.stats()["used"] == 0


def test_formal_entry_plans_serpapi_even_with_a_legacy_provider_setting(tmp_path):
    tasks = os.path.abspath("eval/tasks")
    output = tmp_path / "evaluation"
    result = subprocess.run(
        [sys.executable, "-m", "moumou", "--tasks", tasks, "--out", str(output), "--plan"],
        cwd=tmp_path, env={**os.environ, "MOUMOU_SEARCH_PROVIDER": "tavily"},
        capture_output=True, text=True, encoding="utf-8", timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["search_provider"] == "serpapi"
    assert not output.exists()
