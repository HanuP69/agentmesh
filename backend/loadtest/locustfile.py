"""Load test for AgentMesh. Hits /query, /status, and /health with per-user X-User-Id isolation."""
import random
import uuid

from locust import HttpUser, between, task

QUERIES = [
    "how tall is the eiffel tower",
    "compare revenue numbers in the table",
    "what does the architecture diagram show",
    "fastest animal on land",
    "explain consistent hashing",
]


class AgentMeshUser(HttpUser):
    wait_time = between(0.5, 2.0)

    def on_start(self):
        self.client.verify = False
        self.headers = {"X-User-Id": f"user-{uuid.uuid4()}"}

    @task(6)
    def query(self):
        self.client.post(
            "/query",
            json={"query": random.choice(QUERIES), "top_k": 5, "urgency": 1.0},
            headers=self.headers,
            name="/query",
        )

    @task(2)
    def status(self):
        self.client.get("/status", headers=self.headers, name="/status")

    @task(1)
    def health(self):
        self.client.get("/health", headers=self.headers, name="/health")
