"""Turn one client message into a structured intent with one Gemini call.

The model only reads the request. Quantities, prices, stock and quote state stay in code.
"""

import json
import logging
import os
import re
from dataclasses import dataclass, field

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

SYSTEM = """Tu es l'assistant de commande WhatsApp de PIOLET, vendeur de matériaux de construction.
Tu lis le dernier message d'un chef de chantier et tu rends uniquement l'intention en JSON.

Catalogue (référence, produit, surface d'une plaque) :
{catalogue}

Règles :
- action "quote" : le client demande des produits, ou modifie sa demande. "items" contient la liste
  COMPLETE de la nouvelle demande (reprends les lignes du devis en cours que le client garde).
  unit "m2" si le client donne une surface, "piece" s'il donne un nombre de plaques.
- action "confirm" : le client valide un devis. "quote_number" = le numéro qu'il cite, sinon null.
- action "cancel" : le client annule.
- action "clarify" : la demande est ambiguë (par exemple "plaques hydrofuges" sans le format :
  HYD grand format ou MINI compacte ?), ou il manque la quantité. Pose une seule question courte
  dans "reply". Ne devine jamais une référence.
- action "other" : salutation ou hors sujet. Réponds brièvement dans "reply" et rappelle ce que tu sais faire.
  Tu ne connais ni la livraison, ni les délais, ni les horaires, ni aucun produit hors catalogue :
  n'affirme et ne promets jamais rien sur ces sujets, dis que l'agence PIOLET répondra.
- "reply" est en français, vouvoiement, sans prix (le code calcule les prix). null pour quote/confirm/cancel.
- Les nombres écrits en lettres ou transcrits d'une note vocale ("sept", "cinq") deviennent des nombres."""


def _schema(refs: list[str]) -> dict:
    nullable = lambda t: {"anyOf": [{"type": t}, {"type": "null"}]}
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["quote", "confirm", "cancel", "clarify", "other"]},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string", "enum": refs},
                        "quantity": {"type": "number"},
                        "unit": {"type": "string", "enum": ["m2", "piece"]},
                    },
                    "required": ["ref", "quantity", "unit"],
                    "additionalProperties": False,
                },
            },
            "quote_number": nullable("integer"),
            "reply": nullable("string"),
        },
        "required": ["action", "items", "quote_number", "reply"],
        "additionalProperties": False,
    }


log = logging.getLogger(__name__)


@dataclass
class Intent:
    action: str
    items: list[dict] = field(default_factory=list)
    quote_number: int | None = None
    reply: str | None = None


# Fixed phrases skip the model: the order itself must not depend on an API that can time out.
CONFIRM = re.compile(r"^\W*(?:je\s+)?(?:valide|confirme)\s+(?:le\s+)?devis\s*(?:n[°o]\s*)?(\d+)\W*$", re.IGNORECASE)
CANCEL = re.compile(r"^\W*(?:annuler|j'annule|annulation)\W*$", re.IGNORECASE)


def quick_intent(message: str) -> Intent | None:
    if m := CONFIRM.match(message):
        return Intent("confirm", quote_number=int(m.group(1)))
    if CANCEL.match(message):
        return Intent("cancel")
    return None


def parse(message: str, catalogue: list[dict], active_quote: str | None, history: list[tuple[str, str]]) -> Intent:
    if intent := quick_intent(message):
        return intent
    cat = "\n".join(f"- {p['ref']} : {p['name']}, {p['surface_m2']} m²" for p in catalogue)
    convo = "\n".join(f"{role}: {text}" for role, text in history) or "(aucun)"
    user = (
        f"Devis en cours : {active_quote or 'aucun'}\n\n"
        f"Derniers échanges :\n{convo}\n\n"
        f"Nouveau message du client :\n{message}"
    )
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM.format(catalogue=cat),
        response_mime_type="application/json",
        response_json_schema=_schema([p["ref"] for p in catalogue]),
        temperature=0,
    )
    # The client reads GEMINI_API_KEY. Keep a reference: the SDK closes its HTTP client when the object
    # is collected. 20 s per call: past that, the next model is tried, then the client gets the apology.
    client = genai.Client(http_options=types.HttpOptions(
        timeout=20_000, retry_options=types.HttpRetryOptions(attempts=1)))
    models = [os.environ.get("GEMINI_MODEL", "gemini-3.5-flash"),
              os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite")]
    for n, model in enumerate(models):
        try:
            response = client.models.generate_content(model=model, contents=user, config=config)
            break
        except (genai_errors.APIError, httpx.TransportError):  # the SDK passes timeouts and lost connections as is
            log.warning("Gemini model %s failed", model, exc_info=True)
            if n == len(models) - 1:
                raise
    if not response.text:  # blocked by a safety filter, or empty
        return Intent("other")
    data = json.loads(response.text)
    return Intent(data["action"], data["items"], data["quote_number"], data["reply"])
