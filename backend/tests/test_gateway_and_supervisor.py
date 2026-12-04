import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared"))


def _load_app(rel_path: str, module_name: str, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv("USE_REDIS", "false")
        monkeypatch.setenv("VECTOR_BACKEND", "memory")
    spec = importlib.util.spec_from_file_location(module_name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_gateway_rate_limit_and_status(monkeypatch):
    gw = _load_app("services/api-gateway/app/main.py", "gw_main", monkeypatch)
    # Tighten edge limiter for fast deterministic 429 check
    gw.edge_limiter.default_config.capacity = 2
    gw.edge_limiter.default_config.refill_rate = 0

    class FakeResp:
        def json(self):
            return {"queue_depth": 0, "cache_stats": {}, "circuit_states": {}, "shard_map": {}}

        def raise_for_status(self):
            pass

    async def fake_post(*args, **kwargs):
        return FakeResp()

    async def fake_get(*args, **kwargs):
        return FakeResp()

    with TestClient(gw.app) as client:
        monkeypatch.setattr(gw.http_client, "post", fake_post)
        monkeypatch.setattr(gw.http_client, "get", fake_get)

        assert client.get("/health").json()["service"] == "api-gateway"
        assert client.post("/query", json={"query": "hello"}, headers={"X-User-Id": "u1"}).status_code == 200
        assert client.post("/query", json={"query": "hello"}, headers={"X-User-Id": "u1"}).status_code == 200
        assert client.post("/query", json={"query": "hello"}, headers={"X-User-Id": "u1"}).status_code == 429

        status = client.get("/status").json()
        assert status["rate_limiter_rejections"]["u1"] == 1


def test_supervisor_decomposition_contradictions_and_breaker(monkeypatch):
    sup = _load_app("services/supervisor-service/app/main.py", "sup_main", monkeypatch)

    assert sup.decompose_modalities_heuristic("compare table and diagram") == ["text", "table", "image"]
    assert sup.detect_contradictions([
        {"modality": "text", "content": "Revenue was 300 million."},
        {"modality": "table", "content": "metric,value\nrev,330"},
    ])
    assert not sup.detect_contradictions([
        {"modality": "text", "content": "Revenue was 330 million."},
        {"modality": "table", "content": "metric,value\nrev,330"},
    ])

    class FakeResp:
        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

        def raise_for_status(self):
            pass

    calls = {"text": 0}

    async def fake_post(url, *args, **kwargs):
        if "/synthesizer/chat" in url:
            raise RuntimeError("offline")
        if "/text-agent/retrieve" in url:
            calls["text"] += 1
            raise RuntimeError("hung")
        if "/synthesizer/synthesize" in url:
            return FakeResp({"answer": "ok"})
        return FakeResp({"results": []})

    sup.breakers["text"].failure_threshold = 2
    sup.breakers["text"].base_delay = 60.0

    with TestClient(sup.app) as client:
        monkeypatch.setattr(sup.http_client, "post", fake_post)
        for i in range(4):
            r = client.post("/query", json={"query": f"unique query {i}"})
            assert r.status_code == 200
        # After 2 failures, breaker opens and stops calling text-agent
        assert calls["text"] == 2
        assert sup.breakers["text"].state.value == "OPEN"


def test_modality_agent_health(monkeypatch):
    monkeypatch.setenv("MODALITY", "table")
    mod = _load_app("services/modality-agent/app/main.py", "modality_agent_main", monkeypatch)
    with TestClient(mod.app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["modality"] == "table"
        assert body["shards"] == 3
