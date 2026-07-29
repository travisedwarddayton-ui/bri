#!/usr/bin/env python3
"""Point bri.realtimedata.ai at the local app on 127.0.0.1:8500.

Follows the as-built pattern for this box: ONE named tunnel
(2861720e-…, run by cloudflared-apostles.service) serves several hostnames, and
its ingress lives on the Cloudflare side (token/dashboard-managed), so adding a
subdomain means (1) inserting an ingress rule before the 404 catch-all and
(2) creating a PROXIED CNAME to <tunnel>.cfargotunnel.com.

Idempotent: re-running changes nothing once both are in place.
Never prints the API token.
"""
import json
import os
import sys
import urllib.request

ACCOUNT = "f58e8c0af21fb89dd77a5f22ac1c51e3"
ZONE = "90811afaa28227d3b39bac04fdf5252e"
TUNNEL = "2861720e-ca64-4cb8-8d2e-c67d5e9a4c5b"
HOSTNAME = "bri.realtimedata.ai"
SERVICE = "http://localhost:8500"
API = "https://api.cloudflare.com/client/v4"


def _token() -> str:
    path = os.path.expanduser("~/.config/cloudflare/apostles.env")
    for line in open(path):
        k, _, v = line.strip().partition("=")
        if k == "CLOUDFLARE_API_TOKEN":
            return v.strip().strip('"').strip("'")
    sys.exit("no CLOUDFLARE_API_TOKEN in ~/.config/cloudflare/apostles.env")


TOKEN = _token()


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{API}{path}", data=data, method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return json.load(e)


# ── 1. ingress rule ──────────────────────────────────────────────────────────
cur = call("GET", f"/accounts/{ACCOUNT}/cfd_tunnel/{TUNNEL}/configurations")
if not cur.get("success"):
    sys.exit(f"cannot read tunnel config: {cur.get('errors')}")

cfg = (cur.get("result") or {}).get("config") or {}
ingress = list(cfg.get("ingress") or [])
existing = [r for r in ingress if r.get("hostname") == HOSTNAME]

if existing and existing[0].get("service") == SERVICE:
    print(f"ingress   OK (already {HOSTNAME} -> {SERVICE})")
else:
    ingress = [r for r in ingress if r.get("hostname") != HOSTNAME]
    catch_all = [r for r in ingress if not r.get("hostname")]
    routed = [r for r in ingress if r.get("hostname")]
    cfg["ingress"] = routed + [{"hostname": HOSTNAME, "service": SERVICE}] + catch_all
    res = call("PUT", f"/accounts/{ACCOUNT}/cfd_tunnel/{TUNNEL}/configurations",
               {"config": cfg})
    if not res.get("success"):
        sys.exit(f"ingress PUT failed: {res.get('errors')}")
    print(f"ingress   ADDED {HOSTNAME} -> {SERVICE}")

# ── 2. proxied CNAME ─────────────────────────────────────────────────────────
target = f"{TUNNEL}.cfargotunnel.com"
recs = call("GET", f"/zones/{ZONE}/dns_records?name={HOSTNAME}")
if not recs.get("success"):
    sys.exit(f"cannot read DNS: {recs.get('errors')}")
rows = recs.get("result") or []

if rows and rows[0]["type"] == "CNAME" and rows[0]["content"] == target and rows[0]["proxied"]:
    print(f"dns       OK (already CNAME {HOSTNAME} -> {target}, proxied)")
elif rows:
    res = call("PUT", f"/zones/{ZONE}/dns_records/{rows[0]['id']}",
               {"type": "CNAME", "name": HOSTNAME, "content": target,
                "proxied": True, "ttl": 1})
    print("dns       UPDATED" if res.get("success") else f"dns PUT failed: {res.get('errors')}")
else:
    res = call("POST", f"/zones/{ZONE}/dns_records",
               {"type": "CNAME", "name": HOSTNAME, "content": target,
                "proxied": True, "ttl": 1,
                "comment": "bri webapp via shared named tunnel -> 127.0.0.1:8500"})
    print("dns       CREATED" if res.get("success") else f"dns POST failed: {res.get('errors')}")

# ── 3. show the resulting routing table ──────────────────────────────────────
final = call("GET", f"/accounts/{ACCOUNT}/cfd_tunnel/{TUNNEL}/configurations")
print("\ntunnel now serves:")
for r in ((final.get("result") or {}).get("config") or {}).get("ingress", []):
    print(f"  {r.get('hostname') or '(catch-all)':32s} -> {r.get('service')}")
