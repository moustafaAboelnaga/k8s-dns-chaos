# DNS chaos demo — "What Happens When DNS Stops Working?"

A small shop app on Kubernetes, five frontend variants with different DNS/connection strategies,
and `dnschaos`, a 150-line DNS fault-injection proxy that sits in the pods' resolver path.

```
loadgen ──▶ frontend-{naive,pooled,cached,resilient,strict} ──▶ catalog, cart
                        │ resolv.conf nameserver 10.43.0.53
                        ▼
                    dnschaos ──▶ CoreDNS (kube-dns 10.43.0.10)
```

Everything runs from public `python:3.12-slim` images with the code mounted from a ConfigMap,
so no image build and no container registry is needed.

## Requirements

macOS on Apple Silicon, `curl`, `tar`. No Docker, no Homebrew, no sudo.
`setup.sh` installs `kubectl` and Lima into `~/.local` and starts a k3s VM (about 6 GB RAM while running).

## Quick start

```bash
cd k8s-dns-chaos
./setup.sh                       # installs kubectl + lima, boots a k3s VM, writes ./kubeconfig (3-6 min first time)
export KUBECONFIG=$PWD/kubeconfig
./deploy.sh                      # namespace shop: dnschaos, catalog, cart, 5 frontends, loadgen
./dashboard.sh                   # live scoreboard (Ctrl-C to leave; load keeps running)
```

In a second terminal: `kubectl -n shop get pods -w`.

## Experiments

| Script | What it does | Reset |
|---|---|---|
| `scenarios/01-coredns-gone.sh` | scales the real CoreDNS to 0 | `scenarios/05-reset.sh` |
| `scenarios/04-restart-backend.sh` | rolls the catalog deployment (run it while CoreDNS is at 0) | — |
| `scenarios/02-slow-dns.sh [ms]` | dnschaos delays every answer (default 2000 ms) | `scenarios/05-reset.sh` |
| `scenarios/03-flaky-dns.sh [frac]` | dnschaos drops a fraction of queries (default 0.3) | `scenarios/05-reset.sh` |
| `scenarios/show-resolv-conf.sh` | prints a frontend pod's resolv.conf | |
| `scenarios/show-ndots.sh` | resolves one service three ways and shows the queries CoreDNS received | |

`./chaos` is the raw control: `./chaos status | delay 2000 | drop 0.3 | rcode servfail | coredns 0 | names | reset`.

## Files

```
app/        backend.py frontend.py dnschaos.py loadgen.py dashboard.py   (stdlib only)
k8s/        manifests; __CHAOS_DNS_IP__ / __KUBE_DNS_IP__ are filled in by deploy.sh
rendered/   the manifests as actually applied (show these on screen if asked)
scenarios/  one script per experiment, hypothesis in the header comment
```

## Variants

| MODE | strategy |
|---|---|
| naive | resolve + new TCP connection per call, no retry, resolver defaults (timeout 5 s, 2 attempts) |
| pooled | one keep-alive connection per backend; DNS only on (re)connect |
| cached | app-level cache of the IP, TTL 30 s, stale-if-error |
| resilient | naive + 3 retries with backoff; pod dnsConfig `timeout:1 attempts:1` |
| strict | naive; readiness probe `/ready` fails when the backend name does not resolve |

## Pause / resume (between rehearsal and recording)

```bash
limactl stop k3s                # park the VM (frees ~6 GB RAM); the cluster and the app survive
limactl start k3s               # bring it back, then ./chaos reset and ./dashboard.sh
```

If pods look stuck after a resume, `./deploy.sh` is idempotent and restarts everything.

## Tear down

```bash
kubectl delete ns shop          # just the app
limactl delete k3s              # remove the VM entirely
```
