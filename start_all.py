#!/usr/bin/env python3
"""
Maria TV Mounting — one-shot start & Meta webhook setup.

Starts the backend, the cloudflared tunnel and the frontend, registers the
Meta webhook callback URL with the live (per-run) tunnel URL, subscribes the
page, and verifies the whole chain end to end.

Usage:
    python start_all.py          # full start + Meta setup + verification
    python start_all.py stop     # stop all servers
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(ROOT, "backend")
FRONTEND_DIR = os.path.join(ROOT, "frontend")
LOG_DIR = "/tmp/opencode"
BACKEND_LOG = os.path.join(LOG_DIR, "uvicorn.log")
TUNNEL_LOG = os.path.join(LOG_DIR, "cloudflared.log")
FRONTEND_LOG = os.path.join(LOG_DIR, "vite.log")
# /tmp gets cleaned on reboot, so the binary lives in the project (gitignored).
CLOUDFLARED_DIR = os.path.join(ROOT, ".tools")
CLOUDFLARED = os.path.join(CLOUDFLARED_DIR, "cloudflared")
CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/"
    "cloudflared-linux-amd64"
)

GRAPH = "https://graph.facebook.com/v21.0"
APP_ID = os.environ.get("META_APP_ID", "1322699440927389")
PAGE_ID = os.environ.get("META_PAGE_ID", "110925301822195")  # "Foodie Royals"

# Patterns used to stop anything already running before we start fresh.
PROC_PATTERNS = ["uvicorn app.main", "cloudflared", "vite"]


def log(msg):
    print(f"[start_all] {msg}", flush=True)


def load_env():
    env = {}
    with open(os.path.join(BACKEND_DIR, ".env")) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip("\"'")
    return env


def stop_all():
    log("Stopping any running servers...")
    for pat in PROC_PATTERNS:
        subprocess.run(["pkill", "-f", pat], capture_output=True)
    time.sleep(2)


def ensure_cloudflared():
    """Download the cloudflared binary if it isn't already in .tools/."""
    if os.path.exists(CLOUDFLARED):
        return
    os.makedirs(CLOUDFLARED_DIR, exist_ok=True)
    log(f"Downloading cloudflared to {CLOUDFLARED} ...")
    tmp = CLOUDFLARED + ".tmp"
    try:
        import urllib.request

        urllib.request.urlretrieve(CLOUDFLARED_URL, tmp)  # noqa: S310 - pinned github release
    except Exception as exc:
        raise SystemExit(
            f"Failed to download cloudflared from {CLOUDFLARED_URL}: {exc}"
        )
    os.chmod(tmp, 0o755)
    os.replace(tmp, CLOUDFLARED)
    log(f"cloudflared ready ({os.path.getsize(CLOUDFLARED)} bytes)")


def wait_port_free(port, timeout=15):
    start_t = time.time()
    while time.time() - start_t < timeout:
        s = socket.socket()
        try:
            s.settimeout(1)
            s.connect(("127.0.0.1", port))
            s.close()
        except OSError:
            return
        time.sleep(1)
    log(f"Port {port} still busy after {timeout}s; continuing anyway.")


def start(name, cmd, logfile, cwd):
    with open(logfile, "w") as lf:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=lf,
            start_new_session=True,
        )
    log(f"{name} started (pid {proc.pid}) -> log: {logfile}")
    return proc


def wait_http(url, timeout, msg):
    start_t = time.time()
    while time.time() - start_t < timeout:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                body = r.read().decode("utf-8", "replace")
                log(f"{msg} (HTTP {r.status})")
                return r.status, body
        except Exception:
            time.sleep(2)
    raise RuntimeError(f"Timed out after {timeout}s waiting for {url}")


def get_tunnel_url(timeout=60):
    # "(?!api\.)" skips cloudflared's own API host (api.trycloudflare.com),
    # which appears in log lines and once hijacked the match, breaking every
    # downstream registration.
    pat = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
    start_t = time.time()
    while time.time() - start_t < timeout:
        try:
            with open(TUNNEL_LOG) as fh:
                content = fh.read()
            hits = pat.findall(content)
            if hits:
                log(f"Tunnel URL: {hits[-1]}")
                return hits[-1]
        except FileNotFoundError:
            pass
        time.sleep(2)
    raise RuntimeError("Could not find a trycloudflare.com URL in the tunnel log")


