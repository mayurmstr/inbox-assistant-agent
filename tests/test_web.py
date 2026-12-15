from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from inbox_assistant.web.app import create_app

from .conftest import ROOT, SAMPLES


@pytest.fixture(scope="module")
def client() -> TestClient:
    return TestClient(create_app(mock=True))


def test_health_reports_mock_and_no_sending(client):
    assert client.get("/api/health").json() == {
        "status": "ok",
        "mode": "mock",
        "can_send_email": False,
    }


def test_index_page_has_copy_but_no_send(client):
    html = client.get("/").text
    assert "Copy draft" in html
    assert "Mock mode" in html
    assert "Built by" in html and "https://github.com/mayurmstr" in html
    lowered = html.lower()
    assert ">send<" not in lowered and "/api/send" not in lowered
    assert "innerhtml" not in lowered  # email content is rendered as text only
    assert "<script src=" not in lowered and "<link " not in lowered  # no CDN


def test_no_route_can_send(client):
    paths = {getattr(r, "path", "") for r in client.app.routes}
    assert {"/", "/api/health", "/api/sample", "/api/upload"} <= paths
    assert not any("send" in p or "smtp" in p for p in paths)
    methods = {m for r in client.app.routes for m in (getattr(r, "methods", None) or [])}
    assert "DELETE" not in methods and "PUT" not in methods


def test_sample_inbox_is_prioritised(client):
    data = client.get("/api/sample", params={"tone": "brief"}).json()
    assert data["mode"] == "mock" and data["can_send_email"] is False
    prios = [t["priority"] for t in data["threads"]]
    assert prios == sorted(prios, reverse=True)
    drafted = [t for t in data["threads"] if t["draft"]]
    assert drafted and all(t["draft"]["tone"] == "brief" for t in drafted)
    assert all(t["draft"] is None for t in data["threads"] if t["category"] == "suspicious")


def test_upload_eml_files(client):
    files = [
        ("files", (p.name, p.read_bytes(), "message/rfc822"))
        for p in sorted(SAMPLES.glob("09-*.eml")) + sorted(SAMPLES.glob("04-*.eml"))
    ]
    data = client.post("/api/upload", files=files, data={"tone": "formal"}).json()
    cats = {t["subject"]: t["category"] for t in data["threads"]}
    assert cats["Question about wholesale pricing"] == "suspicious"
    assert cats["Year-end tax review meeting"] == "needs_reply"


def test_upload_mbox(client):
    mbox = ROOT / "samples" / "inbox.mbox"
    r = client.post("/api/upload", files=[("files", ("inbox.mbox", mbox.read_bytes()))])
    assert r.status_code == 200 and len(r.json()["threads"]) == 18


def test_upload_rejects_other_types_and_bad_tone(client):
    r = client.post("/api/upload", files=[("files", ("a.exe", b"MZ"))])
    assert r.status_code == 415
    assert client.get("/api/sample", params={"tone": "angry"}).status_code == 422
    r = client.post("/api/upload", files=[("files", ("x.json", b"{bad"))])
    assert r.status_code == 400 and "not valid JSON" in r.json()["detail"]
