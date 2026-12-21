"""Exercise 1: PIOLET order assistant (quote -> new quote -> validation -> stock reservation)."""

import json
import logging
import math
import os
import threading
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, insert, select, update

from app import db, nlu, stt, whatsapp

log = logging.getLogger(__name__)

CATALOGUE = [
    {"ref": "STD", "name": "Plaque standard", "surface_m2": Decimal(3), "unit_price": Decimal("9.20"), "stock": 40},
    {"ref": "HYD", "name": "Plaque hydrofuge grand format", "surface_m2": Decimal(3), "unit_price": Decimal("14.80"), "stock": 12},
    {"ref": "MINI", "name": "Plaque hydrofuge compacte", "surface_m2": Decimal("1.5"), "unit_price": Decimal("8.90"), "stock": 20},
]
MAX_PIECES = 10_000
HISTORY = 6
VOICE_ERROR_REPLY = "Je n'ai pas pu écouter votre note vocale. Pouvez-vous l'écrire, ou la renvoyer ?"
ERROR_REPLY = "Désolé, une erreur technique est survenue. Merci de renvoyer votre message."

# ponytail: in-process lock per client, fine for one instance; use SELECT ... FOR UPDATE when scaled out.
_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


class Refused(Exception):
    """The request cannot go through; the message is the reply to the client."""


def seed() -> None:
    with db.engine().begin() as conn:
        if conn.execute(select(func.count()).select_from(db.products)).scalar() == 0:
            conn.execute(insert(db.products), CATALOGUE)


def catalogue() -> list[dict]:
    with db.engine().connect() as conn:
        return [dict(r._mapping) for r in conn.execute(select(db.products).order_by(db.products.c.ref))]


# ---- formatting -------------------------------------------------------------------------------

def eur(amount: Decimal) -> str:
    return f"{amount:.2f}".replace(".", ",") + " €"


def num(value) -> str:
    return f"{Decimal(str(value)).normalize():f}".replace(".", ",")


# ---- quantities and quotes --------------------------------------------------------------------

def pieces_for(quantity, unit: str, surface_m2: Decimal) -> int:
    """m² rounds up to whole plates; a plate count must be a whole number."""
    q = Decimal(str(quantity))
    if q <= 0:
        raise Refused("La quantité doit être supérieure à zéro.")
    if unit == "m2":
        pieces = math.ceil(q / surface_m2)
    elif q == q.to_integral_value():
        pieces = int(q)
    else:
        raise Refused("Le nombre de plaques doit être un nombre entier.")
    if pieces > MAX_PIECES:
        raise Refused("Cette quantité dépasse ce que nous pouvons traiter par WhatsApp. Merci d'appeler l'agence.")
    return pieces


def build_lines(items: list[dict], products: dict[str, dict]) -> list[dict]:
    if not items:
        raise Refused("Quels produits et quelles quantités souhaitez-vous ?")
    lines: dict[str, dict] = {}
    for item in items:
        p = products[item["ref"]]
        line = lines.setdefault(p["ref"], {"ref": p["ref"], "name": p["name"], "pieces": 0,
                                           "unit_price": str(p["unit_price"]),
                                           "surface_m2": str(p["surface_m2"]), "m2": None})
        line["pieces"] += pieces_for(item["quantity"], item["unit"], p["surface_m2"])
        if item["unit"] == "m2":
            line["m2"] = str(Decimal(line["m2"] or 0) + Decimal(str(item["quantity"])))
    for line in lines.values():
        stock = products[line["ref"]]["stock"]
        if line["pieces"] > stock:
            raise Refused(f"Stock insuffisant : {line['name']} ({line['ref']}), {stock} pièces disponibles "
                          f"pour {line['pieces']} demandées. Vous pouvez modifier la demande.")
    return list(lines.values())


def total_of(lines: list[dict]) -> Decimal:
    return sum((Decimal(line["unit_price"]) * line["pieces"] for line in lines), Decimal(0))


def describe(lines: list[dict]) -> str:
    out = []
    for line in lines:
        text = f"{line['name']} ({line['ref']}), {line['pieces']} pièces à {eur(Decimal(line['unit_price']))} chacune"
        if line["m2"]:
            covered = line["pieces"] * Decimal(line["surface_m2"])
            text += f" ({num(line['m2'])} m² demandés, {num(covered)} m² couverts)"
        out.append(text + ".")
    return " ".join(out)


def active_quote(conn, phone: str):
    return conn.execute(select(db.quotes).where(db.quotes.c.phone == phone, db.quotes.c.status == "active")).first()


def create_quote(phone: str, items: list[dict]) -> str:
    products = {p["ref"]: p for p in catalogue()}
    lines = build_lines(items, products)
    total = total_of(lines)
    with db.engine().begin() as conn:
        previous = active_quote(conn, phone)
        if previous:
            conn.execute(update(db.quotes).where(db.quotes.c.id == previous.id).values(status="superseded"))
        last = conn.execute(select(func.max(db.quotes.c.number)).where(db.quotes.c.phone == phone)).scalar() or 0
        number = last + 1
        conn.execute(insert(db.quotes).values(phone=phone, number=number, status="active",
                                              items_json=json.dumps(lines), total=total))
    head = f"Devis {number} • " + (f"Remplace le devis {previous.number}. " if previous else "")
    return (f"{head}{describe(lines)} Total à payer {eur(total)}. "
            f"Pour commander, écrivez ou dites « Je valide le devis {number} ». "
            f"Vous pouvez aussi modifier la demande ou répondre « Annuler ».")


