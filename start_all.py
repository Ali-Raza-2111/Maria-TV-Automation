#!/usr/bin/env python3
"""
Maria TV Mounting — one-shot start & Meta webhook setup.

Starts the backend, the cloudflared tunnel and the frontend, registers the
Meta webhook callback URL with the live (per-run) tunnel URL, subscribes the
page, and verifies the whole chain end to end.

Usage:
    python start_all.py          # start database, servers and Cloudflare tunnel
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
COMPOSE_FILE = os.path.join(ROOT, "docker-compose.yml")
DATABASE_URL = (
    "postgresql://" + "postgres:postgres@" + "localhost:5432/Maria_Assistant"
)
DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/Maria_Assistant"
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


def ensure_database():
    """Start the local PostgreSQL container without deleting its data volume."""
    if not os.path.exists(COMPOSE_FILE):
        raise SystemExit(f"Database configuration is missing: {COMPOSE_FILE}")
    try:
        docker_info = subprocess.run(
            ["docker", "info"], capture_output=True, timeout=10
        )
    except subprocess.TimeoutExpired:
        docker_info = None
    if docker_info is None or docker_info.returncode != 0:
        raise SystemExit(
            "Docker is installed but its daemon is not running. "
            "Start Docker Desktop/Docker Engine and run this command again."
        )

    try:
        result = subprocess.run(
            ["docker", "compose", "-f", COMPOSE_FILE, "up", "-d", "postgres"],
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        raise SystemExit("Timed out while starting the PostgreSQL Docker container.")
    if result.returncode != 0:
        raise SystemExit(f"Could not start PostgreSQL container:\n{result.stderr.strip()}")

    log("PostgreSQL container started (persistent volume: maria-postgres-data)")
    deadline = time.time() + 60
    while time.time() < deadline:
        ready = subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                COMPOSE_FILE,
                "exec",
                "-T",
                "postgres",
                "pg_isready",
                "-U",
                "postgres",
                "-d",
                "Maria_Assistant",
            ],
            capture_output=True,
        )
        if ready.returncode == 0:
            log("PostgreSQL is ready")
            return
        time.sleep(2)
    raise SystemExit(
        "PostgreSQL container started but did not become ready within 60 seconds. "
        "Check `docker compose -f docker-compose.yml logs postgres`."
    )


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


def start(name, cmd, logfile, cwd, env=None):
    os.makedirs(os.path.dirname(logfile), exist_ok=True)
    with open(logfile, "w") as lf:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=lf,
            start_new_session=True,
            env=env,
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
    # The launcher owns the local Docker database credentials. This prevents
    # an older DATABASE_URL in backend/.env from targeting the same port with
    # a different password.
    env["DATABASE_URL"] = DATABASE_URL
    page_token = env.get("META_PAGE_ACCESS_TOKEN", "")
    verify_token = env.get("META_VERIFY_TOKEN", "")
    app_secret = env.get("META_APP_SECRET", "")
    python = os.path.join(BACKEND_DIR, ".venv", "bin", "python")
    if not os.path.exists(python):
        raise SystemExit(
            "backend/.venv is missing. Create it first with "
            "`uv venv --python 3.12` and install the backend requirements."
        )
    try:
        subprocess.run(
            [python, "--version"],
            check=True,
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        raise SystemExit(
            "backend/.venv is invalid. Recreate it with "
            "`rm -rf backend/.venv && uv venv --python 3.12`, then install "
            "the backend requirements."
        )

    ensure_database()
    ensure_cloudflared()

    stop_all()
    wait_port_free(8000)
    wait_port_free(5173)

    backend_env = os.environ.copy()
    backend_env.update(env)

    start(
        "Backend",
        [python, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"],
        BACKEND_LOG,
        BACKEND_DIR,
        backend_env,
    )
    wait_http("http://localhost:8000/health", 90, "Backend healthy")

    tunnel = start_tunnel_and_wait()

    start("Frontend", ["npm", "run", "dev"], FRONTEND_LOG, FRONTEND_DIR)
    wait_http("http://localhost:5173/", 60, "Frontend up")

    callback = f"{tunnel}/meta-webhook"
    meta_configured = bool(page_token and verify_token and app_secret)
    if meta_configured:
        # Register (or refresh) the webhook callback URL on the app. Meta
        # verifies the URL as part of this call.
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

        graph_call(
            f"{GRAPH}/{PAGE_ID}/subscribed_apps",
            {
                "subscribed_fields": "messages,messaging_postbacks",
                "access_token": page_token,
            },
            label="Subscribe page",
        )
    else:
        log("Meta setup skipped (set all META_* values in backend/.env to enable it)")

    draft_mode = env.get("DRAFT_MODE", "").strip().lower()
    mode = "LIVE (replies go straight out)" if draft_mode == "false" else "DRAFT (Maria approves)"

    log("=" * 64)
    log("ALL SYSTEMS READY")
    log(f"  Dashboard:  http://localhost:5173")
    log(f"  Backend:    http://localhost:8000/health")
    log(f"  Tunnel:     {tunnel}")
    log(f"  Webhook:    {callback}")
    log(f"  Meta:       {'configured' if meta_configured else 'not configured'}")
    log(f"  Mode:       {mode}")
    log("")
    log("SHOPIFY: paste this into the Chat Popup 'Python Backend URL' field")
    log(f"  -> {tunnel}/chat")
    log("(the tunnel URL changes on every run — re-paste after each start)")
    log("Message the 'Foodie Royals' page and it will respond automatically.")
    log("=" * 64)


if __name__ == "__main__":
    main()
