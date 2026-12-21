import shutil
from pathlib import Path

import pytest
import yaml

from app import db, ex1, whatsapp

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
PIOLET_ID = "111111111111111"
DOCTOR_ID = "222222222222222"


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Fresh database, config and fake WhatsApp API for every test. monkeypatch restores everything."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/test.db")
    monkeypatch.setenv("META_APP_SECRET", "app-secret")
    monkeypatch.setenv("META_VERIFY_TOKEN", "verify-me")
    monkeypatch.setenv("META_ACCESS_TOKEN", "token")
    monkeypatch.setenv("PIOLET_PHONE_NUMBER_ID", PIOLET_ID)
    monkeypatch.setenv("RECEIVED_DIR", str(tmp_path / "received"))

    prescriptions = tmp_path / "prescriptions"
    shutil.copytree(ROOT / "data" / "prescriptions", prescriptions)
    cfg = yaml.safe_load((ROOT / "config" / "doctor.yaml").read_text())
    cfg["prescriptions_dir"] = str(prescriptions)
    cfg["doctor_phone_number_id"] = DOCTOR_ID
    write_config(tmp_path, cfg)
    monkeypatch.setenv("DOCTOR_CONFIG", str(tmp_path / "doctor.yaml"))

    db.engine.cache_clear()
    ex1.seed()
    yield
    db.engine.cache_clear()


def write_config(tmp_path, cfg):
    (tmp_path / "doctor.yaml").write_text(yaml.safe_dump(cfg))


@pytest.fixture
def config(tmp_path):
    def update(change):
        cfg = yaml.safe_load((tmp_path / "doctor.yaml").read_text())
        change(cfg)
        write_config(tmp_path, cfg)
        return cfg
    return update


@pytest.fixture
def sent(monkeypatch):
    """Capture outgoing WhatsApp messages instead of calling the Graph API."""
    messages = []

    def send_text(from_id, to, body):
        messages.append({"from_id": from_id, "to": to, "body": body, "document": None})
        return f"wamid.out{len(messages)}"

    def send_document(from_id, to, path, caption):
        messages.append({"from_id": from_id, "to": to, "body": caption, "document": path})
        return f"wamid.out{len(messages)}"

    monkeypatch.setattr(whatsapp, "send_text", send_text)
    monkeypatch.setattr(whatsapp, "send_document", send_document)
    return messages


@pytest.fixture
def media(monkeypatch):
    """Map fake WhatsApp media IDs to bytes."""
    files = {}
    monkeypatch.setattr(whatsapp, "download", lambda media_id: files[media_id])
    return files


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()
