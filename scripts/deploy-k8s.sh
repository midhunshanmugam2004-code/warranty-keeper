#!/usr/bin/env bash
set -euo pipefail

# Deploy Warranty Keeper onto local Minikube using Helm.
# Keeps your Docker Compose app untouched; forwards K8s web on port 8080 when testing.
# Usage: bash scripts/deploy-k8s.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
NAMESPACE="${NAMESPACE:-warranty-keeper}"
RELEASE="${RELEASE:-warranty-keeper}"
SECRET_NAME="${RELEASE}-secrets"
MONGO_HOST="${RELEASE}-mongodb"

for cmd in docker kubectl minikube helm; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "ERROR: '$cmd' is not installed." >&2
    if [ "$cmd" = "helm" ]; then
      echo "Install Helm with:" >&2
      echo "  curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash" >&2
    fi
    exit 1
  fi
done

cd "$PROJECT_DIR"

if [ ! -f .env ]; then
  echo "ERROR: .env not found in $PROJECT_DIR" >&2
  exit 1
fi

echo "1/5 Ensuring Minikube cluster is running..."
if ! minikube status >/dev/null 2>&1; then
  minikube start --driver=docker
fi

echo "2/5 Building warranty-keeper:local and loading into Minikube..."
docker build -t warranty-keeper:local .
minikube image load warranty-keeper:local

echo "3/5 Creating/updating Kubernetes Secret '$SECRET_NAME' from .env..."
kubectl create namespace "$NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -

python3 - "$PROJECT_DIR/.env" "$MONGO_HOST" "$NAMESPACE" "$SECRET_NAME" <<'PY'
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote_plus

env_path, mongo_host, namespace, secret_name = sys.argv[1:5]
vals = {}
for line in Path(env_path).read_text(encoding="utf-8").splitlines():
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        continue
    k, v = stripped.split("=", 1)
    vals[k.strip()] = v.strip()

mongo_user = vals.get("MONGO_ROOT_USER", "warranty_admin")
mongo_pass = vals.get("MONGO_ROOT_PASSWORD", "")
mongo_db = vals.get("MONGO_DB_NAME", "warranty_keeper")
k8s_mongo_uri = f"mongodb://{quote_plus(mongo_user)}:{quote_plus(mongo_pass)}@{mongo_host}:27017/{mongo_db}?authSource=admin"

cmd = [
    "kubectl", "create", "secret", "generic", secret_name,
    "-n", namespace,
    f"--from-literal=SECRET_KEY={vals.get('SECRET_KEY', '')}",
    f"--from-literal=MONGO_ROOT_USER={mongo_user}",
    f"--from-literal=MONGO_ROOT_PASSWORD={mongo_pass}",
    f"--from-literal=MONGO_URI={k8s_mongo_uri}",
    f"--from-literal=SMTP_USER={vals.get('SMTP_USER', '')}",
    f"--from-literal=SMTP_APP_PASSWORD={vals.get('SMTP_APP_PASSWORD', '')}",
    "--dry-run=client", "-o", "yaml",
]
manifest = subprocess.check_output(cmd)
subprocess.run(["kubectl", "apply", "-f", "-"], input=manifest, check=True)
PY

echo "4/5 Deploying Helm chart './helm/warranty-keeper'..."
helm upgrade --install "$RELEASE" ./helm/warranty-keeper \
  --namespace "$NAMESPACE" \
  --set existingSecret="$SECRET_NAME" \
  --set image.pullPolicy=Never

echo "5/5 Waiting for workloads to become ready..."
kubectl rollout status "statefulset/${RELEASE}-mongodb" -n "$NAMESPACE" --timeout=180s
kubectl rollout status "deployment/${RELEASE}-web" -n "$NAMESPACE" --timeout=120s
kubectl rollout status "deployment/${RELEASE}-worker" -n "$NAMESPACE" --timeout=120s

echo ""
echo "Deployment complete!"
kubectl get pods,svc,pvc -n "$NAMESPACE"
echo ""
echo "Access it locally with:"
echo "  kubectl port-forward -n $NAMESPACE svc/${RELEASE}-web 8080:8000"
echo "Then open http://127.0.0.1:8080 and check http://127.0.0.1:8080/health"
