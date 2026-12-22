# Load Balancer Insights

Version 0.1.0 · native, read-only Nautobot App for Nautobot 3.1+

Dashboard implementation of the LB-LAB design. It reads Nautobot's existing
`VirtualServer`, `LoadBalancerPool`, `LoadBalancerPoolMember`,
`HealthCheckMonitor`, `CertificateProfile`, IPAM, DCIM, Cloud and Tenancy
objects. **No new database models, network calls, BIG-IP credentials, telemetry
collection or configuration deployment.** Its state is inventory, not live
operational state.

## Installation

This app is installed in the Nautobot Python environment, separately from
Git Jobs sync. For your existing Docker/image build, copy the new directory
from the repository into the build context and add:

```dockerfile
COPY lb-insights /tmp/lb-insights
RUN python -m pip install --no-deps /tmp/lb-insights
```

Append (do not replace your existing plugins) in `nautobot_config.py`:

```python
PLUGINS = [
    # existing enabled apps...
    "lb_insights",
]
```

There is no app-specific PLUGINS_CONFIG or secret. Rebuild and deploy the
same image to Nautobot web/API and workers using your normal deployment
process. Run `nautobot-server post_upgrade` on the upgraded instance
to collect static files and initialize the app. No app model migrations
are needed. For a virtual environment use `pip install ./lb-insights`
inside that environment.

The app appears at **Load Balancers → Insights Dashboard**, or
`/plugins/lb-insights/` (add any configured Nautobot URL prefix).
Individual native Virtual Server objects gain a **Visual Overview** tab.
The dashboard includes a link back to the native list.

If you haven't imported example data, see
[LB-LAB Git import](../jobs/load-balancer-lab.md). The dashboard also works
with already existing live *inventory* objects from any namespace or tenant.

## Functionality

- Fleet KPIs: visible virtual servers (enabled/disabled), distinct pools,
  distinct pool members (recorded status), distinct certificate profiles
  and expiry warnings. A pool shared by several VIPs is counted only once.
- Search by name, DNS, exact IP or VIP:port, and visible pool name. Filter
  by enabled state, protocol, tenant, HA group and certificate due/expired.
  Server-side filtering and 25 virtual servers per page. Clicking a row
  selects a graphical service overview.
- Visual traffic chain: VIP/listener → TLS offload and SNAT → named pool,
  algorithm, member cards with recorded statuses. Expand a member card for
  effective monitor (member override before pool default), backend IP,
  port, SSL setting and visible certificates.
- Certificate metadata: client/server/mTLS, associated VIP/member, expiration,
  days remaining, expired/due within 30 days/unknown, and cipher (if defined).
  No private key or certificate file paths displayed.
- Pool/member monitor configuration, HA assignment/visible devices and
  priorities, tenant, last Nautobot object update, other visible VIPs sharing
  the pool, and direct links back to native detail pages.
- Scoped responsive CSS and native HTML details controls, with no external
  JavaScript, fonts or CDN dependencies.

This is inventory visualization, not an actual load balancer connection:
there are no live health/traffic/connection values, and the last update
timestamp is the Nautobot object's last update, not a Big-IP sync timestamp.
The monitored settings are configuration only.

### Permissions and scale

The menu and views require `view_virtualserver`. Each related model is
queried with Nautobot's `restrict(user, "view")`, including pool, members,
VIP addresses/prefixes, certificates, monitors, tenants and HA objects.
Grant relevant native View Object Permissions to the user/groups for the
data they may see. The app does not grant any additional permissions.
A restricted or missing relation is shown as unavailable; counts include
only visible objects. Searching/filtering cannot match inaccessible related
object data. No write permission or external credentials required.

Fleet counts operate on filtered querysets, not on all objects in Python.
Rows are paginated; only the selected listener has the full topology
loaded. The detail view shows up to 200 visible members, 100 certificates
and 30 other listeners, with counts and links to native objects for the
rest; this avoids unbounded page size.

### Future observed state integration

A later, separate read-only collector could ingest actual F5 state
(availability, enabled/disabled, sessions, monitor results, observed
configuration and collection timestamp) without changing the existing
desired-state inventory. Keep observed state and its age separate from
the configured status shown today. Do not fetch keys/cert contents or
make management-plane changes as part of this app.

## Tests

The existing CI matrix runs the app integration tests on Nautobot 3.1.8
with PostgreSQL 16 and MySQL 8.4 alongside the other lab tests. Tests import
the existing LB-LAB data into a disposable database and exercise the real
native list/detail routes, search, shared-pool and certificate counts, RBAC
and expiry state, and member-specific monitor precedence.

Example from the repository root in an isolated CI environment (never
use production database credentials):

```bash
PYTHONPATH="$PWD" nautobot-server --config="$PWD/approvals/ci/nautobot_config.py" \
  test lb_insights.tests --noinput --verbosity=2
```

Official references: [Native load balancer models](https://docs.nautobot.com/projects/core/en/stable/user-guide/core-data-model/load-balancers/)
and [object detail extensions](https://docs.nautobot.com/projects/core/en/latest/development/apps/api/ui-extensions/object-views/).
