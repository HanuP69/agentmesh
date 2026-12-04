"""Supervisor Service — hierarchical multi-agent orchestrator in FastAPI.
Uses shared ModalityAwareCache, PriorityTaskQueue, CircuitBreaker, and crossModalRerank."""
import asyncio
import json
import logging
import os
import re
import uuid
from contextlib import asynccontextmanager
from typing import List, Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from shared.cache import ModalityAwareCache
from shared.circuit_breaker import CircuitBreaker, CircuitOpenError
from shared.config import settings
from shared.fusion import AgentResult, cross_modal_rerank
from shared.priority_queue import PriorityTaskQueue, Task

logger = logging.getLogger(__name__)

INTERNAL_BASE = os.getenv("INTERNAL_BASE_URL", "http://nginx-internal:8080")
AGENT_URLS = {
    "text": os.getenv("TEXT_AGENT_URL", f"{INTERNAL_BASE}/text-agent"),
    "table": os.getenv("TABLE_AGENT_URL", f"{INTERNAL_BASE}/table-agent"),
    "image": os.getenv("IMAGE_AGENT_URL", f"{INTERNAL_BASE}/image-agent"),
}
SYNTHESIZER_URL = os.getenv("SYNTHESIZER_URL", f"{INTERNAL_BASE}/synthesizer")

TABLE_HINTS = re.compile(r"\b(table|row|column|compare|numbers|stat|metric)\b", re.IGNORECASE)
IMAGE_HINTS = re.compile(r"\b(diagram|screenshot|image|picture|chart|figure)\b", re.IGNORECASE)
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")

redis_client = None
if settings.USE_REDIS:
    try:
        import redis
        redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        redis_client.ping()
    except Exception:
        redis_client = None

cache = ModalityAwareCache(redis_client=redis_client)
task_queue = PriorityTaskQueue(redis_client=redis_client)
breakers = {
    m: CircuitBreaker(m, failure_threshold=5, base_delay=0.5, cap_delay=30.0)
    for m in AGENT_URLS
}
shard_map = {m: [] for m in AGENT_URLS}
in_flight_queries = 0
http_client: Optional[httpx.AsyncClient] = None


async def refresh_shard_map():
    if http_client is None:
        return
    for modality, url in AGENT_URLS.items():
        try:
            r = await http_client.get(f"{url}/health", timeout=3.0)
            data = r.json()
            if isinstance(data.get("shard_nodes"), list):
                shard_map[modality] = data["shard_nodes"]
        except Exception:
            pass


async def _shard_poll_loop():
    while True:
        await refresh_shard_map()
        await asyncio.sleep(15)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global http_client
    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=1000, max_keepalive_connections=200),
        timeout=httpx.Timeout(60.0),
    )
    poll_task = asyncio.create_task(_shard_poll_loop())
    yield
    poll_task.cancel()
    await http_client.aclose()


app = FastAPI(title="AgentMesh Supervisor Service", lifespan=lifespan)


def decompose_modalities_heuristic(query: str) -> List[str]:
    modalities = ["text"]
    if TABLE_HINTS.search(query):
        modalities.append("table")
    if IMAGE_HINTS.search(query):
        modalities.append("image")
    return modalities


async def decompose_modalities_llm(query: str, provider: Optional[str]) -> List[str]:
    prompt = (
        "Given a user query, determine which modalities are required. "
        "Available: 'text' (always included), 'table' (structured data), 'image' (visual content).\n"
        "Respond with ONLY a comma-separated list.\n\n"
        f"Query: {query}\nRequired Modalities:"
    )
    try:
        resp = await http_client.post(
            f"{SYNTHESIZER_URL}/chat",
            json={"agent_type": "synthesizer", "prompt": prompt, "provider": provider},
            timeout=30.0,
        )
        resp.raise_for_status()
        raw = resp.json()["response"].lower()
        parsed = [m for m in ("text", "table", "image") if m in raw]
        return parsed or ["text"]
    except Exception as e:
        logger.warning(f"LLM decomposition failed, falling back to heuristic: {e}")
        return decompose_modalities_heuristic(query)


def detect_contradictions(fused: List[dict]) -> List[str]:
    nums_by_mod = {}
    for item in fused:
        nums = set(NUM_RE.findall(item.get("content", "")))
        if nums:
            nums_by_mod.setdefault(item["modality"], set()).update(nums)
    if "table" in nums_by_mod and "text" in nums_by_mod:
        if nums_by_mod["table"] and nums_by_mod["text"] and nums_by_mod["table"].isdisjoint(nums_by_mod["text"]):
            return [f"Possible contradiction: table numbers {sorted(nums_by_mod['table'])} differ from text numbers {sorted(nums_by_mod['text'])}"]
    return []


