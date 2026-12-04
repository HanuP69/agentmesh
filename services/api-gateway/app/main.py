"""API Gateway — FastAPI edge service with Python Redis token-bucket rate limiting and SSE telemetry."""
import json
import os
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from shared.config import settings
from shared.rate_limiter import BucketConfig, TokenBucketRateLimiter

INTERNAL_BASE = os.getenv("INTERNAL_BASE_URL", "http://nginx-internal:8080")
SUPERVISOR_URL = os.getenv("SUPERVISOR_URL", f"{INTERNAL_BASE}/supervisor")
INGESTION_URL = os.getenv("INGESTION_URL", f"{INTERNAL_BASE}/ingestion")

redis_client = None
if settings.USE_REDIS:
    try:
        import redis
        redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        redis_client.ping()
    except Exception:
        redis_client = None

edge_limiter = TokenBucketRateLimiter(
    redis_client=redis_client,
    default_config=BucketConfig(capacity=1000, refill_rate=200),
)

http_client: Optional[httpx.AsyncClient] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global http_client
    http_client = httpx.AsyncClient(
        limits=httpx.Limits(max_connections=1000, max_keepalive_connections=200),
        timeout=httpx.Timeout(60.0),
    )
    yield
    await http_client.aclose()


app = FastAPI(title="AgentMesh API Gateway", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_ORIGIN, "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class QueryReq(BaseModel):
    query: str
    top_k: int = 5
    urgency: float = 1.0
    provider: Optional[str] = None


def _client_id(request: Request) -> str:
    user_hdr = request.headers.get("x-user-id")
    if user_hdr:
        return user_hdr
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return f"ip:{fwd.split(',')[0].strip()}"
    host = request.client.host if request.client else "unknown"
    return f"ip:{host}"


@app.get("/health")
def health():
    return {"status": "ok", "service": "api-gateway"}


@app.post("/query")
async def query(req: QueryReq, request: Request):
    if not edge_limiter.allow(_client_id(request)):
        raise HTTPException(status_code=429, detail="rate limit exceeded")
    try:
        resp = await http_client.post(f"{SUPERVISOR_URL}/query", json=req.model_dump())
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPStatusError as e:
        raise HTTPException(status_code=e.response.status_code, detail=e.response.text)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Internal Server Error: {e}")


@app.post("/ingest/text")
async def ingest_text(doc_id: str, source: str, text: str):
    try:
        resp = await http_client.post(
            f"{INGESTION_URL}/ingest/text",
            params={"doc_id": doc_id, "source": source, "text": text},
            timeout=180.0,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception:
        raise HTTPException(status_code=502, detail="Ingestion service timed out or returned an error")


@app.post("/ingest/table")
async def ingest_table(doc_id: str, source: str, table_text: str):
    try:
        resp = await http_client.post(
            f"{INGESTION_URL}/ingest/table",
            params={"doc_id": doc_id, "source": source, "table_text": table_text},
            timeout=180.0,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception:
        raise HTTPException(status_code=502, detail="Ingestion service timed out or returned an error")


@app.post("/ingest/upload")
async def ingest_upload(file: UploadFile = File(...), caption: str = Form("")):
    try:
        data = await file.read()
        files = {"file": (file.filename or "upload", data, file.content_type or "application/octet-stream")}
        resp = await http_client.post(
            f"{INGESTION_URL}/ingest/upload",
            files=files,
            data={"caption": caption},
            timeout=180.0,
        )
        resp.raise_for_status()
        return resp.json()
    except Exception:
        raise HTTPException(status_code=502, detail="Ingestion service timed out or returned an error")


@app.get("/status")
async def status():
    try:
        resp = await http_client.get(f"{SUPERVISOR_URL}/status", timeout=5.0)
        data = resp.json()
    except Exception:
        data = {"error": "supervisor unreachable"}
    data["rate_limiter_rejections"] = edge_limiter.rejection_counts()
    return data


@app.get("/stream/status")
async def stream_status():
    async def event_stream():
        try:
            async with http_client.stream("GET", f"{SUPERVISOR_URL}/stream/status", timeout=120.0) as upstream:
                async for line in upstream.aiter_lines():
                    if line.startswith("data: "):
                        try:
                            payload = json.loads(line[6:])
                            payload["rate_limiter_rejections"] = edge_limiter.rejection_counts()
                            yield f"data: {json.dumps(payload)}\n\n"
                            continue
                        except Exception:
                            pass
                        yield f"{line}\n\n"
        except Exception:
            yield 'data: {"error": "stream disconnected"}\n\n'

    return StreamingResponse(event_stream(), media_type="text/event-stream")
