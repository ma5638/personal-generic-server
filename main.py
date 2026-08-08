import hmac
import os
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from google.cloud import firestore
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pydantic import BaseModel

API_KEY = os.environ["API_KEY"]
DISCORD_PUBLIC_KEY = os.environ["DISCORD_PUBLIC_KEY"]

app = FastAPI()
db = firestore.Client()

STATE_COLLECTION = "state"


def doc_id_for(namespace: str) -> str:
    # Firestore treats "/" as path nesting inside a bare document ID, so
    # namespaces like "project/key" need a safe, reversible-enough encoding.
    return namespace.replace("/", "__")


def verify_discord_signature(signature: str, timestamp: str, body: bytes) -> bool:
    if not signature or not timestamp:
        return False
    try:
        verify_key = VerifyKey(bytes.fromhex(DISCORD_PUBLIC_KEY))
        verify_key.verify(timestamp.encode() + body, bytes.fromhex(signature))
        return True
    except (BadSignatureError, ValueError):
        return False


def verify_api_key(request: Request) -> bool:
    auth = request.headers.get("authorization", "")
    provided = auth[len("Bearer "):] if auth.startswith("Bearer ") else ""
    return hmac.compare_digest(provided, API_KEY)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if request.url.path == "/discord/interactions":
        signature = request.headers.get("x-signature-ed25519", "")
        timestamp = request.headers.get("x-signature-timestamp", "")
        body = await request.body()
        if not verify_discord_signature(signature, timestamp, body):
            return JSONResponse(status_code=401, content={"error": "invalid request signature"})
    else:
        if not verify_api_key(request):
            return JSONResponse(status_code=401, content={"error": "invalid or missing API key"})
    return await call_next(request)


class PutStateBody(BaseModel):
    value: Any


class AppendBody(BaseModel):
    items: list[str]
    max_items: int = 200


@app.get("/state/{namespace:path}")
def read_state(namespace: str):
    doc = db.collection(STATE_COLLECTION).document(doc_id_for(namespace)).get()
    value = doc.to_dict().get("value") if doc.exists else None
    return {"namespace": namespace, "value": value}


@app.put("/state/{namespace:path}")
def write_state(namespace: str, body: PutStateBody):
    db.collection(STATE_COLLECTION).document(doc_id_for(namespace)).set(
        {"namespace": namespace, "value": body.value}
    )
    return {"namespace": namespace, "value": body.value}


@app.delete("/state/{namespace:path}")
def delete_state(namespace: str):
    db.collection(STATE_COLLECTION).document(doc_id_for(namespace)).delete()
    return {"namespace": namespace, "deleted": True}


@app.post("/state/{namespace:path}/append")
def append_state(namespace: str, body: AppendBody):
    doc_ref = db.collection(STATE_COLLECTION).document(doc_id_for(namespace))
    doc = doc_ref.get()
    existing = doc.to_dict().get("value", []) if doc.exists else []
    if existing is None:
        existing = []
    if not isinstance(existing, list):
        raise HTTPException(400, "stored value at this namespace is not a list")

    seen = set(existing)
    added = 0
    for item in body.items:
        if item not in seen:
            existing.append(item)
            seen.add(item)
            added += 1

    trimmed = existing[-body.max_items:] if body.max_items > 0 else existing
    doc_ref.set({"namespace": namespace, "value": trimmed})
    return {"namespace": namespace, "added": added, "total": len(trimmed), "value": trimmed}


@app.post("/discord/interactions")
async def discord_interactions(request: Request):
    body = await request.json()
    if body.get("type") == 1:  # PING, sent by Discord to verify the endpoint URL
        return {"type": 1}  # PONG
    # No slash commands designed yet — placeholder response.
    return {"type": 4, "data": {"content": "Not implemented yet."}}
