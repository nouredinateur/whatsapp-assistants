import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import ex1, ex2, whatsapp
from app.main import app
from tests.conftest import DOCTOR_ID, PIOLET_ID


def payload(number_id, messages=None, statuses=None):
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": number_id}}
    if messages:
        value["messages"] = messages
    if statuses:
        value["statuses"] = statuses
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]}


TEXT = {"from": "33611111111", "id": "wamid.1", "type": "text", "text": {"body": " bonjour "}}
VOICE = {"from": "33611111111", "id": "wamid.2", "type": "audio",
         "audio": {"id": "m-1", "mime_type": "audio/ogg; codecs=opus", "voice": True}}
ROUTES = [("/ex1/webhook", PIOLET_ID), ("/ex2/webhook", DOCTOR_ID)]


def signed(body: bytes, secret="app-secret") -> dict:
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


@pytest.fixture
def handled(monkeypatch):
    calls = []
    monkeypatch.setattr(ex1, "handle", lambda msg: calls.append(("ex1", msg)))
    monkeypatch.setattr(ex2, "handle", lambda msg: calls.append(("ex2", msg)))
    return calls


@pytest.mark.parametrize("path, number_id", ROUTES)
def test_signed_messages_are_dispatched(path, number_id, handled):
    body = json.dumps(payload(number_id, [TEXT, VOICE])).encode()
    with TestClient(app) as client:
        assert client.post(path, content=body, headers=signed(body)).status_code == 200
    assert [(name, m["id"]) for name, m in handled] == [(path[1:4], "wamid.1"), (path[1:4], "wamid.2")]
    assert handled[0][1]["text"] == "bonjour" and handled[0][1]["from"] == "33611111111"
    assert handled[1][1]["media"] == {"id": "m-1", "mime_type": "audio/ogg; codecs=opus"}


@pytest.mark.parametrize("path, number_id", ROUTES)
@pytest.mark.parametrize("headers", [{}, {"X-Hub-Signature-256": "sha256=bad"}, "other-secret"])
def test_unsigned_calls_are_rejected(path, number_id, headers, handled):
    body = json.dumps(payload(number_id, [TEXT])).encode()
    if headers == "other-secret":
        headers = signed(body, secret="other-secret")
    with TestClient(app) as client:
        assert client.post(path, content=body, headers=headers).status_code == 403
    assert handled == []


@pytest.mark.parametrize("path, number_id", ROUTES)
def test_status_updates_and_other_numbers_are_ignored(path, number_id, handled):
    with TestClient(app) as client:
        for body in (payload(number_id, statuses=[{"id": "wamid.1", "status": "read"}]),
                     payload("someone-else", [TEXT])):
            raw = json.dumps(body).encode()
            assert client.post(path, content=raw, headers=signed(raw)).status_code == 200
    assert handled == []


@pytest.mark.parametrize("path", ["/ex1/webhook", "/ex2/webhook"])
def test_webhook_verification(path):
    with TestClient(app) as client:
        ok = client.get(path, params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"})
        assert ok.status_code == 200 and ok.text == "42"
        bad = client.get(path, params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"})
        assert bad.status_code == 403


# ---- Graph API calls, through a mock transport -------------------------------------------------

def mock_graph(monkeypatch, handler) -> list[httpx.Request]:
    """Route every httpx call of app.whatsapp to `handler` and record the requests."""
    requests, real_client = [], httpx.Client
    transport = httpx.MockTransport(lambda r: requests.append(r) or handler(r))
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    monkeypatch.setattr(httpx, "post", lambda url, **kw: real_client(transport=transport).post(url, **kw))
    return requests


def meta(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/media"):
        return httpx.Response(200, json={"id": "uploaded-1"})
    if request.url.path.endswith("/messages"):
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
    if request.url.host == "lookaside.fbsbx.com":
        return httpx.Response(200, content=b"%PDF-bytes")
    return httpx.Response(200, json={"url": "https://lookaside.fbsbx.com/file?id=1"})


def test_send_document_uploads_then_sends(monkeypatch, tmp_path):
    requests = mock_graph(monkeypatch, meta)
    pdf = tmp_path / "ordonnance-P01.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    assert whatsapp.send_document("222", "33611111111", pdf, "Voici votre ordonnance.") == "wamid.out"
    upload, send = requests
    assert upload.url.path.endswith("/222/media") and upload.headers["Authorization"] == "Bearer token"
    body = json.loads(send.content)
    assert send.url.path.endswith("/222/messages") and body["to"] == "33611111111"
    assert body["document"] == {"id": "uploaded-1", "filename": "ordonnance-P01.pdf",
                                "caption": "Voici votre ordonnance."}


def test_download_follows_the_media_url_with_the_token(monkeypatch):
    requests = mock_graph(monkeypatch, meta)
    assert whatsapp.download("m-1") == b"%PDF-bytes"
    lookup, fetch = requests
    assert lookup.url.path.endswith("/m-1")
    assert fetch.headers["Authorization"] == "Bearer token"


def test_graph_error_raises(monkeypatch):
    mock_graph(monkeypatch, lambda r: httpx.Response(400, json={"error": {"code": 131030}}))
    with pytest.raises(httpx.HTTPStatusError):
        whatsapp.send_text("222", "33611111111", "x")
