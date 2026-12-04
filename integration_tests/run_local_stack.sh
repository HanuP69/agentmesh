#!/bin/bash
set -x
ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR" || exit 1
mkdir -p /tmp/agentmesh-run/logs

pkill -9 -f uvicorn 2>/dev/null
pkill -9 -f hung_agent 2>/dev/null
sleep 1

redis-cli ping >/dev/null 2>&1 || redis-server --daemonize yes --port 6379 --save "" --appendonly no
sleep 1
redis-cli flushall >/dev/null

cd "$ROOT_DIR/services/modality-agent"
MODALITY=text VECTOR_BACKEND=memory USE_REDIS=true REDIS_URL=redis://127.0.0.1:6379/0 \
  setsid nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8101 > /tmp/agentmesh-run/logs/text-agent.log 2>&1 < /dev/null &
MODALITY=table VECTOR_BACKEND=memory USE_REDIS=true REDIS_URL=redis://127.0.0.1:6379/0 \
  setsid nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8102 > /tmp/agentmesh-run/logs/table-agent.log 2>&1 < /dev/null &
MODALITY=image VECTOR_BACKEND=memory USE_REDIS=true REDIS_URL=redis://127.0.0.1:6379/0 \
  setsid nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8103 > /tmp/agentmesh-run/logs/image-agent.log 2>&1 < /dev/null &

cd "$ROOT_DIR/services/synthesizer-service"
USE_REDIS=true REDIS_URL=redis://127.0.0.1:6379/0 LLM_PROVIDER=none \
  setsid nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8104 > /tmp/agentmesh-run/logs/synthesizer.log 2>&1 < /dev/null &

sleep 5

cd "$ROOT_DIR/services/supervisor-service"
TEXT_AGENT_URL=http://127.0.0.1:8101 TABLE_AGENT_URL=http://127.0.0.1:8102 IMAGE_AGENT_URL=http://127.0.0.1:8103 \
  SYNTHESIZER_URL=http://127.0.0.1:8104 REDIS_URL=redis://127.0.0.1:6379/0 USE_REDIS=true \
  setsid nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8010 > /tmp/agentmesh-run/logs/supervisor.log 2>&1 < /dev/null &

cd "$ROOT_DIR/services/api-gateway"
SUPERVISOR_URL=http://127.0.0.1:8010 INGESTION_URL=http://127.0.0.1:8106 \
  REDIS_URL=redis://127.0.0.1:6379/0 USE_REDIS=true \
  setsid nohup python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 > /tmp/agentmesh-run/logs/gateway.log 2>&1 < /dev/null &

sleep 3
set +x
echo "=== health checks ==="
for p in 8101 8102 8103 8104 8010 8000; do
  echo -n "port $p: "
  curl -s -m 3 http://127.0.0.1:$p/health || echo "(no response)"
  echo
done