def confirm(phone: str, number: int | None) -> str:
    with db.engine().begin() as conn:
        current = active_quote(conn, phone)
        if number is None:
            if current:
                return f"Pour confirmer, écrivez ou dites « Je valide le devis {current.number} »."
            return "Vous n'avez aucun devis en cours. Que souhaitez-vous commander ?"
        quote = conn.execute(select(db.quotes).where(db.quotes.c.phone == phone,
                                                     db.quotes.c.number == number)).first()
        if quote is None:
            return f"Je ne trouve pas de devis {number}." + (
                f" Votre devis en cours est le devis {current.number}." if current else "")
        if quote.status == "confirmed":
            return f"Le devis {number} est déjà confirmé. Votre commande est enregistrée sous la référence CMD-{quote.id}."
        if quote.status != "active":
            reason = "a été remplacé" if quote.status == "superseded" else "a été annulé"
            return f"Le devis {number} {reason}." + (
                f" Pour commander, écrivez « Je valide le devis {current.number} »." if current else "")
        lines = json.loads(quote.items_json)
        for line in lines:  # guarded update: never goes below zero, even with concurrent orders
            done = conn.execute(update(db.products)
                                .where(db.products.c.ref == line["ref"], db.products.c.stock >= line["pieces"])
                                .values(stock=db.products.c.stock - line["pieces"]))
            if done.rowcount != 1:
                raise Refused(f"Stock insuffisant pour {line['name']} ({line['ref']}) depuis l'envoi du devis. "
                              "Merci de modifier la demande.")
        conn.execute(update(db.quotes).where(db.quotes.c.id == quote.id).values(status="confirmed"))
    return (f"Votre commande est confirmée ! Référence CMD-{quote.id}. "
            f"{describe(lines)} Total à payer {eur(Decimal(quote.total))}.")


def cancel(phone: str) -> str:
    with db.engine().begin() as conn:
        current = active_quote(conn, phone)
        if not current:
            return "Vous n'avez aucun devis en cours."
        conn.execute(update(db.quotes).where(db.quotes.c.id == current.id).values(status="cancelled"))
    return f"Le devis {current.number} est annulé. Écrivez-moi quand vous voulez une nouvelle demande."


# ---- conversation -----------------------------------------------------------------------------

def _history(phone: str) -> list[tuple[str, str]]:
    with db.engine().connect() as conn:
        rows = conn.execute(select(db.conversation.c.role, db.conversation.c.text)
                            .where(db.conversation.c.phone == phone)
                            .order_by(db.conversation.c.id.desc()).limit(HISTORY)).all()
    return [(r.role, r.text) for r in reversed(rows)]


def _log(phone: str, role: str, text: str) -> None:
    with db.engine().begin() as conn:
        conn.execute(insert(db.conversation).values(phone=phone, role=role, text=text))


def _message_text(msg: dict) -> str:
    if msg["text"]:
        return msg["text"]
    if msg["media"] and msg["media"]["mime_type"].startswith("audio/"):
        try:
            return stt.transcribe(whatsapp.download(msg["media"]["id"]))
        except Exception as exc:
            log.exception("voice note %s not transcribed", msg["id"])
            raise Refused(VOICE_ERROR_REPLY) from exc
    return ""


def reply_to(phone: str, text: str) -> str:
    if not text:
        return "Je n'ai pas compris votre message. Envoyez un texte ou une note vocale avec les produits et les quantités."
    with db.engine().connect() as conn:
        current = active_quote(conn, phone)
    summary = None
    if current:
        summary = f"devis {current.number} : {describe(json.loads(current.items_json))}"
    intent = nlu.parse(text, catalogue(), summary, _history(phone))
    try:
        if intent.action == "quote":
            return create_quote(phone, intent.items)
        if intent.action == "confirm":
            return confirm(phone, intent.quote_number)
        if intent.action == "cancel":
            return cancel(phone)
    except Refused as refused:
        return str(refused)
    return intent.reply or "Je peux préparer un devis pour des plaques STD, HYD ou MINI. Que vous faut-il ?"


def handle(msg: dict) -> None:
    """Background task for one inbound WhatsApp message."""
    if not db.claim_message(msg["id"]):
        return  # webhook replay (Meta retries until it gets a 200)
    phone = msg["from"]
    with _locks[phone]:
        try:
            text = _message_text(msg)
            answer = reply_to(phone, text)
            if text:
                _log(phone, "client", text)
            _log(phone, "assistant", answer)
        except Refused as refused:  # a reply meant for the client, not a bug
            answer = str(refused)
        except Exception:
            log.exception("ex1 failed for %s", msg["id"])
            answer = ERROR_REPLY
        whatsapp.send_text(os.environ["PIOLET_PHONE_NUMBER_ID"], phone, answer)
