"""Turn one client message into a structured intent with one Gemini call.

The model only reads the request. Quantities, prices, stock and quote state stay in code.
"""

import json
import os
from dataclasses import dataclass, field

from google import genai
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


@dataclass
class Intent:
    action: str
    items: list[dict] = field(default_factory=list)
    quote_number: int | None = None
    reply: str | None = None


def parse(message: str, catalogue: list[dict], active_quote: str | None, history: list[tuple[str, str]]) -> Intent:
    cat = "\n".join(f"- {p['ref']} : {p['name']}, {p['surface_m2']} m²" for p in catalogue)
    convo = "\n".join(f"{role}: {text}" for role, text in history) or "(aucun)"
    user = (
        f"Devis en cours : {active_quote or 'aucun'}\n\n"
        f"Derniers échanges :\n{convo}\n\n"
        f"Nouveau message du client :\n{message}"
    )
    # The client reads GEMINI_API_KEY. Set GEMINI_MODEL to move to a newer model.
    # Keep a reference: the SDK closes its HTTP client when the object is collected.
    # 20 s and 2 attempts at most: past that, the client gets the apology instead of a long silence.
    client = genai.Client(http_options=types.HttpOptions(
        timeout=20_000, retry_options=types.HttpRetryOptions(attempts=2)))
    response = client.models.generate_content(
        model=os.environ.get("GEMINI_MODEL", "gemini-3.5-flash"),
        contents=user,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM.format(catalogue=cat),
            response_mime_type="application/json",
            response_json_schema=_schema([p["ref"] for p in catalogue]),
            temperature=0,
        ),
    )
    if not response.text:  # blocked by a safety filter, or empty
        return Intent("other")
    data = json.loads(response.text)
    return Intent(data["action"], data["items"], data["quote_number"], data["reply"])
