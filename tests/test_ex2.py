import io

import pytest
from pypdf import PdfWriter
from sqlalchemy import func, select

from app import db, ex2, whatsapp
from tests.conftest import DOCTOR_ID, fixture_bytes

P01 = "33611111111"
P02 = "33622222222"
ALERTS = "33600000000"


def result(sid, sender=P01, pdf="bilan-P01.pdf", mime="application/pdf", media=None):
    if media is not None:
        media[f"media-{sid}"] = fixture_bytes(pdf)
    return {"id": sid, "from": sender, "to": DOCTOR_ID, "type": "document", "text": "",
            "media": {"id": f"media-{sid}", "mime_type": mime}}


def to_patient(sent):
    return [m for m in sent if m["to"] != ALERTS]


def alerts(sent):
    return [m["body"] for m in sent if m["to"] == ALERTS]


def test_result_gets_the_authorized_prescription(sent, media, tmp_path):
    ex2.handle(result("wamid.1", media=media))
    reply = to_patient(sent)[0]
    assert reply["to"] == P01 and reply["from_id"] == DOCTOR_ID
    assert reply["body"] == "Résultat bien reçu. Voici votre ordonnance."
    assert reply["document"].name == "ordonnance-P01.pdf"
    assert (tmp_path / "received" / "P01" / "wamid.1.pdf").read_bytes() == fixture_bytes("bilan-P01.pdf")
    assert alerts(sent) == ["[Cabinet] Résultat reçu de P01, ordonnance envoyée."]


def test_second_patient_gets_their_own_prescription(sent, media):
    ex2.handle(result("wamid.1", sender=P02, pdf="bilan-P02.pdf", media=media))
    assert to_patient(sent)[0]["document"].name == "ordonnance-P02.pdf"
    assert to_patient(sent)[0]["to"] == P02


def test_replayed_webhook_sends_nothing_more(sent, media):
    ex2.handle(result("wamid.1", media=media))
    ex2.handle(result("wamid.1", media=media))
    assert len(to_patient(sent)) == 1


def test_new_result_does_not_resend_the_same_prescription(sent, media):
    ex2.handle(result("wamid.1", media=media))
    ex2.handle(result("wamid.2", media=media))
    second = to_patient(sent)[1]
    assert second["document"] is None
    assert "déjà été envoyée" in second["body"]


def test_updated_prescription_file_is_sent_again(sent, media, config):
    cfg = config(lambda c: None)
    ex2.handle(result("wamid.1", media=media))
    with open(f"{cfg['prescriptions_dir']}/ordonnance-P01.pdf", "ab") as f:
        f.write(b"\n% new version")
    ex2.handle(result("wamid.2", media=media))
    assert to_patient(sent)[1]["document"] is not None


def test_unknown_sender_gets_nothing(sent, media):
    ex2.handle(result("wamid.1", sender="212600000000", media=media))
    assert to_patient(sent)[0]["document"] is None
    assert "n'est pas reconnu" in to_patient(sent)[0]["body"]
    assert alerts(sent) == ["[Cabinet] Message de +212600000000 : numéro inconnu."]


def test_number_shared_by_two_patients_sends_nothing(sent, media, config):
    config(lambda c: c["patients"][1].update(whatsapp="+33 6 11 11 11 11"))
    ex2.handle(result("wamid.1", media=media))
    assert to_patient(sent)[0]["document"] is None
    assert "plusieurs patients" in alerts(sent)[0]


def test_result_of_another_patient_is_refused(sent, media):
    ex2.handle(result("wamid.1", sender=P01, pdf="bilan-P02.pdf", media=media))
    assert to_patient(sent)[0]["document"] is None
    assert to_patient(sent)[0]["body"].startswith("Ce document ne correspond pas")
    assert "au nom de P02" in alerts(sent)[0]


def test_pdf_without_patient_id_is_refused(sent, media):
    writer, out = PdfWriter(), io.BytesIO()
    writer.add_blank_page(width=200, height=200)
    writer.write(out)
    media["media-wamid.1"] = out.getvalue()
    ex2.handle(result("wamid.1"))
    assert to_patient(sent)[0]["document"] is None
    assert "au nom de personne" in alerts(sent)[0]


def test_unreadable_pdf_is_refused(sent, media):
    media["media-wamid.1"] = b"not a pdf"
    ex2.handle(result("wamid.1"))
    assert to_patient(sent)[0]["document"] is None
    assert to_patient(sent)[0]["body"].startswith("Une erreur est survenue")


@pytest.mark.parametrize("change", [
    lambda c: c["patients"][0].update(authorized=False),
    lambda c: c["patients"][0].pop("prescription"),
    lambda c: c["patients"][0].update(prescription="missing.pdf"),
    lambda c: c["patients"][0].update(prescription="../doctor.yaml"),
])
def test_no_authorized_prescription(sent, media, config, change):
    config(change)
    ex2.handle(result("wamid.1", media=media))
    assert to_patient(sent)[0]["document"] is None
    assert "pas encore disponible" in to_patient(sent)[0]["body"]
    with db.engine().connect() as conn:
        assert conn.execute(select(func.count()).select_from(db.prescription_sends)).scalar() == 0


def test_message_without_pdf(sent, media):
    ex2.handle(result("wamid.1", mime="image/jpeg", media=media))
    assert to_patient(sent)[0]["body"] == "Merci d'envoyer votre résultat d'analyse au format PDF."
    ex2.handle({"id": "wamid.2", "from": P01, "to": DOCTOR_ID, "type": "text", "text": "bonjour", "media": None})
    assert to_patient(sent)[1]["body"] == "Merci d'envoyer votre résultat d'analyse au format PDF."


def test_doctor_number_comes_from_config(sent, media, config):
    config(lambda c: c.update(doctor_phone_number_id="999", alert_whatsapp=None))
    ex2.handle(result("wamid.1", media=media))
    assert [m["from_id"] for m in sent] == ["999"]


def test_failed_download_tells_patient_and_doctor(sent, monkeypatch):
    def boom(media_id):
        raise RuntimeError("Graph API down")
    monkeypatch.setattr(whatsapp, "download", boom)
    ex2.handle(result("wamid.1"))
    assert to_patient(sent)[0]["body"].startswith("Une erreur est survenue")
    assert alerts(sent) == ["[Cabinet] Erreur technique sur le message wamid.1."]


def test_failed_send_allows_a_later_send(sent, media, monkeypatch):
    real_send_document = whatsapp.send_document

    def failing(*args, **kwargs):
        raise RuntimeError("Graph API down")
    monkeypatch.setattr(whatsapp, "send_document", failing)
    with pytest.raises(RuntimeError):
        ex2.handle(result("wamid.1", media=media))
    monkeypatch.setattr(whatsapp, "send_document", real_send_document)
    ex2.handle(result("wamid.2", media=media))
    assert to_patient(sent)[0]["document"] is not None


def test_alert_outside_the_24h_window_does_not_break_the_reply(sent, media, monkeypatch):
    patient_send = whatsapp.send_text

    def send_text(from_id, to, body):
        if to == ALERTS:
            raise RuntimeError("(#131047) Re-engagement message")
        return patient_send(from_id, to, body)
    monkeypatch.setattr(whatsapp, "send_text", send_text)
    ex2.handle(result("wamid.1", sender="212600000000", media=media))
    assert "n'est pas reconnu" in to_patient(sent)[0]["body"]
