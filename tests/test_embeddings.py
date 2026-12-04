import numpy as np
import ollama
import pytest

from survival_rag import embeddings


class FakeReply:
    embeddings = [[3.0, 4.0]]


def test_embedding_waits_and_retries_when_ollama_runs_out_of_ports(monkeypatch):
    calls: list[int] = []
    waits: list[float] = []

    def flaky_embed(model: str, input: list[str]) -> FakeReply:
        calls.append(1)
        if len(calls) == 1:
            raise ollama.ResponseError("bind: the system lacked sufficient buffer space or because a queue was full", 400)
        return FakeReply()

    monkeypatch.setattr(embeddings.ollama, "embed", flaky_embed)
    monkeypatch.setattr(embeddings.time, "sleep", waits.append)
    assert np.allclose(embeddings.embed_documents(["x"]), [[0.6, 0.8]])
    assert len(calls) == 2 and waits == [30]


def test_other_ollama_errors_are_not_retried(monkeypatch):
    def broken_embed(model: str, input: list[str]) -> FakeReply:
        raise ollama.ResponseError('model "nope" not found', 404)

    monkeypatch.setattr(embeddings.ollama, "embed", broken_embed)
    monkeypatch.setattr(embeddings.time, "sleep", lambda s: pytest.fail("should not wait"))
    with pytest.raises(ollama.ResponseError):
        embeddings.embed_documents(["x"])
