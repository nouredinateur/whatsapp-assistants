import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

from app import ex1, ex2, whatsapp

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    ex1.seed()
    yield


app = FastAPI(title="WhatsApp assistants", lifespan=lifespan)


def verify(request: Request) -> PlainTextResponse:
    """Meta calls GET once when the webhook URL is saved in the app dashboard."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == os.environ["META_VERIFY_TOKEN"]:
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(status_code=403)


async def dispatch(request: Request, background: BackgroundTasks, number_id: str, handler) -> dict:
    """Reject unsigned calls, answer 200 at once, and process each message after the response."""
    body = await request.body()
    if not whatsapp.valid_signature(body, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(status_code=403, detail="invalid signature")
    for msg in whatsapp.messages(json.loads(body)):
        if msg["to"] == number_id:
            background.add_task(handler, msg)
        else:
            log.warning("message %s for number %s ignored on this webhook", msg["id"], msg["to"])
    return {"ok": True}


@app.get("/ex1/webhook")
def ex1_verify(request: Request) -> PlainTextResponse:
    return verify(request)


@app.post("/ex1/webhook")
async def ex1_webhook(request: Request, background: BackgroundTasks) -> dict:
    return await dispatch(request, background, os.environ["PIOLET_PHONE_NUMBER_ID"], ex1.handle)


@app.get("/ex2/webhook")
def ex2_verify(request: Request) -> PlainTextResponse:
    return verify(request)


@app.post("/ex2/webhook")
async def ex2_webhook(request: Request, background: BackgroundTasks) -> dict:
    return await dispatch(request, background, str(ex2.load_config()["doctor_phone_number_id"]), ex2.handle)


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}
