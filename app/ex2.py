"""Exercise 2: a patient sends a lab result PDF, the bot sends back the prescription the doctor authorized.

Safety rules: the sender number must map to exactly one patient, the patient ID printed in the
received PDF must be that patient, and the same prescription file goes to a patient only once.
"""

import hashlib
import io
import logging
import os
import re
from pathlib import Path

import yaml
from pypdf import PdfReader
from sqlalchemy import delete

from app import db, whatsapp

log = logging.getLogger(__name__)

PATIENT_ID = re.compile(r"\bP\d{2,}\b")


def load_config() -> dict:
    """Read on every message, so the doctor's edits apply without a restart."""
    with open(os.environ.get("DOCTOR_CONFIG", "config/doctor.yaml"), encoding="utf-8") as f:
        return yaml.safe_load(f)


def normalize(number) -> str:
    """WhatsApp gives wa_id digits (33611111111); the config may say +33 6 11 11 11 11."""
    return re.sub(r"\D", "", str(number))


def patient_ids_in(pdf: bytes) -> set[str]:
    text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    return set(PATIENT_ID.findall(text))


def process(msg: dict, cfg: dict) -> tuple[str, Path | None, str | None]:
    """Return (reply to the sender, prescription to attach or None, alert for the doctor or None)."""
    sender = normalize(msg["from"])
    matches = [p for p in cfg.get("patients") or [] if normalize(p["whatsapp"]) == sender]
    if len(matches) != 1:
        alert = (f"Message de +{sender} : numéro inconnu." if not matches
                 else f"Message de +{sender} : numéro partagé par plusieurs patients, rien n'a été envoyé.")
        return ("Votre numéro n'est pas reconnu par le cabinet. Contactez directement le secrétariat.", None, alert)
    patient = matches[0]

    if not msg["media"] or msg["media"]["mime_type"] != "application/pdf":
        return ("Merci d'envoyer votre résultat d'analyse au format PDF.", None, None)
    pdf = whatsapp.download(msg["media"]["id"])
    inbox = Path(os.environ.get("RECEIVED_DIR", "data/received")) / patient["id"]
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{msg['id']}.pdf").write_bytes(pdf)

    found = patient_ids_in(pdf)
    if found != {patient["id"]}:
        return ("Ce document ne correspond pas à votre dossier. Le cabinet a été prévenu.", None,
                (f"{patient['id']} (+{sender}) a envoyé un résultat au nom de "
                 f"{', '.join(sorted(found)) or 'personne'}. Aucune ordonnance envoyée."))

    folder = Path(cfg["prescriptions_dir"]).resolve()
    file = (folder / (patient.get("prescription") or "")).resolve()
    if not patient.get("authorized") or file.parent != folder or not file.is_file():
        return ("Résultat bien reçu. Votre ordonnance n'est pas encore disponible, le cabinet a été prévenu.", None,
                f"Résultat reçu de {patient['id']}, mais aucune ordonnance autorisée n'est disponible.")

    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    if not db.claim(db.prescription_sends, patient_id=patient["id"], file_sha256=digest, message_sid=msg["id"]):
        return ("Résultat bien reçu. Votre ordonnance vous a déjà été envoyée dans cette conversation.", None,
                f"Nouveau résultat reçu de {patient['id']} (ordonnance déjà envoyée).")
    return ("Résultat bien reçu. Voici votre ordonnance.", file,
            f"Résultat reçu de {patient['id']}, ordonnance envoyée.")


def handle(msg: dict) -> None:
    """Background task for one inbound WhatsApp message."""
    if not db.claim_message(msg["id"]):
        return  # webhook replay (Meta retries until it gets a 200)
    cfg = load_config()
    number_id = str(cfg["doctor_phone_number_id"])
    try:
        reply, prescription, alert = process(msg, cfg)
    except Exception:
        log.exception("ex2 failed for %s", msg["id"])
        reply, prescription, alert = ("Une erreur est survenue. Merci de renvoyer votre document.", None,
                                      f"Erreur technique sur le message {msg['id']}.")
    try:
        # Always the exact sender: same conversation, never another patient.
        if prescription:
            whatsapp.send_document(number_id, msg["from"], prescription, caption=reply)
        else:
            whatsapp.send_text(number_id, msg["from"], reply)
    except Exception:
        if prescription:  # not sent: free the slot so the next attempt can send it
            with db.engine().begin() as conn:
                conn.execute(delete(db.prescription_sends).where(db.prescription_sends.c.message_sid == msg["id"]))
        raise
    if alert and cfg.get("alert_whatsapp"):
        try:
            whatsapp.send_text(number_id, normalize(cfg["alert_whatsapp"]), f"[Cabinet] {alert}")
        except Exception:  # outside the 24 h window WhatsApp refuses free text; the patient reply already left
            log.exception("doctor alert not delivered: %s", alert)
