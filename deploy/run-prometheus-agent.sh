#!/usr/bin/env bash
set -euo pipefail

deploy_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
image=docker.io/prom/prometheus@sha256:89c1a644817e9ad70fa2af76c84898e327c1de7063735f962e8313b1e28672c3
config="$deploy_dir/prometheus-agent.yaml"
secret_args=()

if podman secret exists newrelic-ingest-license; then
    secret_args=(--secret newrelic-ingest-license,uid=65534,gid=65534,mode=0400)
else
    state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/hockeyplanner"
    mkdir -p -- "$state_dir"
    config="$state_dir/prometheus-scrape-only.yaml"
    sed '/^remote_write:/,$d' "$deploy_dir/prometheus-agent.yaml" > "$config"
    printf '%s\n' 'New Relic key unavailable. Starting in scrape-only mode.' >&2
fi

podman run --rm --entrypoint /bin/promtool \
    -v "$config:/etc/prometheus/prometheus.yml:ro" \
    "$image" check config --syntax-only /etc/prometheus/prometheus.yml

podman run --detach --replace --name hockeyplanner-prometheus-agent \
    --restart unless-stopped --network host --cap-drop=all \
    --security-opt no-new-privileges "${secret_args[@]}" \
    -v "$config:/etc/prometheus/prometheus.yml:ro" \
    -v hockeyplanner-prometheus-wal:/prometheus:U \
    "$image" --agent --config.file=/etc/prometheus/prometheus.yml \
    --storage.agent.path=/prometheus --web.listen-address=127.0.0.1:9095
