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

## Things that bit during rehearsal (and are now handled)

- **conntrack table full.** Each request opens a new TCP connection and a new UDP DNS flow, and entries live up to 120 s. The VM's default `nf_conntrack_max` (131072) filled up and the kernel started dropping packets at random, which looked exactly like flaky DNS. `setup.sh` now raises it to 1048576; the load generator also sends ~35 req/s per variant instead of 75.
- **No ICMP reject for a Service without endpoints.** In this k3s, UDP to the kube-dns ClusterIP is silently dropped when CoreDNS has no pods, so "CoreDNS gone" looks like 100% packet loss (10 s per lookup), not a fast error. Other kube-proxy setups reject instead.
- **glibc stops the search list on a timeout.** One lost response for `catalog.shop.svc.cluster.local` makes glibc skip the remaining search domains and query the bare name `catalog.`, which CoreDNS forwards upstream. One lost packet becomes a ~20 s stall.
- **Python as PID 1 ignores SIGTERM.** Without a handler, rolled pods keep serving for the whole grace period and keep-alive clients never notice the rollout.
- **Nagle + delayed ACK.** A backend that writes headers and body separately gives keep-alive clients a ~100 ms floor. `disable_nagle_algorithm = True` fixes it.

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
