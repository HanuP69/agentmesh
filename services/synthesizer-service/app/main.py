"""Synthesizer Service — unified LLM gateway (Gemini / OpenAI-compatible NIM & Ollama)
protected by TokenBucketRateLimiter and per-agent CircuitBreakers."""
import logging
from typing import List, Optional

import requests as http_requests
from fastapi import FastAPI
from pydantic import BaseModel

from shared.circuit_breaker import CircuitBreaker
from shared.config import settings
from shared.rate_limiter import TokenBucketRateLimiter

logger = logging.getLogger(__name__)
app = FastAPI(title="AgentMesh Synthesizer Service")

redis_client = None
if settings.USE_REDIS:
    try:
        import redis
        redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        redis_client.ping()
    except Exception:
        redis_client = None

rate_limiter = TokenBucketRateLimiter(redis_client=redis_client)
breakers = {
    "text_agent": CircuitBreaker("text_agent"),
    "image_agent": CircuitBreaker("image_agent"),
    "table_agent": CircuitBreaker("table_agent"),
    "synthesizer": CircuitBreaker("synthesizer"),
}


class LLMClient:
    """Single strategy wrapper across Gemini, NVIDIA NIM, and Ollama OpenAI-compatible APIs."""

    def __init__(self, rl: TokenBucketRateLimiter, br: dict):
        self.rate_limiter = rl
        self.breakers = br

    def _call_provider(self, provider: str, agent_type: str, prompt: str, max_tokens: Optional[int]) -> str:
        p = provider.lower()
        if p == "gemini":
            if not settings.GEMINI_API_KEY:
                return f"[gemini-offline-stub] summarized({len(prompt)} chars of context)"
            url = f"{settings.GEMINI_BASE_URL}/v1beta/models/{settings.GEMINI_LLM_MODEL}:generateContent"
            resp = http_requests.post(
                url,
                params={"key": settings.GEMINI_API_KEY},
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=30,
            )
            resp.raise_for_status()
            return resp.json()["candidates"][0]["content"]["parts"][0]["text"]

        if p == "nim":
            if not settings.NIM_API_KEY:
                return f"[stub-response] summarized({len(prompt)} chars of context)"
            url = f"{settings.NIM_BASE_URL}/chat/completions"
            headers = {"Authorization": f"Bearer {settings.NIM_API_KEY}", "Content-Type": "application/json"}
            model = settings.NIM_LLM_MODEL
        elif p == "ollama":
            url = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/v1/chat/completions"
            headers = {"Content-Type": "application/json"}
            model = settings.OLLAMA_SYNTH_MODEL if agent_type == "synthesizer" else settings.OLLAMA_LLM_MODEL
        else:
            return f"[stub-response] summarized({len(prompt)} chars of context)"

        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens or 512,
        }
        try:
            resp = http_requests.post(url, headers=headers, json=payload, timeout=60)
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        except Exception as e:
            if p == "ollama":
                logger.warning(f"Ollama unavailable, returning offline stub: {e}")
                return f"[ollama-offline-stub] summarized({len(prompt)} chars of context)"
            raise

    def chat(self, agent_type: str, prompt: str, max_tokens: Optional[int] = None, provider: Optional[str] = None) -> str:
        if not self.rate_limiter.allow(agent_type):
            raise RuntimeError(f"rate limit exceeded for {agent_type}")
        target = provider or settings.LLM_PROVIDER
        breaker = self.breakers.get(agent_type)
        call_fn = lambda: self._call_provider(target, agent_type, prompt, max_tokens)
        return breaker.call(call_fn) if breaker else call_fn()


llm_client = LLMClient(rate_limiter, breakers)


class ChatReq(BaseModel):
    agent_type: str
    prompt: str
    max_tokens: Optional[int] = None
    provider: Optional[str] = None


class SynthesizeReq(BaseModel):
    query: str
    context: List[dict]
    provider: Optional[str] = None


@app.get("/health")
def health():
    return {"status": "ok", "provider": settings.LLM_PROVIDER}


@app.post("/chat")
def chat(req: ChatReq):
    return {"response": llm_client.chat(req.agent_type, req.prompt, req.max_tokens, req.provider)}


@app.post("/synthesize")
def synthesize(req: SynthesizeReq):
    lines = []
    for r in req.context[:8]:
        mod = r.get("modality", "?")
        src = r.get("source", "?")
        content = r.get("content", "")
        lines.append(f"[image:{src}] (Extracted Image: {content})" if mod == "image" else f"[{mod}:{src}] {content}")
    prompt = (
        "Answer the query using only the provided context, and cite sources as [modality:source].\n\n"
        f"Query: {req.query}\n\nContext:\n" + "\n\n".join(lines) + "\n\nAnswer:"
    )
    try:
        answer = llm_client.chat("synthesizer", prompt, provider=req.provider)
    except Exception as e:
        logger.error(f"Synthesis failed: {e}")
        top = req.context[0].get("content", "none") if req.context else "none"
        answer = f"(synthesis unavailable: {e}) Top result: {top}"
    return {"answer": answer}


@app.get("/breakers")
def get_breakers():
    return [b.snapshot() for b in breakers.values()]


@app.get("/rate-limiter/rejections")
def get_rejections():
    return rate_limiter.rejection_counts()
