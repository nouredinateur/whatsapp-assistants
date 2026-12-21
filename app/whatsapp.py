"""Everything that talks to the Meta WhatsApp Cloud API (Graph API)."""

import hashlib
import hmac
import logging
import os
from pathlib import Path

import httpx

log = logging.getLogger(__name__)


def _url(path: str) -> str:
    return f"https://graph.facebook.com/{os.environ.get('GRAPH_API_VERSION', 'v23.0')}/{path}"


def _auth() -> dict:
    return {"Authorization": f"Bearer {os.environ['META_ACCESS_TOKEN']}"}


def _checked(resp: httpx.Response) -> httpx.Response:
    if resp.is_error:
        log.error("Graph API %s %s: %s", resp.request.method, resp.status_code, resp.text)
        resp.raise_for_status()
    return resp


# ---- inbound ----------------------------------------------------------------------------------

def valid_signature(body: bytes, header: str) -> bool:
    """X-Hub-Signature-256 is the HMAC-SHA256 of the raw body with the app secret."""
    expected = "sha256=" + hmac.new(os.environ["META_APP_SECRET"].encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


def messages(payload: dict) -> list[dict]:
    """Flatten a webhook payload into simple messages. Status updates (sent, read...) are skipped."""
    out = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            to = (value.get("metadata") or {}).get("phone_number_id")
            for m in value.get("messages") or []:
                kind = m.get("type")
                media = m.get(kind) if kind in ("audio", "document", "image", "video") else None
                out.append({
                    "id": m["id"],
                    "from": m["from"],  # wa_id: digits only, e.g. 33611111111
                    "to": to,
                    "type": kind,
                    "text": ((m.get("text") or {}).get("body") or "").strip(),
                    "media": {"id": media["id"], "mime_type": media.get("mime_type", "")} if media else None,
                })
    return out


def download(media_id: str) -> bytes:
    """Two steps: the media ID gives a short-lived URL, which also needs the token."""
    with httpx.Client(headers=_auth(), timeout=30) as client:
        url = _checked(client.get(_url(media_id))).json()["url"]
        return _checked(client.get(url)).content


# ---- outbound ---------------------------------------------------------------------------------

def _send(from_id: str, to: str, message: dict) -> str:
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, **message}
    resp = _checked(httpx.post(_url(f"{from_id}/messages"), headers=_auth(), json=body, timeout=30))
    return resp.json()["messages"][0]["id"]


def send_text(from_id: str, to: str, body: str) -> str:
    return _send(from_id, to, {"type": "text", "text": {"body": body}})


def send_document(from_id: str, to: str, path: Path, caption: str) -> str:
    """Upload the PDF to Meta, then send it. No public link to the file is ever created."""
    with path.open("rb") as f:
        resp = httpx.post(_url(f"{from_id}/media"), headers=_auth(), timeout=60,
                          data={"messaging_product": "whatsapp", "type": "application/pdf"},
                          files={"file": (path.name, f, "application/pdf")})
    media_id = _checked(resp).json()["id"]
    return _send(from_id, to, {"type": "document",
                               "document": {"id": media_id, "filename": path.name, "caption": caption}})
