#!/usr/bin/env bash
# Start / stop the Breakwater GPU worker inside the pod.
#   pod_worker.sh start CONCURRENCY    pod_worker.sh stop    pod_worker.sh status
# The queue (Postgres) and artifact store (MinIO) are the orchestrating
# machine's, reached through the SSH reverse tunnel on 127.0.0.1:55432/59000.
set -euo pipefail
. /etc/bw-ce-env.sh
# BW_WORKER_NAME: a second worker on the same pod (e.g. "san" for pool ce-gpu-san)
NAME=${BW_WORKER_NAME:-}
PIDF=/var/run/bw-worker${NAME:+-$NAME}.pid
LOG=/var/log/bw-worker${NAME:+-$NAME}.log
case "${1:-status}" in
  start)
    if [ -f $PIDF ] && kill -0 "$(cat $PIDF)" 2>/dev/null; then echo "worker already running ($(cat $PIDF))"; exit 0; fi
    export BW_DSN=postgresql://breakwater:breakwater@127.0.0.1:55432/breakwater
    export BW_ARTIFACTS=s3://breakwater-artifacts BW_S3_ENDPOINT=http://127.0.0.1:59000
    export BW_S3_KEY=breakwater BW_S3_SECRET=breakwater123
    export BW_POOL=${BW_POOL:-ce-gpu} BW_EXECUTOR=subprocess BW_METRICS_PORT=-1
    # grader trials run minutes, over an SSH tunnel: long leases, slow heartbeats
    export BW_LEASE_SECONDS=120 BW_HEARTBEAT_SECONDS=10
    export BW_CE_GRADER_PYTHON=/opt/grader-venv/bin/python
    cd /tmp
    nohup /opt/bw-venv/bin/python -m breakwater.core.worker --id "runpod-${RUNPOD_POD_ID:-gpu}${NAME:+-$NAME}" \
        --concurrency "${2:-6}" </dev/null >>$LOG 2>&1 &
    echo $! > $PIDF; sleep 3; tail -3 $LOG ;;
  stop)
    if [ -f $PIDF ]; then kill -TERM "$(cat $PIDF)" 2>/dev/null || true; sleep 8; rm -f $PIDF; fi
    # graders' subtrees that changed process group (compute-sanitizer) outlive a
    # SIGKILLed grader: kill every sanitizer/test process no live grader owns
    for pid in $(pgrep -f "^/usr/local/cuda.*compute-sanitizer") $(pgrep -x test.out) $(pgrep -x bench.out); do
      p=$pid; owned=0
      for i in 1 2 3 4 5 6 7 8; do
        p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d " ")
        { [ -z "$p" ] || [ "$p" = 1 ] || [ "$p" = 0 ]; } && break
        ps -o args= -p "$p" | grep -q "computeeval/grade.py" && { owned=1; break; }
      done
      [ $owned = 0 ] && { pkill -9 -P "$pid" 2>/dev/null; kill -9 "$pid" 2>/dev/null; }
    done
    tail -3 $LOG 2>/dev/null || true ;;
  status)
    if [ -f $PIDF ] && kill -0 "$(cat $PIDF)" 2>/dev/null; then echo "running $(cat $PIDF)"; else echo stopped; fi
    tail -5 $LOG 2>/dev/null || true ;;
esac
