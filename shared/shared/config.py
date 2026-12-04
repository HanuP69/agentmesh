import os


class Settings:
    REDIS_URL: str = os.getenv("REDIS_URL", "redis://redis:6379/0")
    VECTOR_BACKEND: str = os.getenv("VECTOR_BACKEND", "pgvector")  # pgvector or memory
    ML_SERVICE_URL: str = os.getenv("ML_SERVICE_URL")
    if not ML_SERVICE_URL:
        ML_SERVICE_URL = "http://localhost:8099" if os.name == "nt" else "http://nginx-internal:8080/ml"
    elif os.name == "nt" and "nginx-internal" in ML_SERVICE_URL:
        ML_SERVICE_URL = "http://localhost:8099"

    PGVECTOR_DSN: str = os.getenv("PGVECTOR_DSN", "postgresql://postgres:postgres@pgvector:5432/agentmesh")

    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "ollama")  # ollama | nim | gemini
    NIM_API_KEY: str = os.getenv("NIM_API_KEY", "")
    NIM_BASE_URL: str = os.getenv("NIM_BASE_URL", "https://integrate.api.nvidia.com/v1")
    NIM_LLM_MODEL: str = os.getenv("NIM_LLM_MODEL", "meta/llama-3.1-70b-instruct")

    OLLAMA_BASE_URL: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    OLLAMA_LLM_MODEL: str = os.getenv("OLLAMA_LLM_MODEL", "gemma4:e4b")
    OLLAMA_SYNTH_MODEL: str = os.getenv("OLLAMA_SYNTH_MODEL", "gemma4:e4b")

    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_BASE_URL: str = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com")
    GEMINI_LLM_MODEL: str = os.getenv("GEMINI_LLM_MODEL", "gemini-3.1-flash-lite")

    CLIP_MODEL: str = os.getenv("CLIP_MODEL", "ViT-B-32")

    RRF_K: int = int(os.getenv("RRF_K", "60"))
    HYBRID_DENSE_WEIGHT: float = float(os.getenv("HYBRID_DENSE_WEIGHT", "0.25"))
    HYBRID_SPARSE_WEIGHT: float = float(os.getenv("HYBRID_SPARSE_WEIGHT", "0.75"))

    FRONTEND_ORIGIN: str = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
    USE_REDIS: bool = os.getenv("USE_REDIS", "true").lower() == "true"
    VNODES: int = int(os.getenv("VNODES", "150"))
    SHARD_NODES: int = int(os.getenv("SHARD_NODES", "3"))


settings = Settings()
