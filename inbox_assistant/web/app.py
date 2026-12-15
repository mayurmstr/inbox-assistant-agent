"""Local web demo (FastAPI). Read-only: it triages and shows drafts; there is no send route."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..llm import ModelClient, ProviderError, make_client
from ..models import Email, Tone
from ..outputs import DRAFT_BANNER, digest_dict
from ..parsing import InboxLoadError, load_inbox
from ..triage import triage_inbox

STATIC = Path(__file__).resolve().parent / "static"
DEFAULT_SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "inbox"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_FILES = 200
ALLOWED = {".eml", ".mbox", ".json"}


def samples_dir() -> Path:
    return Path(os.environ.get("INBOX_SAMPLES") or DEFAULT_SAMPLES)


def create_app(mock: bool = True, client: ModelClient | None = None) -> FastAPI:
    app = FastAPI(title="inbox-assistant demo", docs_url=None, redoc_url=None)
    model_client = client or make_client(mock)
    mode = "mock" if model_client.source == "mock" else "claude"

    def _triage(emails: list[Email], owner: str | None, tone: str) -> dict[str, Any]:
        try:
            tone_value = Tone(tone)
        except ValueError as exc:
            raise HTTPException(422, f"tone must be one of {[t.value for t in Tone]}") from exc
        try:
            report = triage_inbox(emails, model_client, owner=owner, tone=tone_value)
        except ProviderError as exc:
            raise HTTPException(503, str(exc)) from exc
        data = digest_dict(report)
        data["draft_banner"] = DRAFT_BANNER
        data["can_send_email"] = False
        return data

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html", media_type="text/html")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "mode": mode, "can_send_email": False}

    @app.get("/api/sample")
    def sample(tone: str = Tone.FRIENDLY.value) -> dict[str, Any]:
        try:
            emails, owner = load_inbox(samples_dir())
        except InboxLoadError as exc:
            raise HTTPException(500, f"sample inbox unavailable: {exc}") from exc
        return _triage(emails, owner, tone)

    @app.post("/api/upload")
    async def upload(
        files: Annotated[list[UploadFile], File()],
        tone: Annotated[str, Form()] = Tone.FRIENDLY.value,
    ) -> dict[str, Any]:
        if not files:
            raise HTTPException(400, "no files uploaded")
        if len(files) > MAX_FILES:
            raise HTTPException(413, f"at most {MAX_FILES} files")
        total = 0
        emails: list[Email] = []
        owner: str | None = None
        # Files are parsed in a private temp dir that is deleted afterwards: nothing is kept.
        with tempfile.TemporaryDirectory(prefix="inbox-assistant-") as tmp:
            for i, f in enumerate(files):
                name = Path(f.filename or f"upload-{i}").name
                suffix = Path(name).suffix.lower()
                if suffix not in ALLOWED:
                    raise HTTPException(415, f"{name}: only .eml, .mbox and .json are accepted")
                data = await f.read()
                total += len(data)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "upload too large (5 MB limit)")
                path = Path(tmp) / f"{i:03d}{suffix}"
                path.write_bytes(data)
                try:
                    loaded, file_owner = load_inbox(path)
                except (InboxLoadError, ValueError, UnicodeDecodeError) as exc:
                    raise HTTPException(400, f"{name}: {exc}") from exc
                for e in loaded:
                    e.source = name
                emails += loaded
                owner = owner or file_owner
        if not emails:
            raise HTTPException(400, "no messages found in the upload")
        return _triage(emails, owner, tone)

    return app


def app_from_env() -> FastAPI:
    """``uvicorn inbox_assistant.web.app:app_from_env --factory`` honours AGENT_MOCK."""
    from ..llm import mock_requested

    return create_app(mock=mock_requested())
