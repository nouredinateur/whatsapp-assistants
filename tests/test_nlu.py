import json
from types import SimpleNamespace

import httpx
import pytest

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


# ---- fixed phrases never call the model --------------------------------------------------------

def no_model(monkeypatch):
    def boom(**kw):
        raise AssertionError("the model must not be called")
    monkeypatch.setattr(nlu.genai, "Client", boom)




@pytest.mark.parametrize("text, number", [
    ("Je valide le devis 2", 2), ("je valide le devis 12.", 12), ("Valide devis 3", 3),
    ("  Je confirme le devis n° 4 !", 4), ("JE VALIDE LE DEVIS 1", 1),
])
def test_confirmation_phrase_skips_the_model(monkeypatch, text, number):
    no_model(monkeypatch)
    assert nlu.parse(text, ex1.catalogue(), None, []) == nlu.Intent("confirm", quote_number=number)


@pytest.mark.parametrize("text", ["Annuler", "annuler.", "J'annule", "Annulation !"])
def test_cancel_phrase_skips_the_model(monkeypatch, text):
    no_model(monkeypatch)
    assert nlu.parse(text, ex1.catalogue(), None, []) == nlu.Intent("cancel")


@pytest.mark.parametrize("text", [
    "Je valide le devis deux",                      # number in letters: the model reads it
    "Je valide le devis 2 mais avec 3 plaques",     # a change, not a plain confirmation
    "Non, finalement annuler la moitié",
    "oui",
])
def test_other_phrases_still_go_to_the_model(monkeypatch, text):
    models = fake_client(monkeypatch, json.dumps({"action": "other", "items": [], "quote_number": None,
                                                  "reply": "ok"}))
    assert nlu.parse(text, ex1.catalogue(), None, []).action == "other"
    assert len(models.calls) == 1


# ---- model failures ---------------------------------------------------------------------------

FAILURES = [
    pytest.param(lambda: nlu.genai_errors.ServerError(504, {"error": {"message": "Deadline expired"}}), id="504"),
    pytest.param(lambda: httpx.ReadTimeout("timed out"), id="timeout"),
    pytest.param(lambda: httpx.ConnectError("connection refused"), id="no-connection"),
]


class FlakyModels(FakeModels):
    def __init__(self, text, failing, error):
        super().__init__(text)
        self.failing = failing
        self.error = error

    def generate_content(self, **kwargs):
        if kwargs["model"] in self.failing:
            self.calls.append(kwargs)
            raise self.error()
        return super().generate_content(**kwargs)


def flaky_client(monkeypatch, failing, error=FAILURES[0].values[0]):
    reply = json.dumps({"action": "other", "items": [], "quote_number": None, "reply": "ok"})
    models = FlakyModels(reply, failing, error)
    monkeypatch.setattr(nlu.genai, "Client", lambda **kw: SimpleNamespace(models=models))
    monkeypatch.setenv("GEMINI_MODEL", "main-model")
    monkeypatch.setenv("GEMINI_FALLBACK_MODEL", "backup-model")
    return models


@pytest.mark.parametrize("error", FAILURES)
def test_fallback_model_answers_when_the_main_one_fails(monkeypatch, error):
    models = flaky_client(monkeypatch, failing={"main-model"}, error=error)
    assert nlu.parse("bonjour", ex1.catalogue(), None, []).reply == "ok"
    assert [c["model"] for c in models.calls] == ["main-model", "backup-model"]


def test_error_is_raised_when_both_models_fail(monkeypatch):
    flaky_client(monkeypatch, failing={"main-model", "backup-model"}, error=FAILURES[1].values[0])
    with pytest.raises(httpx.ReadTimeout):
        nlu.parse("bonjour", ex1.catalogue(), None, [])
