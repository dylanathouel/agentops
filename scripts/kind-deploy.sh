#!/usr/bin/env bash
# Build the image, deploy the Helm chart on a local kind cluster, and check it.
#
#   ./scripts/kind-deploy.sh            # create/reuse the cluster and deploy
#   ./scripts/kind-deploy.sh --delete   # delete the cluster
#
# Needs: docker, kind, kubectl, helm. API keys are read from .env (if present)
# into a Kubernetes Secret; they are never printed nor passed to Helm.
set -euo pipefail

CLUSTER="${CLUSTER:-agentops}"
NAMESPACE="${NAMESPACE:-agentops}"
RELEASE="${RELEASE:-agentops}"
LOCAL_PORT="${LOCAL_PORT:-18080}"
cd "$(dirname "$0")/.."

if [[ "${1:-}" == "--delete" ]]; then
  kind delete cluster --name "$CLUSTER"
  exit 0
fi

step() { printf '\n==> %s\n' "$*"; }

# A new tag for every build: with a fixed tag ("dev"), a redeploy would keep
# running the old image.
TAG="$(git rev-parse --short HEAD 2>/dev/null || echo local)-$(date +%s)"
IMAGE="agentops:$TAG"

step "kind cluster '$CLUSTER'"
if ! grep -qx "$CLUSTER" <<< "$(kind get clusters 2>/dev/null)"; then
  kind create cluster --name "$CLUSTER" --wait 120s
fi
kubectl config use-context "kind-$CLUSTER" >/dev/null

step "build image $IMAGE"
docker build -t "$IMAGE" .

step "load image into the cluster"
kind load docker-image "$IMAGE" --name "$CLUSTER"

step "namespace and API keys secret"
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
keys_file="$(mktemp)"
trap 'rm -f "$keys_file"' EXIT
chmod 600 "$keys_file"
# Only these keys: .env also holds local settings (e.g. a localhost DATABASE_URL)
# that must not reach the cluster.
if [[ -f .env ]]; then
  grep -E '^(ANTHROPIC_API_KEY|LANGFUSE_PUBLIC_KEY|LANGFUSE_SECRET_KEY)=.+' .env > "$keys_file" || true
fi
echo "keys found in .env: $(cut -d= -f1 "$keys_file" | tr '\n' ' ')"
kubectl -n "$NAMESPACE" create secret generic agentops-api-keys \
  --from-env-file="$keys_file" --dry-run=client -o yaml | kubectl apply -f -

step "helm upgrade --install"
helm upgrade --install "$RELEASE" deploy/helm/agentops \
  --namespace "$NAMESPACE" \
  --set image.repository=agentops \
  --set image.tag="$TAG" \
  --set image.pullPolicy=Never \
  --set secrets.existingSecret=agentops-api-keys \
  --wait --timeout 5m

step "rollout status"
for deployment in api mcp; do
  kubectl -n "$NAMESPACE" rollout status "deployment/$RELEASE-$deployment" --timeout 120s
done
kubectl -n "$NAMESPACE" wait --for=condition=complete "job/$RELEASE-migrate" --timeout 120s
kubectl -n "$NAMESPACE" get pods -o wide

step "smoke test through a port-forward"
kubectl -n "$NAMESPACE" port-forward "svc/$RELEASE-api" "$LOCAL_PORT:8080" >/dev/null 2>&1 &
pf_pid=$!
trap 'rm -f "$keys_file"; kill $pf_pid 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do
  curl -sf "localhost:$LOCAL_PORT/healthz" >/dev/null && break
  sleep 1
done
echo "GET /healthz -> $(curl -s "localhost:$LOCAL_PORT/healthz")"
echo "GET /readyz  -> $(curl -s -w ' (HTTP %{http_code})' "localhost:$LOCAL_PORT/readyz")"
curl -sf "localhost:$LOCAL_PORT/readyz" >/dev/null

step "done"
echo "kubectl -n $NAMESPACE port-forward svc/$RELEASE-api $LOCAL_PORT:8080  # then use the API"
