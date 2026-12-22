# VPN Insights for Nautobot 3.1

Native, read-only VPN tunnel dashboard and Visual Overview detail tab. No live gateway integration or secrets access. Tunnels, endpoint associations, protected prefixes, phase 1/2 policies and configuration are read from native Nautobot objects; recorded status is **not** live connectivity.

## Install

In your existing Nautobot Docker build context copy this entire `vpn-insights/` directory, then add to the Dockerfile (before the final unprivileged user):

```dockerfile
USER root
COPY vpn-insights /tmp/vpn-insights
RUN python -m pip install --no-deps /tmp/vpn-insights
USER nautobot
```

Append `"vpn_insights"` to your existing `PLUGINS` configuration. No plugin-specific settings or migrations. Rebuild the image, recreate web and worker containers from it and run `nautobot-server post_upgrade`. Verify with `python -c 'import vpn_insights; print(vpn_insights.__file__)'` inside a container. On a VM install with `pip install --no-deps ./vpn-insights` in the Nautobot environment, then configure the app as above.

Open **VPN → Insights Dashboard**, or `/plugins/vpn-insights/`. Select an edge to inspect the specific tunnel; the native VPN Tunnel also has a **Visual Overview** tab. Filter by status, VPN, tenant, encapsulation or search. The topology shows 24 tunnels per page; counts span all filtered visible inventory. Missing/restricted relations are intentionally unavailable. No external scripts/CDNs.

## Lab inventory

Sync the repository with Git Jobs. Run **VPN Lab → Import VPN lab from Git** with dry run enabled first, then disable dry run to persist. `data/vpn-lab.yaml` describes 24 fictitious IPsec tunnels (18 recorded up, 4 down, 2 maintenance), two simulated hubs, 12 sites, 14 gateways/endpoints and corresponding documentation-range networks, two VPN groups and two distinct sample profiles. There are no actual credentials or endpoint calls. Dedicated VPN-LAB tenant, namespace and status records avoid altering existing inventory. Repeat imports are idempotent when lab records are unchanged; conflicts abort atomically rather than overwriting them.

Status classification is case-normalized: Active/Up/Established plus VPN-LAB Up are "up"; Failed/Down plus VPN-LAB Down are "down"; Maintenance/Planned plus VPN-LAB Maintenance are "maintenance"; all other values are explicitly "other". Named VPN profile associations are presented separately, not implied inheritance. Prefixes and dynamic groups are displayed when visible; dynamic group contents are not expanded. No VPN termination/overlay view or real operational metrics are implied.

## Verification

CI exercises Nautobot 3.1.8 on PostgreSQL and MySQL, including read-only rendering, filtering, permissions, native detail tab, importer and Git loader.
