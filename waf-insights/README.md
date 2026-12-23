# WAF Insights for Nautobot 3.x

Vendor-neutral, read-only inventory of WAF gateways, instances, protection profiles,
application endpoints, certificates, and declared upstream routes. Initial lab
source: BunkerWeb. No requests to BunkerWeb, BIG-IP, or Kubernetes, no traffic
simulation, private keys, credentials, or monitoring agents.

## Install

Copy this complete directory into your Nautobot Docker build context and add the
following to the Dockerfile (as root for the local wheel build):

```dockerfile
USER root
COPY waf-insights /tmp/waf-insights
RUN python -m pip install --no-deps /tmp/waf-insights
USER nautobot
```

Append `"waf_insights"` to the existing `PLUGINS` list in
`nautobot_config.py`. No `PLUGINS_CONFIG` is needed.

Rebuild and recreate the Nautobot web and worker containers from the same
image. Run the normal upgrade/migration procedure for your deployment once.
Do not reset or delete database volumes. Example in the existing compose lab:

```sh
cd /home/anton/nautobot-docker-compose
invoke build
invoke up
docker exec nautobot-docker-compose-nautobot-1 nautobot-server post_upgrade
```

Re-sync the Git repository, then run **WAF Lab → Import WAF lab from Git**.
Dry run defaults to on; disable it to persist. Re-running unchanged data is
idempotent; collisions with edited existing inventory are rejected atomically.
Open **WAF → Insights Dashboard**, or `/plugins/waf-insights/`.

## What is included

- 4 gateways, 10 instances (7 healthy, 2 degraded, 1 down)
- 20 endpoints (11 blocking, 3 detection-only, 5 disabled, 1 unknown)
- 6 policy profiles and 22 routes, with fictitious CRS settings, exceptions,
  TLS metadata, recorded configuration drift and public/internal exposure
- Fleet and application filters, expiry risk, protection summary, route graph
  and a coverage table of visible Kubernetes Ingress declarations.

The timestamps are fixed lab snapshot times, not device health checks. Certificate
expiry is calculated from today's date. A missing policy or unresolved mapping
is unknown, not evidence that a service has no WAF. The coverage table covers
the first 100 visible Ingress objects and is not a reachability assessment.

## Cross-app links (optional)

Import **Load Balancer Lab** and **Kubernetes Lab** separately if you have not
already done so. The WAF import never creates or modifies their records.
The WAF app installs independently of both optional dashboard apps.

Example: select **shop.lab.example** on **WAF-LAB-edge-prod**.
The declared topology links to **LB-LAB-shop-https**, then to the WAF application,
the `K8S-LAB-prod/apps/shop` Ingress, and its exact `/` and `/api`
Service backends. The selector-matched Pods are candidates, not EndpointSlice
or packet observations. The same hostname appears in the test cluster with
detection-only policy; cluster, namespace, Ingress, host, path, backend and port
must all match, so the two clusters are not conflated.

Update the existing **lb-insights** and **k8s-insights** installed packages from
this same revision if you want the reverse links from LB Visual Overview and
Kubernetes Ingress inventory; they work when waf_insights is enabled and do
not hard-depend on it. If other apps are absent, permissions hide an object, or
an explicit reference cannot uniquely resolve, no link is shown. Object
permissions are applied to related records and Kubernetes ancestors separately.

## Future live source

A collector should read the BunkerWeb management API with a scoped read account:
`GET /instances`, `GET /services`, `GET /services/{service}?full=true`.
See [BunkerWeb API](https://docs.bunkerweb.io/latest/api/). Allowlist only required
nonsecret configuration fields; never persist the full unfiltered response,
auth credentials or TLS private keys. Normalize source identities, record
snapshot timestamps, and distinguish observed from desired state. Keep
time-series metrics and individual web/security logs in Grafana/SIEM, not
Nautobot. Kubernetes access can use a separate read-only service account.