async def _call_agent(modality: str, query: str, top_k: int) -> List[dict]:
    try:
        return await breakers[modality].call_async(lambda: _fetch_agent(modality, query, top_k))
    except CircuitOpenError:
        logger.warning(f"Agent {modality} skipped: circuit open")
        return []
    except Exception as e:
        logger.warning(f"Agent {modality} call failed: {e}")
        return []


async def _fetch_agent(modality: str, query: str, top_k: int) -> List[dict]:
    resp = await http_client.post(
        f"{AGENT_URLS[modality]}/retrieve",
        json={"query": query, "top_k": top_k},
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.json().get("results", [])


async def fan_out(modalities: List[str], query: str, top_k: int, urgency: float) -> List[dict]:
    # Enqueue modality subtasks into the Redis priority queue (weighted by modality cost),
    # dequeue in priority order, and dispatch concurrently with circuit-breaker guards.
    valid = [m for m in modalities if m in AGENT_URLS]
    for m in valid:
        task_queue.push(Task(task_id=f"{uuid.uuid4().hex}:{m}", modality=m, payload={"query": query, "top_k": top_k}, urgency=urgency))

    ordered = []
    for _ in valid:
        popped = task_queue.pop(timeout=1)
        if popped:
            ordered.append(popped.modality)
    if not ordered:
        ordered = valid

    batches = await asyncio.gather(*[_call_agent(m, query, top_k) for m in ordered])
    return [item for batch in batches for item in batch]


class QueryReq(BaseModel):
    query: str
    top_k: int = 5
    urgency: float = 1.0
    provider: Optional[str] = None


def current_status() -> dict:
    return {
        "queue_depth": in_flight_queries + task_queue.depth(),
        "cache_stats": cache.stats(),
        "circuit_states": {m: b.snapshot() for m, b in breakers.items()},
        "shard_map": shard_map,
    }


@app.get("/health")
def health():
    return {"status": "ok", "queue_depth": in_flight_queries}


@app.post("/query")
async def query(req: QueryReq):
    global in_flight_queries
    in_flight_queries += 1
    try:
        cache_id = f"{req.query}::{req.top_k}"
        cached = cache.get(cache_id, "response")
        if cached is not None:
            return cached

        modalities = await decompose_modalities_llm(req.query, req.provider)
        raw_results = await fan_out(modalities, req.query, req.top_k, req.urgency)

        agent_results = [
            AgentResult(
                modality=r["modality"],
                content=r["content"],
                source=r["source"],
                raw_score=r["raw_score"],
                confidence=r["confidence"],
                metadata=r.get("metadata"),
            )
            for r in raw_results
        ]
        fused = cross_modal_rerank(agent_results)
        contradictions = detect_contradictions(fused)

        try:
            resp = await http_client.post(
                f"{SYNTHESIZER_URL}/synthesize",
                json={"query": req.query, "context": fused[:8], "provider": req.provider},
                timeout=60.0,
            )
            resp.raise_for_status()
            answer = resp.json()["answer"]
        except Exception as e:
            top = fused[0]["content"] if fused else "none"
            answer = f"(synthesis unavailable: {e}) Top result: {top}"

        images = [
            {
                "base64": f["metadata"]["image_base64"],
                "source": f["source"],
                "caption": f.get("content") or f"Image from {f['source']}",
                "score": f["fused_score"],
            }
            for f in fused
            if f["modality"] == "image" and f.get("metadata") and f["metadata"].get("image_base64")
        ]

        response_data = {
            "answer": answer,
            "images": images,
            "citations": [
                {
                    "modality": f["modality"],
                    "source": f["source"],
                    "snippet": f["content"][:200],
                    "score": f["fused_score"],
                    "metadata": f.get("metadata"),
                }
                for f in fused
            ],
            "contradictions": contradictions,
            "modalities_used": modalities,
        }
        cache.put(cache_id, "response", response_data)
        return response_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Internal Server Error: {e}")
    finally:
        in_flight_queries -= 1


@app.get("/status")
def status():
    return current_status()


@app.get("/stream/status")
async def stream_status():
    async def event_stream():
        for _ in range(30):
            yield f"data: {json.dumps(current_status())}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(event_stream(), media_type="text/event-stream")