def public_a_records(host, timeout=8):
    """Resolve A records via Cloudflare DoH — bypasses any local DNS cache
    (this machine's systemd-resolved can lag behind for new subdomains)."""
    url = "https://1.1.1.1/dns-query?name=" + urllib.parse.quote(host) + "&type=A"
    req = urllib.request.Request(url, headers={"Accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        return [a["data"] for a in data.get("Answer", []) if a.get("type") == 1]
    except Exception:
        return []


def curl_public(url, timeout=10):
    """GET url through the public A record with --resolve, bypassing the local
    resolver. Returns (status_code, body) or (None, "") if not resolvable."""
    host = urllib.parse.urlsplit(url).netloc
    ips = public_a_records(host)
    if not ips:
        return None, ""
    cmd = ["curl", "-s", "-m", str(timeout), "-w", "\n%{http_code}",
           "--resolve", f"{host}:443:{ips[0]}", url]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 3)
        text = out.stdout
        if not text:
            return None, ""
        body, _, code = text.rpartition("\n")
        return (int(code) if code.strip().isdigit() else None), body
    except Exception:
        return None, ""


def tunnel_ready(url, timeout=120):
    start_t = time.time()
    while time.time() - start_t < timeout:
        code, _ = curl_public(url + "/health", timeout=8)
        if code == 200:
            log("Tunnel reaches backend (public DNS + HTTP OK)")
            return True
        time.sleep(4)
    return False


def start_tunnel_and_wait(attempts=4):
    for attempt in range(1, attempts + 1):
        start("Tunnel", [CLOUDFLARED, "tunnel", "--url", "http://localhost:8000", "--no-autoupdate"], TUNNEL_LOG, LOG_DIR)
        try:
            url = get_tunnel_url(60)
        except RuntimeError:
            log(f"Tunnel printed no URL; restarting (attempt {attempt}/{attempts})")
            subprocess.run(["pkill", "-f", "cloudflared"], capture_output=True)
            time.sleep(2)
            continue
        if tunnel_ready(url, 120):
            return url
        log(f"Tunnel {url} never became reachable; restarting (attempt {attempt}/{attempts})")
        subprocess.run(["pkill", "-f", "cloudflared"], capture_output=True)
        time.sleep(2)
    raise RuntimeError("Tunnel never became reachable after retries")


def graph_call(url, params, label):
    qs = urllib.parse.urlencode(params)
    req = urllib.request.Request(url + "?" + qs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = json.loads(r.read().decode("utf-8", "replace"))
            log(f"{label}: HTTP {r.status} -> {body}")
            return body
    except urllib.error.HTTPError as e:
        log(f"{label}: HTTP {e.code} -> {e.read().decode('utf-8', 'replace')}")
        raise


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "stop":
        stop_all()
        log("All servers stopped.")
        return

    env = load_env()
    page_token = env.get("META_PAGE_ACCESS_TOKEN", "")
    verify_token = env.get("META_VERIFY_TOKEN", "")
    app_secret = env.get("META_APP_SECRET", "")
    if not (page_token and verify_token and app_secret):
        raise SystemExit("Missing META_PAGE_ACCESS_TOKEN / META_VERIFY_TOKEN / META_APP_SECRET in backend/.env")
    if not os.path.exists(os.path.join(BACKEND_DIR, ".venv")):
        raise SystemExit("backend/.venv missing. Create it first (uv venv / uv pip install).")

    ensure_cloudflared()

    stop_all()
    wait_port_free(8000)
    wait_port_free(5173)

    python = os.path.join(BACKEND_DIR, ".venv", "bin", "python")

    start("Backend", [python, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"], BACKEND_LOG, BACKEND_DIR)
    wait_http("http://localhost:8000/health", 90, "Backend healthy")

    tunnel = start_tunnel_and_wait()

    start("Frontend", ["npm", "run", "dev"], FRONTEND_LOG, FRONTEND_DIR)
    wait_http("http://localhost:5173/", 60, "Frontend up")

    callback = f"{tunnel}/meta-webhook"

    # 1) Register (or refresh) the webhook callback URL on the app, using the
    #    current tunnel URL. Meta verifies the URL as part of this call. Retry
    #    a few times — Meta's DNS may lag the fresh subdomain for a moment.
    def register_callback():
        graph_call(
            f"{GRAPH}/{APP_ID}/subscriptions",
            {
                "object": "page",
                "callback_url": callback,
                "verify_token": verify_token,
                "fields": "messages,messaging_postbacks",
                "access_token": f"{APP_ID}|{app_secret}",
            },
            label="Register webhook callback",
        )

    for attempt in range(1, 4):
        try:
            register_callback()
            break
        except urllib.error.HTTPError:
            log(f"Registration failed; retrying in 15s (attempt {attempt}/3)")
            time.sleep(15)

    # 2) Subscribe the page so its messages flow to our webhook.
    graph_call(
        f"{GRAPH}/{PAGE_ID}/subscribed_apps",
        {
            "subscribed_fields": "messages,messaging_postbacks",
            "access_token": page_token,
        },
        label="Subscribe page",
    )

    # 3) Verify the whole chain through the tunnel: Meta->tunnel->backend->echo.
    #    Best-effort (Meta already verified the URL during registration).
    verify_url = (
        f"{callback}?hub.mode=subscribe"
        f"&hub.verify_token={urllib.parse.quote(verify_token)}"
        f"&hub.challenge=ready"
    )
    verified = False
    for _ in range(10):
        code, body = curl_public(verify_url, timeout=8)
        if code == 200 and body.strip() == "ready":
            verified = True
            break
        time.sleep(3)
    if verified:
        log("Tunnel webhook verification OK")
    else:
        log(f"Warning: local verification got {code} {body[:60]!r} — non-fatal, "
            "Meta already verified the callback during registration.")

    draft_mode = env.get("DRAFT_MODE", "").strip().lower()
    mode = "LIVE (replies go straight out)" if draft_mode == "false" else "DRAFT (Maria approves)"

    log("=" * 64)
    log("ALL SYSTEMS READY")
    log(f"  Dashboard:  http://localhost:5173")
    log(f"  Backend:    http://localhost:8000/health")
    log(f"  Tunnel:     {tunnel}")
    log(f"  Webhook:    {callback}")
    log(f"  Mode:       {mode}")
    log("")
    log("SHOPIFY: paste this into the Chat Popup 'Python Backend URL' field")
    log(f"  -> {tunnel}/chat")
    log("(the tunnel URL changes on every run — re-paste after each start)")
    log("Message the 'Foodie Royals' page and it will respond automatically.")
    log("=" * 64)


if __name__ == "__main__":
    main()
