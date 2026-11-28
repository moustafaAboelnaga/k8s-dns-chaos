#!/usr/bin/env bash
# One-time machine setup for the demo. Needs: curl, tar, macOS 13+ on Apple Silicon. No sudo.
#   1. kubectl  -> ~/.local/bin/kubectl        (official release, SHA-256 verified)
#   2. Lima     -> ~/.local/lima + ~/.local/bin/limactl (official release, SHA-256 verified)
#   3. a Lima VM named "k3s" running k3s (Apple Virtualization framework, no Docker needed)
#   4. KUBECONFIG exported to ./kubeconfig
# Re-running is safe; finished steps are skipped.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p "$HOME/.local/bin"
export PATH="$HOME/.local/bin:$PATH"
TMP=$(mktemp -d)

if ! command -v kubectl >/dev/null; then
  KV=$(curl -sSL https://dl.k8s.io/release/stable.txt)
  echo ">> installing kubectl $KV"
  curl -sSL -o "$TMP/kubectl" "https://dl.k8s.io/release/$KV/bin/darwin/arm64/kubectl"
  curl -sSL -o "$TMP/kubectl.sha256" "https://dl.k8s.io/release/$KV/bin/darwin/arm64/kubectl.sha256"
  (cd "$TMP" && echo "$(cat kubectl.sha256)  kubectl" | shasum -a 256 -c -)
  install -m 755 "$TMP/kubectl" "$HOME/.local/bin/kubectl"
fi
echo ">> $(kubectl version --client | head -1)"

if ! command -v limactl >/dev/null; then
  LV=$(curl -sSL https://api.github.com/repos/lima-vm/lima/releases/latest | grep '"tag_name"' | sed -E 's/.*"v([^"]+)".*/\1/')
  echo ">> installing lima $LV"
  curl -sSL -o "$TMP/lima.tgz" "https://github.com/lima-vm/lima/releases/download/v$LV/lima-$LV-Darwin-arm64.tar.gz"
  curl -sSL -o "$TMP/SHA256SUMS" "https://github.com/lima-vm/lima/releases/download/v$LV/SHA256SUMS"
  (cd "$TMP" && grep "lima-$LV-Darwin-arm64.tar.gz" SHA256SUMS | sed 's/lima-.*/lima.tgz/' | shasum -a 256 -c -)
  mkdir -p "$HOME/.local/lima"
  tar -xzf "$TMP/lima.tgz" -C "$HOME/.local/lima"
  ln -sf "$HOME/.local/lima/bin/limactl" "$HOME/.local/bin/limactl"
fi
echo ">> $(limactl --version)"

if ! limactl list --format '{{.Name}} {{.Status}}' 2>/dev/null | grep -q '^k3s Running'; then
  if limactl list --format '{{.Name}}' 2>/dev/null | grep -q '^k3s$'; then
    echo ">> starting existing k3s VM"
    limactl start k3s
  else
    echo ">> creating k3s VM (downloads an Ubuntu image + k3s, 3-6 minutes)"
    limactl start --name=k3s --cpus=4 --memory=6 --tty=false template://k3s
  fi
fi

cp "$HOME/.lima/k3s/copied-from-guest/kubeconfig.yaml" ./kubeconfig
export KUBECONFIG="$PWD/kubeconfig"
echo ">> waiting for the node"
kubectl wait --for=condition=Ready node --all --timeout=180s
kubectl get nodes -o wide

# Every demo request is a new TCP connection plus a new UDP DNS flow; with the default 131072-entry
# conntrack table the VM starts dropping packets ("nf_conntrack: table full") at the demo's load.
echo ">> raising nf_conntrack_max in the VM"
limactl shell k3s -- sudo sh -c 'sysctl -w net.netfilter.nf_conntrack_max=1048576 >/dev/null && printf "net.netfilter.nf_conntrack_max = 1048576\n" > /etc/sysctl.d/99-dns-chaos-conntrack.conf'
echo
echo "Cluster is up. Next:"
echo "  export KUBECONFIG=$PWD/kubeconfig"
echo "  ./deploy.sh"
