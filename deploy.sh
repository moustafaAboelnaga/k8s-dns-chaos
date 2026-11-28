#!/usr/bin/env bash
# Deploy (or re-deploy) the demo app into the current cluster. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"
[ -f kubeconfig ] && export KUBECONFIG="${KUBECONFIG:-$PWD/kubeconfig}"

KUBE_DNS_IP=$(kubectl -n kube-system get svc kube-dns -o jsonpath='{.spec.clusterIP}')
CHAOS_DNS_IP="${CHAOS_DNS_IP:-${KUBE_DNS_IP%.*}.53}"
echo ">> kube-dns $KUBE_DNS_IP   dnschaos will take $CHAOS_DNS_IP"

render() { sed -e "s/__KUBE_DNS_IP__/$KUBE_DNS_IP/g" -e "s/__CHAOS_DNS_IP__/$CHAOS_DNS_IP/g" "$@"; }

mkdir -p rendered
kubectl apply -f k8s/00-namespace.yaml
kubectl -n shop create configmap app-code --from-file=app/ --dry-run=client -o yaml | kubectl apply -f -

render k8s/10-dnschaos.yaml > rendered/10-dnschaos.yaml
render k8s/20-backends.yaml > rendered/20-backends.yaml
render k8s/40-loadgen.yaml  > rendered/40-loadgen.yaml

# name:mode:extra resolver options (indented to sit under dnsConfig.options)
variants=(
  "naive:naive:"
  "pooled:pooled:"
  "cached:cached:"
  "resilient:resilient:          - name: timeout\n            value: \"1\"\n          - name: attempts\n            value: \"1\""
  "strict:strict:"
)
for v in "${variants[@]}"; do
  name=${v%%:*}; rest=${v#*:}; mode=${rest%%:*}; opts=${rest#*:}
  render k8s/30-frontend.tmpl.yaml \
    | sed -e "s/__NAME__/$name/g" -e "s/__MODE__/$mode/g" \
    | awk -v opts="$opts" '{ if ($0 == "__DNS_OPTIONS__") { if (opts != "") { gsub(/\\n/, "\n", opts); print opts } } else print }' \
    > "rendered/30-frontend-$name.yaml"
done

kubectl apply -f rendered/10-dnschaos.yaml
kubectl -n shop rollout status deploy/dnschaos --timeout=180s
kubectl apply -f rendered/20-backends.yaml
for f in rendered/30-frontend-*.yaml; do kubectl apply -f "$f"; done
kubectl apply -f rendered/40-loadgen.yaml

# restart everything that mounts the code so a changed ConfigMap is picked up
kubectl -n shop rollout restart deploy 2>/dev/null || true
for d in catalog cart frontend-naive frontend-pooled frontend-cached frontend-resilient frontend-strict loadgen; do
  kubectl -n shop rollout status deploy/$d --timeout=180s
done
echo
kubectl -n shop get pods -o wide
echo
echo "Ready. Open the dashboard with:   ./dashboard.sh"
