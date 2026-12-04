"""Unified Modality Agent Service (parameterized by MODALITY=text|table|image).
Handles per-modality consistent-hash shard retrieval: dense (pgvector) + sparse (BM25) -> RRF -> ONNX rerank."""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic import BaseModel

from shared.config import settings
from shared.embeddings import configure_clip, embed_image_text, embed_query
from shared.fusion import AgentResult
from shared.hashing import ModalityHashRings
from shared.hybrid_retrieval import HybridRetriever
from shared.reranker import Reranker
from shared.vector_store import create_vector_store

logger = logging.getLogger(__name__)
MODALITY = os.getenv("MODALITY", "text").lower()
if MODALITY not in ("text", "table", "image"):
    raise ValueError(f"Unsupported MODALITY={MODALITY!r}; expected text, table, or image")

@asynccontextmanager
async def lifespan(app: FastAPI):
    if MODALITY == "image":
        configure_clip(settings.CLIP_MODEL)
    yield


app = FastAPI(title=f"AgentMesh {MODALITY.capitalize()} Agent Service", lifespan=lifespan)

redis_client = None
if settings.USE_REDIS:
    try:
        import redis
        redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        redis_client.ping()
    except Exception:
        redis_client = None

rings = ModalityHashRings(vnodes=settings.VNODES)
for i in range(settings.SHARD_NODES):
    rings.add_node(MODALITY, f"shard-{i}")

store = create_vector_store(settings.VECTOR_BACKEND, settings.PGVECTOR_DSN)
hybrid = HybridRetriever(redis_client=redis_client)
reranker = Reranker()


class ModalityAgent:
    def __init__(self, modality: str, rings: ModalityHashRings, store, hybrid: HybridRetriever, reranker: Reranker):
        self.modality = modality
        self.rings = rings
        self.store = store
        self.hybrid = hybrid
        self.reranker = reranker

    def shards(self):
        return self.rings.rings[self.modality].nodes

    def retrieve(self, query: str, top_k: int = 5):
        qvec = None
        if self.modality == "image":
            try:
                qvec = embed_image_text(query)
            except Exception as e:
                logger.warning(f"CLIP embedding failed, falling back to sparse retrieval: {e}")
        else:
            qvec = embed_query(query)

        dense_hits, sparse_hits = [], []
        for shard in self.shards():
            if qvec is not None:
                try:
                    dense_hits.extend(self.store.search(self.modality, shard, qvec, top_k * 2))
                except Exception as e:
                    logger.warning(f"Vector search failed on {self.modality}/{shard}: {e}")
            try:
                sparse_hits.extend(self.hybrid.sparse_search(self.modality, shard, query, top_k * 2))
            except Exception as e:
                logger.warning(f"Sparse search failed on {self.modality}/{shard}: {e}")

        dense_hits.sort(key=lambda x: x["score"], reverse=True)
        sparse_hits.sort(key=lambda x: x["score"], reverse=True)
        fused = self.hybrid.hybrid_search(dense_hits, sparse_hits, top_k=top_k * 2)
        return self.reranker.rerank(query, fused, top_k=top_k)

    def run(self, query: str, top_k: int = 5):
        hits = self.retrieve(query, top_k)
        results = []
        for h in hits:
            confidence = min(1.0, 0.4 + 0.3 * h.get("rerank_score", 0) + 0.3 * min(1.0, h["score"] * 60.0))
            results.append(
                AgentResult(
                    modality=self.modality,
                    content=h["metadata"].get("content", ""),
                    source=h["metadata"].get("source", "unknown"),
                    raw_score=h.get("rerank_score", h["score"]),
                    confidence=confidence,
                    metadata=h.get("metadata") if self.modality == "image" else None,
                )
            )
        return results


agent = ModalityAgent(MODALITY, rings, store, hybrid, reranker)


class RetrieveReq(BaseModel):
    query: str
    top_k: int = 5


@app.get("/health")
def health():
    return {"status": "ok", "modality": MODALITY, "shards": len(agent.shards()), "shard_nodes": agent.shards()}


@app.post("/retrieve")
def retrieve(req: RetrieveReq):
    results = agent.run(req.query, req.top_k)
    return {"results": [r.__dict__ for r in results]}
