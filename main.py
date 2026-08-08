import hashlib
import hmac
import json
import os
import secrets
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from google.cloud import firestore
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from pydantic import BaseModel

API_KEY = os.environ["API_KEY"]
DISCORD_PUBLIC_KEY = os.environ["DISCORD_PUBLIC_KEY"]
GITHUB_DISPATCH_TOKEN = os.environ["GITHUB_DISPATCH_TOKEN"]

GITHUB_REPO = "ma5638/automations-collections"
BRIEFING_WORKFLOW_FILE = "claude-briefing.yml"

app = FastAPI()
db = firestore.Client()

STATE_COLLECTION = "state"
TASKS_COLLECTION = "tasks"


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


class CreateTaskBody(BaseModel):
    title: str
    description: str = ""
    priority: str = "normal"


class UpdateTaskBody(BaseModel):
    status: str


def create_task(title: str, description: str = "", priority: str = "normal") -> dict:
    doc_ref = db.collection(TASKS_COLLECTION).document()
    task = {
        "title": title,
        "description": description,
        "priority": priority,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "completed_at": None,
    }
    doc_ref.set(task)
    return {"id": doc_ref.id, **task}


def tasks_etag(tasks: list[dict]) -> str:
    canonical = json.dumps(tasks, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


@app.post("/tasks")
def create_task_route(body: CreateTaskBody):
    return create_task(body.title, body.description, body.priority)


@app.get("/tasks")
def list_tasks(request: Request):
    docs = db.collection(TASKS_COLLECTION).order_by("created_at").stream()
    tasks = [{"id": doc.id, **doc.to_dict()} for doc in docs]
    etag = tasks_etag(tasks)

    if_none_match = request.headers.get("if-none-match", "").strip('"')
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})

    return JSONResponse(content={"tasks": tasks}, headers={"ETag": f'"{etag}"'})


@app.patch("/tasks/{task_id}")
def update_task(task_id: str, body: UpdateTaskBody):
    doc_ref = db.collection(TASKS_COLLECTION).document(task_id)
    if not doc_ref.get().exists:
        raise HTTPException(404, "task not found")

    updates: dict[str, Any] = {"status": body.status}
    updates["completed_at"] = datetime.now(timezone.utc).isoformat() if body.status == "done" else None
    doc_ref.update(updates)
    return {"id": task_id, **doc_ref.get().to_dict()}


COMMAND_RESPONSES = {
    "hi": "hi",
}


def handle_task_command(data: dict) -> str:
    subcommand = (data.get("options") or [{}])[0]
    if subcommand.get("name") != "add":
        return "Unknown /task subcommand."

    sub_options = {opt["name"]: opt["value"] for opt in subcommand.get("options", [])}
    title = sub_options.get("text", "").strip()
    if not title:
        return "Task text can't be empty."

    create_task(title)
    return f"Added task: {title}"


def trigger_workflow_dispatch(workflow_file: str, ref: str = "main", inputs: dict | None = None) -> None:
    url = f"https://api.github.com/repos/{GITHUB_REPO}/actions/workflows/{workflow_file}/dispatches"
    payload: dict[str, Any] = {"ref": ref}
    if inputs:
        payload["inputs"] = inputs
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {GITHUB_DISPATCH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "personal-generic-server",
        },
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        if response.status != 204:
            raise RuntimeError(f"unexpected GitHub API status {response.status}")


def wrap_untrusted_instruction(text: str) -> str:
    # A per-invocation random tag so untrusted content can't forge a
    # matching closing tag to escape the delimiter — see the prompt in
    # claude-briefing.yml for how this is treated on the receiving end.
    tag = f"instruction-{secrets.token_hex(4)}"
    return f"<{tag}>{text}</{tag}>"


def handle_more_news_command(data: dict) -> str:
    options = {opt["name"]: opt["value"] for opt in data.get("options", [])}
    extra_instruction = options.get("instruction", "").strip()

    inputs = {}
    if extra_instruction:
        inputs["extra_instruction"] = wrap_untrusted_instruction(extra_instruction)

    try:
        trigger_workflow_dispatch(BRIEFING_WORKFLOW_FILE, inputs=inputs)
    except (urllib.error.HTTPError, urllib.error.URLError, RuntimeError) as e:
        return f"Failed to trigger the briefing: {e}"

    if extra_instruction:
        return "Kicking off a fresh threat briefing with your note — it'll post here in a minute or two."
    return "Kicking off a fresh threat briefing — it'll post here in a minute or two."


def handle_task_list_command(data: dict) -> str:
    options = {opt["name"]: opt["value"] for opt in data.get("options", [])}
    status_filter = options.get("status", "pending")

    docs = db.collection(TASKS_COLLECTION).order_by("created_at").stream()
    tasks = [{"id": doc.id, **doc.to_dict()} for doc in docs]
    if status_filter != "all":
        tasks = [t for t in tasks if t.get("status") == status_filter]

    if not tasks:
        return "No tasks." if status_filter == "all" else f"No {status_filter} tasks."

    limit = 15
    lines = [
        f"[{'x' if t.get('status') == 'done' else ' '}] `{t['id'][:8]}` ({t.get('priority', 'normal')}) {t['title']}"
        for t in tasks[:limit]
    ]
    if len(tasks) > limit:
        lines.append(f"...and {len(tasks) - limit} more.")
    return "\n".join(lines)


@app.post("/discord/interactions")
async def discord_interactions(request: Request):
    body = await request.json()
    if body.get("type") == 1:  # PING, sent by Discord to verify the endpoint URL
        return {"type": 1}  # PONG
    if body.get("type") == 2:  # APPLICATION_COMMAND
        data = body.get("data", {})
        command_name = data.get("name", "")
        if command_name == "task":
            content = handle_task_command(data)
        elif command_name == "task-list":
            content = handle_task_list_command(data)
        elif command_name == "more-news":
            content = handle_more_news_command(data)
        else:
            content = COMMAND_RESPONSES.get(command_name, "Not implemented yet.")
        return {"type": 4, "data": {"content": content}}
    return {"type": 4, "data": {"content": "Not implemented yet."}}
