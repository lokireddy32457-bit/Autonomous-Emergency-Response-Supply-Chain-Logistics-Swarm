import pytest

from agents.coordinator import coordinator


@pytest.mark.asyncio
async def test_coordinator_deterministic_fallback_when_no_api_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    res = await coordinator._summarize_with_llm(
        "dispatch_plan",
        {"camp": "LB Nagar Relief Camp"},
        "Dispatched Charlie-1 to LB Nagar Relief Camp.",
        "low",
    )
    assert res["llm"] == "fallback"
    assert res["risk"] == "low"
    assert "Dispatched Charlie-1" in res["summary"]
