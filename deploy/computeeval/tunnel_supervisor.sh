#!/bin/bash
# Keep a reverse tunnel (queue :55432, artifacts :59000) to one GPU pod alive.
# If the pod still holds the ports for a dead session ("remote port forwarding
# failed"), end the pod's idle tunnel sessions ("sshd: root", no command) first.
host=$1; port=$2
opts=(-p "$port" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)
while true; do
  out=$(ssh "${opts[@]}" -o ServerAliveInterval=10 -o ServerAliveCountMax=6 -o ExitOnForwardFailure=yes -N \
        -R 55432:127.0.0.1:55432 -R 59000:127.0.0.1:59000 "root@$host" 2>&1)
  echo "$(date -u +%FT%TZ) tunnel to $host:$port exited: ${out:-connection closed}"
  if [[ "$out" == *"remote port forwarding failed"* ]]; then
    ssh "${opts[@]}" "root@$host" 'for p in $(pgrep -f "^sshd: root$"); do kill $p; done' 2>/dev/null
    echo "$(date -u +%FT%TZ) cleared stale tunnel sessions on $host"
  fi
  sleep 3
done
