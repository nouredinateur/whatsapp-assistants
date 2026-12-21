from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app import db, ex1, nlu, stt
from tests.conftest import PIOLET_ID

CLIENT = "33612345678"


def stock(ref):
    with db.engine().connect() as conn:
        return conn.execute(select(db.products.c.stock).where(db.products.c.ref == ref)).scalar()


@pytest.fixture
def intents(monkeypatch):
    """Script the model answers: one Intent per client message, in order."""
    queue, seen = [], []

    def fake_parse(message, catalogue, active_quote, history):
        seen.append({"message": message, "active_quote": active_quote, "history": history})
        return queue.pop(0)

    monkeypatch.setattr(nlu, "parse", fake_parse)
    return queue, seen


def message(sid, body="", media=None, sender=CLIENT):
    return {"id": sid, "from": sender, "to": PIOLET_ID, "type": "audio" if media else "text",
            "text": body, "media": media}


# ---- quantities -------------------------------------------------------------------------------

@pytest.mark.parametrize("m2, pieces", [(6, 2), (7, 3), (9, 3), (0.5, 1), (6.01, 3)])
def test_square_meters_round_up_to_whole_plates(m2, pieces):
    assert ex1.pieces_for(m2, "m2", Decimal(3)) == pieces


def test_half_size_plates():
    assert ex1.pieces_for(7, "m2", Decimal("1.5")) == 5


@pytest.mark.parametrize("qty, unit", [(0, "piece"), (-2, "m2"), (2.5, "piece"), (100_000, "piece")])
def test_invalid_quantities_are_refused(qty, unit):
    with pytest.raises(ex1.Refused):
        ex1.pieces_for(qty, unit, Decimal(3))


def test_same_product_twice_is_merged():
    products = {p["ref"]: p for p in ex1.catalogue()}
    lines = ex1.build_lines([{"ref": "STD", "quantity": 2, "unit": "piece"},
                             {"ref": "STD", "quantity": 7, "unit": "m2"}], products)
    assert [(line["ref"], line["pieces"]) for line in lines] == [("STD", 5)]


# ---- the journey from the test PDF ----------------------------------------------------------

def test_full_journey_from_the_brief(intents, sent):
    queue, seen = intents
    queue += [
        nlu.Intent("quote", [{"ref": "STD", "quantity": 7, "unit": "m2"}]),
        nlu.Intent("quote", [{"ref": "HYD", "quantity": 5, "unit": "piece"}]),
        nlu.Intent("confirm", quote_number=2),
    ]
    ex1.handle(message("SM1", "Il me faut sept mètres carrés de plaques standard."))
    assert sent[-1]["body"].startswith("Devis 1 • Plaque standard (STD), 3 pièces à 9,20 € chacune "
                                       "(7 m² demandés, 9 m² couverts). Total à payer 27,60 €.")

    ex1.handle(message("SM2", "Non, finalement cinq plaques hydrofuges grand format"))
    assert sent[-1]["body"] == (
        "Devis 2 • Remplace le devis 1. Plaque hydrofuge grand format (HYD), 5 pièces à 14,80 € chacune. "
        "Total à payer 74,00 €. Pour commander, écrivez ou dites « Je valide le devis 2 ». "
        "Vous pouvez aussi modifier la demande ou répondre « Annuler »."
    )
    assert seen[1]["active_quote"].startswith("devis 1")
    assert seen[1]["history"][0] == ("client", "Il me faut sept mètres carrés de plaques standard.")

    ex1.handle(message("SM3", "Je valide le devis 2"))
    assert sent[-1]["body"].startswith("Votre commande est confirmée !")
    assert stock("HYD") == 7 and stock("STD") == 40
    assert all(m["to"] == CLIENT and m["from_id"] == PIOLET_ID for m in sent)


def test_superseded_quote_cannot_be_validated(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("quote", [{"ref": "STD", "quantity": 2, "unit": "piece"}]),
              nlu.Intent("quote", [{"ref": "MINI", "quantity": 2, "unit": "piece"}]),
              nlu.Intent("confirm", quote_number=1)]
    for sid in ("SM1", "SM2", "SM3"):
        ex1.handle(message(sid, "..."))
    assert sent[-1]["body"] == "Le devis 1 a été remplacé. Pour commander, écrivez « Je valide le devis 2 »."
    assert stock("STD") == 40 and stock("MINI") == 20


def test_validation_without_number_asks_for_it(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("quote", [{"ref": "STD", "quantity": 1, "unit": "piece"}]), nlu.Intent("confirm")]
    ex1.handle(message("SM1", "1 STD"))
    ex1.handle(message("SM2", "oui"))
    assert "« Je valide le devis 1 »" in sent[-1]["body"]
    assert stock("STD") == 40


def test_confirm_twice_reserves_stock_once(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("quote", [{"ref": "HYD", "quantity": 5, "unit": "piece"}]),
              nlu.Intent("confirm", quote_number=1), nlu.Intent("confirm", quote_number=1)]
    for sid in ("SM1", "SM2", "SM3"):
        ex1.handle(message(sid, "..."))
    assert "déjà confirmé" in sent[-1]["body"]
    assert stock("HYD") == 7


def test_unknown_quote_number_and_no_quote(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("confirm", quote_number=4), nlu.Intent("cancel")]
    ex1.handle(message("SM1", "je valide le devis 4"))
    assert sent[-1]["body"] == "Je ne trouve pas de devis 4."
    ex1.handle(message("SM2", "annuler"))
    assert sent[-1]["body"] == "Vous n'avez aucun devis en cours."


