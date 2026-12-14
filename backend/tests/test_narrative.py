from types import SimpleNamespace

import pytest

from app.services import narrative
from tests.conftest import O


class FakeClient:
    def __init__(self, reply=None, stop="end_turn", exc=None):
        self.reply, self.stop, self.exc, self.calls = reply, stop, exc, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def with_options(self, **kw):
        return self

    def _create(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return SimpleNamespace(stop_reason=self.stop, model=kw["model"],
                               content=[SimpleNamespace(type="text", text=self.reply)])


@pytest.fixture
def ai_org(sales_dataset, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "anthropic_api_key", "test-key")
    api = sales_dataset
    assert api.patch(O(api), json={"settings": {"ai_narrative": True}}).status_code == 200
    return api


def _ask(api):
    r = api.post(f"{O(api)}/datasets/{api.ds_id}/insights", json={"narrative": True})
    assert r.status_code == 200, r.text
    return r.json()


def test_disabled_by_default_uses_statistical_summary(sales_dataset):
    out = _ask(sales_dataset)
    assert out["narrative"]["method"] == "statistical" and out["narrative"]["ai_available"] is False
    assert out["narrative"]["summary"] == narrative.deterministic_summary(out["insights"])


def test_grounded_answer_is_used(ai_org, monkeypatch):
    base = ai_org.post(f"{O(ai_org)}/datasets/{ai_org.ds_id}/insights", json={}).json()["insights"]
    top = next(i for i in base if i["kind"] == "top_performer")
    fake = FakeClient(reply=f"{top['title']}. {top['text']}")
    monkeypatch.setattr(narrative, "_client", lambda: fake)
    out = _ask(ai_org)["narrative"]
    assert out["method"] == "ai" and out["model"] == "claude-opus-5-5"
    call = fake.calls[0]
    assert call["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in call["betas"]
    assert "Order ID" not in call["messages"][0]["content"]  # aggregates only, no raw rows
    _ask(ai_org)
    assert len(fake.calls) == 1  # cached


@pytest.mark.parametrize("fake,reason", [
    (FakeClient(reply="Revenue grew 937.4% thanks to the new CEO."), "ungrounded"),
    (FakeClient(reply="", stop="refusal"), "refused"),
])
def test_unsafe_answers_fall_back(ai_org, monkeypatch, fake, reason):
    monkeypatch.setattr(narrative, "_client", lambda: fake)
    out = _ask(ai_org)["narrative"]
    assert out["method"] == "statistical" and out["ai_error"] == reason and out["summary"]


def test_api_failure_falls_back(ai_org, monkeypatch):
    import anthropic
    import httpx2

    exc = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    monkeypatch.setattr(narrative, "_client", lambda: FakeClient(exc=exc))
    out = _ask(ai_org)["narrative"]
    assert out["method"] == "statistical" and out["ai_error"] == "connection"


@pytest.mark.nodb
def test_grounding_check():
    src = '{"text": "West leads with $1.2M (25.6% of total) in Nov 2024; 1,234 orders"}'
    assert narrative.grounded("West leads with $1.2M, 25.6% of the total, across 1234 orders in Nov 2024.", src)
    assert not narrative.grounded("West leads with $1.3M.", src)
