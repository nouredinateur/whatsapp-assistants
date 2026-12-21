import json
from types import SimpleNamespace

from app import ex1, nlu


class FakeModels:
    def __init__(self, text):
        self.text, self.calls = text, []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text=self.text)


def fake_client(monkeypatch, text):
    models = FakeModels(text)
    monkeypatch.setattr(nlu.genai, "Client", lambda **kw: SimpleNamespace(models=models))
    return models


def test_parse_sends_context_and_reads_json(monkeypatch):
    models = fake_client(monkeypatch, json.dumps(
        {"action": "quote", "items": [{"ref": "HYD", "quantity": 5, "unit": "piece"}], "quote_number": None,
         "reply": None}))
    intent = nlu.parse("cinq plaques hydrofuges grand format", ex1.catalogue(), "devis 1 : ...",
                       [("client", "7 m² STD")])
    assert intent == nlu.Intent("quote", [{"ref": "HYD", "quantity": 5, "unit": "piece"}])
    call = models.calls[0]
    assert "Devis en cours : devis 1" in call["contents"] and "client: 7 m² STD" in call["contents"]
    assert call["config"].response_json_schema["properties"]["items"]["items"]["properties"]["ref"]["enum"] \
        == ["HYD", "MINI", "STD"]
    assert "MINI : Plaque hydrofuge compacte, 1.50 m²" in call["config"].system_instruction


def test_blocked_answer_becomes_other(monkeypatch):
    fake_client(monkeypatch, None)
    assert nlu.parse("...", ex1.catalogue(), None, []) == nlu.Intent("other")