def test_cancel_then_validate(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("quote", [{"ref": "STD", "quantity": 1, "unit": "piece"}]),
              nlu.Intent("cancel"), nlu.Intent("confirm", quote_number=1)]
    for sid in ("SM1", "SM2", "SM3"):
        ex1.handle(message(sid, "..."))
    assert sent[1]["body"].startswith("Le devis 1 est annulé.")
    assert sent[2]["body"] == "Le devis 1 a été annulé."
    assert stock("STD") == 40


# ---- stock ------------------------------------------------------------------------------------

def test_quote_for_exactly_the_stock_is_accepted(intents, sent):
    intents[0].append(nlu.Intent("quote", [{"ref": "HYD", "quantity": 12, "unit": "piece"}]))
    ex1.handle(message("SM1", "12 HYD"))
    assert sent[-1]["body"].startswith("Devis 1 •")


def test_quote_above_stock_is_refused(intents, sent):
    intents[0].append(nlu.Intent("quote", [{"ref": "HYD", "quantity": 37, "unit": "m2"}]))  # 13 plates
    ex1.handle(message("SM1", "37 m² HYD"))
    assert sent[-1]["body"].startswith("Stock insuffisant : Plaque hydrofuge grand format (HYD), 12 pièces")


def test_stock_sold_after_the_quote_blocks_the_order(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("quote", [{"ref": "HYD", "quantity": 10, "unit": "piece"},
                                   {"ref": "STD", "quantity": 1, "unit": "piece"}]),
              nlu.Intent("confirm", quote_number=1)]
    ex1.handle(message("SM1", "..."))
    with db.engine().begin() as conn:  # another client buys HYD in between
        conn.execute(update(db.products).where(db.products.c.ref == "HYD").values(stock=9))
    ex1.handle(message("SM2", "Je valide le devis 1"))
    assert sent[-1]["body"].startswith("Stock insuffisant pour Plaque hydrofuge grand format")
    assert stock("HYD") == 9 and stock("STD") == 40  # whole order rolled back


# ---- messages and failures --------------------------------------------------------------------

def test_replayed_webhook_is_processed_once(intents, sent):
    intents[0].append(nlu.Intent("quote", [{"ref": "STD", "quantity": 1, "unit": "piece"}]))
    ex1.handle(message("SM1", "1 STD"))
    ex1.handle(message("SM1", "1 STD"))
    assert len(sent) == 1


def test_clarification_uses_the_model_question(intents, sent):
    intents[0].append(nlu.Intent("clarify", reply="Grand format (HYD) ou compacte (MINI) ?"))
    ex1.handle(message("SM1", "5 plaques hydrofuges"))
    assert sent[-1]["body"] == "Grand format (HYD) ou compacte (MINI) ?"


def test_quote_without_items_asks_what_to_order(intents, sent):
    intents[0].append(nlu.Intent("quote", []))
    ex1.handle(message("SM1", "un devis svp"))
    assert sent[-1]["body"] == "Quels produits et quelles quantités souhaitez-vous ?"


def test_voice_note_is_transcribed(intents, sent, media, monkeypatch):
    _, seen = intents
    intents[0].append(nlu.Intent("quote", [{"ref": "STD", "quantity": 7, "unit": "m2"}]))
    media["media-1"] = b"ogg"
    monkeypatch.setattr(stt, "transcribe", lambda audio: "il me faut sept mètres carrés de plaques standard")
    ex1.handle(message("SM1", media={"id": "media-1", "mime_type": "audio/ogg; codecs=opus"}))
    assert seen[0]["message"] == "il me faut sept mètres carrés de plaques standard"
    assert sent[-1]["body"].startswith("Devis 1 •")


def test_image_without_text_gets_help(intents, sent):
    ex1.handle(message("SM1", media={"id": "img", "mime_type": "image/jpeg"}))
    assert sent[-1]["body"].startswith("Je n'ai pas compris votre message.")


def test_model_failure_sends_an_apology(monkeypatch, sent):
    def boom(*args):
        raise RuntimeError("API down")
    monkeypatch.setattr(nlu, "parse", boom)
    ex1.handle(message("SM1", "7 m² STD"))
    assert sent[-1]["body"] == ex1.ERROR_REPLY


def test_clients_do_not_share_quotes(intents, sent):
    queue, _ = intents
    queue += [nlu.Intent("quote", [{"ref": "STD", "quantity": 1, "unit": "piece"}]),
              nlu.Intent("confirm", quote_number=1)]
    ex1.handle(message("SM1", "1 STD"))
    ex1.handle(message("SM2", "Je valide le devis 1", sender="33699999999"))
    assert sent[-1]["body"] == "Je ne trouve pas de devis 1."
    assert stock("STD") == 40


def test_voice_note_that_cannot_be_transcribed_gets_a_clear_reply(intents, sent, media, monkeypatch):
    media["media-1"] = b"ogg"

    def boom(audio):
        raise RuntimeError("model missing")
    monkeypatch.setattr(stt, "transcribe", boom)
    ex1.handle(message("SM1", media={"id": "media-1", "mime_type": "audio/ogg; codecs=opus"}))
    assert sent[-1]["body"] == ex1.VOICE_ERROR_REPLY
    assert not intents[0] and sent[-1]["to"] == CLIENT


def test_voice_note_download_failure_gets_a_clear_reply(intents, sent, monkeypatch):
    def boom(media_id):
        raise RuntimeError("Graph API down")
    monkeypatch.setattr(ex1.whatsapp, "download", boom)
    ex1.handle(message("SM1", media={"id": "media-1", "mime_type": "audio/ogg"}))
    assert sent[-1]["body"] == ex1.VOICE_ERROR_REPLY
