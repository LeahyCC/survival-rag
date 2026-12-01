"""HTTP API for the web frontend. Start it with `rag serve`.

  POST /api/ask      {"question": "..."}  ->  a stream of JSON lines:
                       {"type": "sources", "sources": [...]}   first, once
                       {"type": "token", "text": "..."}        many, as the model writes
                       {"type": "error", "message": "..."}     only if the model fails mid-answer
                       {"type": "done"}                        last
  GET  /pdf/<file>   the source PDF, so the browser can open it at #page=N
  GET  /             the built React app (web/dist), when it exists

Why JSON lines and not one JSON reply: the answer takes ~20 seconds, and streaming
lets the page show the sources at once and the answer word by word.
"""

import json
from collections.abc import Awaitable, Callable, Iterator
from functools import cache

import httpx
import ollama
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from survival_rag import ask, config
from survival_rag.sources import all_sources
from survival_rag.store import Hit, Index

WEB_DIST = config.ROOT / "web" / "dist"

# What the ollama client raises when Ollama is not running, drops the connection
# (for example when the Ollama app restarts mid-request), or a model is missing.
OLLAMA_ERRORS = (ConnectionError, httpx.HTTPError, ollama.ResponseError)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


def create_app(load_index: Callable[[], Index] = Index) -> FastAPI:
    app = FastAPI(title="survival-rag")
    # Load the index on the first question, not at import, so tests can pass a fake.
    get_index = cache(load_index)
    # Only known sources can be served: the URL is looked up, never turned into a path.
    # Every downloaded book can be opened, not only the indexed ones.
    pdf_paths = {source.file: source.path for source in all_sources(categories=None)}

    @app.post("/api/ask")
    def ask_question(body: AskRequest) -> StreamingResponse:
        question = body.question.strip()
        try:
            hits = ask.retrieve(get_index(), question)
        except OLLAMA_ERRORS as error:
            raise HTTPException(503, f"Ollama is not answering: {error}") from error
        return StreamingResponse(_answer_events(question, hits), media_type="application/x-ndjson")

    @app.get("/pdf/{file:path}")  # library ids contain slashes: survivorlibrary/<category>/<name>
    def pdf(file: str) -> FileResponse:
        path = pdf_paths.get(file)
        if path is None or not path.exists():
            raise HTTPException(404, "No such source")
        return FileResponse(path, media_type="application/pdf")

    @app.middleware("http")
    async def recheck_html(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        # Browsers cached index.html and kept running an old build after `npm run build`.
        # The JS and CSS files get a new name each build, so only the HTML needs rechecking.
        response = await call_next(request)
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    if WEB_DIST.exists():
        app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")
    return app


def _answer_events(question: str, hits: list[Hit]) -> Iterator[str]:
    yield _line({"type": "sources", "sources": [_source_json(n, hit) for n, hit in enumerate(hits, start=1)]})
    try:
        for text in ask.answer(question, hits):
            if text:
                yield _line({"type": "token", "text": text})
    except OLLAMA_ERRORS as error:
        # Headers are already sent, so an HTTP error code is no longer possible. Report it in the stream.
        yield _line({"type": "error", "message": f"The model stopped: {error}"})
    yield _line({"type": "done"})


def _source_json(n: int, hit: Hit) -> dict[str, object]:
    chunk = hit.chunk
    return {
        "n": n,
        "title": chunk.title,
        "file": chunk.source_file,
        "page": chunk.page,
        "year": chunk.year,
        "score": round(hit.score, 3),
        "text": chunk.text,
    }


def _line(event: dict[str, object]) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"
