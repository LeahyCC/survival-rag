import json

import httpx
import pytest
from fastapi.testclient import TestClient

from survival_rag import ask, server
from survival_rag.store import Chunk, Hit

HIT = Hit(Chunk("epa-emergency-water-disinfection.pdf", "EPA water", 1, "Boil for one minute.", 2015), 0.71)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # No Ollama in tests: fake the two calls that reach it.
    monkeypatch.setattr(ask, "retrieve", lambda index, question: [HIT])
    monkeypatch.setattr(ask, "answer", lambda question, hits: iter(["Boil ", "one minute [1]."]))
    return TestClient(server.create_app(load_index=object))


def test_ask_streams_sources_then_tokens_then_done(client: TestClient) -> None:
    response = client.post("/api/ask", json={"question": "how long to boil water"})
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [e["type"] for e in events] == ["sources", "token", "token", "done"]
    assert events[0]["sources"][0] == {
        "n": 1,
        "title": "EPA water",
        "file": "epa-emergency-water-disinfection.pdf",
        "page": 1,
        "year": 2015,
        "score": 0.71,
        "text": "Boil for one minute.",
    }
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Boil one minute [1]."


def test_ask_rejects_empty_question(client: TestClient) -> None:
    assert client.post("/api/ask", json={"question": ""}).status_code == 422


def test_ask_reports_ollama_down_as_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(index: object, question: str) -> list[Hit]:
        raise ConnectionError("Failed to connect to Ollama")

    monkeypatch.setattr(ask, "retrieve", down)
    assert client.post("/api/ask", json={"question": "water"}).status_code == 503


def test_ollama_dropping_the_connection_is_a_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Seen for real when the Ollama app restarted during a request.
    def dropped(index: object, question: str) -> list[Hit]:
        raise httpx.RemoteProtocolError("Server disconnected without sending a response.")

    monkeypatch.setattr(ask, "retrieve", dropped)
    assert client.post("/api/ask", json={"question": "water"}).status_code == 503


def test_model_failure_mid_answer_becomes_an_error_event(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def breaks(question: str, hits: list[Hit]):
        yield "Boil "
        raise ConnectionError("lost Ollama")

    monkeypatch.setattr(ask, "answer", breaks)
    events = [json.loads(line) for line in client.post("/api/ask", json={"question": "water"}).text.splitlines()]
    assert [e["type"] for e in events] == ["sources", "token", "error", "done"]


@pytest.mark.parametrize("name", ["pyproject.toml", "..%2Fpyproject.toml", "not-a-source.pdf"])
def test_pdf_only_serves_listed_sources(client: TestClient, name: str) -> None:
    assert client.get(f"/pdf/{name}").status_code == 404


def test_library_pdfs_are_served_by_their_id(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from survival_rag import config

    book_dir = tmp_path / "pdfs" / "canning"
    book_dir.mkdir(parents=True)
    (book_dir / ".done").write_text("x")
    (book_dir / "old_book-1917.pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(ask, "retrieve", lambda index, question: [HIT])
    client = TestClient(server.create_app(load_index=object))
    assert client.get("/pdf/survivorlibrary/canning/old_book-1917.pdf").status_code == 200
    assert client.get("/pdf/survivorlibrary/canning/../../pyproject.toml").status_code == 404


def test_html_is_rechecked_so_new_builds_load(client: TestClient) -> None:
    if not server.WEB_DIST.exists():
        pytest.skip("web app not built")
    assert client.get("/").headers["cache-control"] == "no-cache"
