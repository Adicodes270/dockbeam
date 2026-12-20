#!/usr/bin/env python3
"""DockBeam backend: Docker containers + Cloudflare quick tunnels for Omarchy.

Commands (every one prints a single JSON object on stdout):

  list                          containers, tunnels, and the current deploy state
  deploy <path> [--expose]      docker init if files are missing, compose up, optionally tunnel
  generate <path>               after a deploy paused for it: let opencode write the Docker
                                files, then pause again so they can be reviewed before building
  stop-container <container>    docker stop, and stop its tunnel if one is running
  restart-container <container> docker restart
  expose <container>            start a trycloudflare.com tunnel to the container's host port
  stop-tunnel <container>       stop the tunnel and forget it

Tunnels run as transient systemd user units named omarchy-cf-<container>, so
they survive shell reloads. All state (tunnel URLs, logs, deploy progress)
lives in $XDG_RUNTIME_DIR/dockbeam, or ~/.local/state/dockbeam when there is
no runtime directory: a 0700 directory this user owns, never a shared /tmp path.

opencode is never run as part of a deploy. When docker init leaves no
Dockerfile, the deploy stops and asks; only an explicit `generate` sends the
project to the AI provider, and its output is never built until the user
reviews it and starts the deploy again.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time



def state_dir():
    """$XDG_RUNTIME_DIR/dockbeam, else $XDG_STATE_HOME (~/.local/state)/dockbeam. Never /tmp."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and os.path.isabs(runtime):
        return os.path.join(runtime, "dockbeam")
    base = os.environ.get("XDG_STATE_HOME", "")
    if not (base and os.path.isabs(base)):
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "dockbeam")


UNIT_PREFIX = "omarchy-cf-"
RUNTIME_DIR = state_dir()
TUNNELS_FILE = os.path.join(RUNTIME_DIR, "tunnels.json")
DEPLOY_STATE = os.path.join(RUNTIME_DIR, "deploy.json")
DEPLOY_LOG = os.path.join(RUNTIME_DIR, "deploy.log")

# Docker's own rule for container names, which also makes them safe in unit names.
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9-]{1,80}\.trycloudflare\.com")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
OPENCODE_PROMPT = "Create a production Dockerfile and compose.yaml for this project exposing its default web port"
# opencode may only read and write files: no shell, web, or child agents while it generates.
OPENCODE_POLICY = {"policies": [
    {"action": "tool.use", "resource": "shell:*", "effect": "deny"},
    {"action": "tool.use", "resource": "webfetch:*", "effect": "deny"},
    {"action": "tool.use", "resource": "websearch:*", "effect": "deny"},
    {"action": "tool.use", "resource": "subagent:*", "effect": "deny"},
]}
NEEDS_AI = "needs-ai"
ACTIVE_STAGES = ("preparing", "generating", "building", "starting", "exposing")
PAUSED_STAGES = ("needs-ai", "review")  # waiting on the user; a new deploy may replace them
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "target", "dist", "build"}

TUNNEL_URL_TIMEOUT = 45
CONTAINER_START_TIMEOUT = 90
MAX_STR = 200
MAX_ITEMS = 200


# ---------------------------------------------------------------- helpers


def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def fail(message, **extra):
    out(dict({"ok": False, "error": message}, **extra))
    sys.exit(1)


def clip(value, limit=MAX_STR):
    return str(value if value is not None else "")[:limit]


def run(cmd, timeout=30, cwd=None, log=None, env=None):
    """Run argv, never through a shell. Returns (returncode, stdout, stderr)."""
    try:
        if log is not None:
            p = subprocess.run(cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, text=True, env=env)
            return p.returncode, "", ""
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout, text=True, env=env)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", "%s: command not found" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "%s timed out after %ss" % (cmd[0], timeout)


def valid_container(name):
    return isinstance(name, str) and bool(CONTAINER_RE.match(name))


def require_container(name):
    if not valid_container(name):
        fail("invalid container name")
    return name


def unit_for(container):
    return UNIT_PREFIX + container


def notify(summary, body="", urgency="normal"):
    run(["notify-send", "-a", "DockBeam", "-u", urgency, "-i", "docker", summary, body], timeout=5)


def copy_to_clipboard(text):
    try:
        subprocess.run(["wl-copy"], input=text, text=True, timeout=5, check=False)
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def ensure_runtime_dir():
    """Create the state directory and make sure it is a real 0700 directory we own.

    Raises OSError otherwise, so nothing is ever written through a planted
    symlink or into someone else's directory."""
    os.makedirs(os.path.dirname(RUNTIME_DIR), mode=0o700, exist_ok=True)
    try:
        os.mkdir(RUNTIME_DIR, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(RUNTIME_DIR)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError("unsafe state directory: " + RUNTIME_DIR)
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(RUNTIME_DIR, 0o700)


def open_private(path, append=False):
    """Open a file in the state directory for writing: never through a symlink, always 0600, always ours."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise OSError("refusing to write " + path)
    return os.fdopen(fd, "a" if append else "w")


def write_json_atomic(path, data, mode=0o600):
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".dockbeam-", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- tunnels state


def parse_tunnel_url(text):
    """Last trycloudflare URL in a blob of cloudflared output, or ""."""
    found = TUNNEL_URL_RE.findall(text or "")
    # cloudflared also prints api.trycloudflare.com while registering.
    found = [u for u in found if u != "https://api.trycloudflare.com"]
    return found[-1] if found else ""


def sanitize_tunnels(data):
    """Keep only well-formed entries from the state file."""
    clean = {}
    if not isinstance(data, dict):
        return clean
    for name, entry in list(data.items())[:MAX_ITEMS]:
        if not valid_container(name) or not isinstance(entry, dict):
            continue
        url = entry.get("url", "")
        url = url if isinstance(url, str) and TUNNEL_URL_RE.fullmatch(url) else ""
        port = entry.get("port")
        port = port if isinstance(port, int) and 0 < port < 65536 else 0
        started = entry.get("startedAt")
        started = int(started) if isinstance(started, (int, float)) and started > 0 else 0
        clean[name] = {"container": name, "port": port, "url": url, "unit": unit_for(name), "startedAt": started}
    return clean


def load_tunnels():
    try:
        st = os.lstat(TUNNELS_FILE)
        # Only trust a regular file we own.
        if not os.path.isfile(TUNNELS_FILE) or os.path.islink(TUNNELS_FILE) or st.st_uid != os.getuid():
            return {}
        if st.st_size > 256 * 1024:
            return {}
        with open(TUNNELS_FILE) as f:
            return sanitize_tunnels(json.load(f))
    except (OSError, ValueError):
        return {}


def save_tunnels(tunnels):
    try:
        ensure_runtime_dir()
        if os.path.lexists(TUNNELS_FILE):
            st = os.lstat(TUNNELS_FILE)
            if st.st_uid != os.getuid():
                return  # someone else's file; don't follow or clobber it
        write_json_atomic(TUNNELS_FILE, tunnels)
    except OSError:
        pass


def active_tunnel_units():
    code, stdout, _ = run(
        ["systemctl", "--user", "list-units", UNIT_PREFIX + "*", "--state=active,activating",
         "--plain", "--no-legend", "--no-pager"], timeout=10)
    units = []
    if code != 0:
        return units
    for line in stdout.splitlines():
        unit = line.split(None, 1)[0] if line.strip() else ""
        if unit.endswith(".service"):
            unit = unit[: -len(".service")]
        name = unit[len(UNIT_PREFIX):] if unit.startswith(UNIT_PREFIX) else ""
        if valid_container(name):
            units.append(name)
    return units


def tunnel_log_path(container):
    return os.path.join(RUNTIME_DIR, "%s%s.log" % (UNIT_PREFIX, container))


def read_tunnel_url(container):
    """Find the public URL in the unit's log file, falling back to the journal."""
    try:
        with open(tunnel_log_path(container), errors="replace") as f:
            url = parse_tunnel_url(f.read(512 * 1024))
            if url:
                return url
    except OSError:
        pass
    code, inv, _ = run(["systemctl", "--user", "show", "-p", "InvocationID", "--value", unit_for(container)], timeout=5)
    inv = inv.strip()
    if code == 0 and re.fullmatch(r"[0-9a-f]{32}", inv):
        _, logs, _ = run(["journalctl", "--user", "_SYSTEMD_INVOCATION_ID=" + inv, "-o", "cat", "--no-pager"], timeout=10)
        return parse_tunnel_url(logs)
    return ""


def sync_tunnels():
    """Reconcile the state file with the units that are actually running."""
    saved = load_tunnels()
    live = active_tunnel_units()
    tunnels = {}
    for name in live:
        entry = saved.get(name) or {"container": name, "port": 0, "url": "", "unit": unit_for(name), "startedAt": 0}
        if not entry["url"]:
            entry["url"] = read_tunnel_url(name)
        tunnels[name] = entry
    if tunnels != saved:
        save_tunnels(tunnels)
    return tunnels


# ---------------------------------------------------------------- docker


def parse_ports(ports_text):
    """Host ports from `docker ps` Ports text, e.g. '0.0.0.0:8080->80/tcp, :::8080->80/tcp'."""
    seen = []
    for m in re.finditer(r"(?:[\d.]+|\[?[0-9a-fA-F:]*\]?):(\d{1,5})->(\d{1,5})/(tcp|udp)", ports_text or ""):
        host, proto = int(m.group(1)), m.group(3)
        if proto == "tcp" and 0 < host < 65536 and host not in seen:
            seen.append(host)
    return seen


def parse_docker_port(text):
    """First host port from `docker port <c>` output ('80/tcp -> 0.0.0.0:8080')."""
    for line in (text or "").splitlines():
        m = re.match(r"\s*\d+/tcp\s*->\s*.*:(\d{1,5})\s*$", line)
        if m and 0 < int(m.group(1)) < 65536:
            return int(m.group(1))
    return 0


def status_tone(state, status):
    state = (state or "").lower()
    status = (status or "").lower()
    if state == "running":
        if "starting" in status or "unhealthy" in status:
            return "starting" if "starting" in status else "error"
        return "running"
    if state in ("created", "restarting"):
        return "starting"
    return "stopped"


def list_containers():
    code, stdout, stderr = run(["docker", "ps", "--format", "{{json .}}"], timeout=15)
    if code != 0:
        return [], clip(stderr.strip() or "docker ps failed")
    containers = []
    for line in stdout.splitlines()[:MAX_ITEMS]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        name = clip(row.get("Names", "")).split(",")[0]
        if not valid_container(name):
            continue
        ports = parse_ports(row.get("Ports", ""))
        containers.append({
            "id": clip(row.get("ID", ""), 64),
            "name": name,
            "image": clip(row.get("Image", "")),
            "status": clip(row.get("Status", ""), 80),
            "state": clip(row.get("State", "running"), 20),
            "tone": status_tone(row.get("State", "running"), row.get("Status", "")),
            "ports": ports,
            "port": ports[0] if ports else 0,
            "project": clip((re.search(r"com\.docker\.compose\.project=([^,]+)", row.get("Labels", "")) or [None, ""])[1], 80),
        })
    containers.sort(key=lambda c: c["name"])
    return containers, ""


def host_port(container):
    code, stdout, _ = run(["docker", "port", container], timeout=10)
    return parse_docker_port(stdout) if code == 0 else 0


# ---------------------------------------------------------------- deploy state


def read_deploy_state():
    try:
        with open(DEPLOY_STATE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"stage": "idle"}
    if not isinstance(data, dict):
        return {"stage": "idle"}
    stage = data.get("stage") if data.get("stage") in (
        ("idle", "done", "error") + ACTIVE_STAGES + PAUSED_STAGES) else "idle"
    pid = data.get("pid")
    # A deploy whose process vanished mid-run (killed, rebooted) is an error, not a spinner forever.
    if stage in ACTIVE_STAGES and isinstance(pid, int) and not os.path.exists("/proc/%d" % pid):
        stage, data["message"] = "error", "Deploy process exited unexpectedly"
    return {
        "stage": stage,
        "message": clip(data.get("message", ""), 300),
        "path": clip(data.get("path", ""), 1024),
        "container": clip(data.get("container", ""), 128),
        "url": data.get("url") if isinstance(data.get("url"), str) and TUNNEL_URL_RE.fullmatch(data.get("url")) else "",
        "updatedAt": data.get("updatedAt") if isinstance(data.get("updatedAt"), (int, float)) else 0,
        "expose": data.get("expose") is True,
        "files": [clip(f) for f in data.get("files", []) if isinstance(f, str)][:20]
        if isinstance(data.get("files"), list) else [],
    }


def set_deploy_state(stage, message, **extra):
    state = {"stage": stage, "message": message, "pid": os.getpid(), "updatedAt": int(time.time())}
    state.update(extra)
    try:
        ensure_runtime_dir()
        write_json_atomic(DEPLOY_STATE, state)
    except OSError:
        pass


# ---------------------------------------------------------------- commands


def cmd_list(_args):
    containers, error = list_containers()
    tunnels = sync_tunnels()
    names = {c["name"] for c in containers}
    for c in containers:
        c["tunneled"] = c["name"] in tunnels
    tunnel_list = []
    for name in sorted(tunnels):
        t = dict(tunnels[name])
        t["containerRunning"] = name in names
        tunnel_list.append(t)
    out({"ok": not error, "error": error, "containers": containers, "tunnels": tunnel_list,
         "deploy": read_deploy_state()})


def start_tunnel(container):
    """Start (or reuse) the tunnel for a container. Returns (url, port, error)."""
    if not shutil.which("cloudflared"):
        return "", 0, "cloudflared is not installed"
    port = host_port(container)
    if not port:
        return "", 0, "%s has no published TCP port" % container

    tunnels = sync_tunnels()
    if container in tunnels and tunnels[container]["url"]:
        return tunnels[container]["url"], tunnels[container]["port"] or port, ""

    log = tunnel_log_path(container)
    unit = unit_for(container)
    if container not in tunnels:
        # Not running yet (a unit still starting up is waited on below instead).
        try:
            ensure_runtime_dir()
            open_private(log).close()
        except OSError as e:
            return "", port, clip(str(e), 300)
        run(["systemctl", "--user", "reset-failed", unit], timeout=5)
        code, _, stderr = run([
            "systemd-run", "--user", "--unit=" + unit, "--collect", "--quiet",
            "--description=DockBeam tunnel for " + container,
            "-p", "StandardOutput=append:" + log, "-p", "StandardError=append:" + log,
            shutil.which("cloudflared"), "tunnel", "--no-autoupdate", "--url", "http://localhost:%d" % port,
        ], timeout=15)
        if code != 0:
            return "", port, clip(stderr.strip() or "systemd-run failed", 300)

    url = ""
    deadline = time.time() + TUNNEL_URL_TIMEOUT
    while time.time() < deadline:
        url = read_tunnel_url(container)
        if url:
            break
        _, state, _ = run(["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit], timeout=5)
        if state.strip() not in ("active", "activating", "reloading"):
            return "", port, "cloudflared exited; see " + log
        time.sleep(0.5)
    if not url:
        run(["systemctl", "--user", "stop", unit], timeout=15)
        return "", port, "No tunnel URL after %ds; see %s" % (TUNNEL_URL_TIMEOUT, log)

    tunnels = load_tunnels()
    tunnels[container] = {"container": container, "port": port, "url": url, "unit": unit, "startedAt": int(time.time())}
    save_tunnels(tunnels)
    return url, port, ""


def stop_tunnel(container):
    code, _, stderr = run(["systemctl", "--user", "stop", unit_for(container)], timeout=20)
    tunnels = load_tunnels()
    if tunnels.pop(container, None) is not None:
        save_tunnels(tunnels)
    # stop on a unit that isn't loaded is not an error for us.
    if code != 0 and "not loaded" not in stderr:
        return clip(stderr.strip(), 300)
    return ""


def cmd_expose(args):
    container = require_container(args[0] if args else "")
    url, port, error = start_tunnel(container)
    if error:
        notify("Tunnel failed for " + container, error, "critical")
        fail(error)
    copied = copy_to_clipboard(url)
    notify("Tunnel live for " + container, url + ("\nCopied to clipboard" if copied else ""))
    out({"ok": True, "container": container, "port": port, "url": url, "copied": copied})


def cmd_stop_tunnel(args):
    container = require_container(args[0] if args else "")
    error = stop_tunnel(container)
    if error:
        fail(error)
    out({"ok": True, "container": container})


def cmd_stop_container(args):
    container = require_container(args[0] if args else "")
    code, _, stderr = run(["docker", "stop", container], timeout=60)
    tunnel_error = ""
    if container in sync_tunnels():
        tunnel_error = stop_tunnel(container)
    if code != 0:
        fail(clip(stderr.strip() or "docker stop failed", 300))
    out({"ok": True, "container": container, "tunnelError": tunnel_error})


def cmd_restart_container(args):
    container = require_container(args[0] if args else "")
    code, _, stderr = run(["docker", "restart", container], timeout=90)
    if code != 0:
        fail(clip(stderr.strip() or "docker restart failed", 300))
    out({"ok": True, "container": container})


def find_compose_file(path):
    for name in COMPOSE_FILES:
        if os.path.isfile(os.path.join(path, name)):
            return name
    return ""


def compose_containers(path):
    """Containers of the compose project in path: [{name, state, ports}]."""
    code, stdout, _ = run(["docker", "compose", "ps", "--all", "--format", "json"], cwd=path, timeout=20)
    if code != 0:
        return []
    rows = []
    text = stdout.strip()
    # Compose prints either one JSON array or one object per line, by version.
    try:
        parsed = json.loads(text) if text.startswith("[") else [json.loads(l) for l in text.splitlines() if l.strip()]
    except ValueError:
        return []
    for row in parsed[:MAX_ITEMS]:
        name = row.get("Name", "")
        if not valid_container(name):
            continue
        ports = []
        for pub in row.get("Publishers") or []:
            p = pub.get("PublishedPort") or 0
            if isinstance(p, int) and 0 < p < 65536 and pub.get("Protocol", "tcp") == "tcp" and p not in ports:
                ports.append(p)
        rows.append({"name": name, "state": str(row.get("State", "")).lower(), "ports": ports})
    return rows


def write_fallback_compose(path, log):
    """A compose file that builds the Dockerfile and publishes what it EXPOSEs."""
    exposed = []
    try:
        with open(os.path.join(path, "Dockerfile")) as f:
            for line in f:
                m = re.match(r"\s*EXPOSE\s+(.+)", line, re.I)
                if m:
                    exposed += [int(p) for p in re.findall(r"\b(\d{1,5})(?:/tcp)?\b", m.group(1)) if 0 < int(p) < 65536]
    except OSError:
        pass
    lines = ["services:", "  app:", "    build: .", "    restart: unless-stopped"]
    if exposed:
        lines.append("    ports:")
        lines += ['      - "%d"' % p for p in exposed[:4]]  # random free host port
    with open(os.path.join(path, "compose.yaml"), "w") as f:
        f.write("\n".join(lines) + "\n")
    log.write("wrote fallback compose.yaml\n")


def prepare_docker_files(path, log):
    """Make sure path has a Dockerfile and a compose file without involving any AI.

    Returns "" when ready to build, NEEDS_AI when only opencode could write the
    Dockerfile (the caller must stop and ask), or an error message."""
    has_dockerfile = os.path.isfile(os.path.join(path, "Dockerfile"))
    if has_dockerfile and find_compose_file(path):
        return ""

    set_deploy_state("generating", "Running docker init — answer its questions in the terminal", path=path)
    notify("DockBeam: docker init", "Answer the prompts in the terminal to generate Docker files for\n" + path)
    log.write("$ foot docker init\n")
    log.flush()
    run(["foot", "--app-id=dockbeam-init", "--title=DockBeam · docker init", "-D", path, "docker", "init"],
        cwd=path, timeout=1800)

    if not os.path.isfile(os.path.join(path, "Dockerfile")):
        if shutil.which("opencode"):
            return NEEDS_AI
        return "No Dockerfile, and docker init did not write one"
    if not find_compose_file(path):
        write_fallback_compose(path, log)
    return ""


def snapshot(path, limit=5000):
    """{relative path: (mtime_ns, size)} for files under path, to see what opencode changed."""
    seen = {}
    for dirpath, dirnames, files in os.walk(path):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in files:
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            seen[os.path.relpath(full, path)] = (st.st_mtime_ns, st.st_size)
            if len(seen) >= limit:
                return seen
    return seen


def changed_files(before, after):
    return sorted(name for name, sig in after.items() if before.get(name) != sig)


def cmd_deploy(args):
    expose = "--expose" in args
    positional = [a for a in args if not a.startswith("--")]
    if not positional:
        fail("usage: deploy <path> [--expose]")
    path = os.path.realpath(os.path.expanduser(positional[0]))
    if not os.path.isdir(path):
        fail("not a directory: " + path)

    current = read_deploy_state()
    if current["stage"] in ACTIVE_STAGES:
        fail("a deploy is already running for " + current["path"])

    try:
        ensure_runtime_dir()
        log = open_private(DEPLOY_LOG)
    except OSError as e:
        fail(clip(str(e), 300))
    project = os.path.basename(path) or "project"
    set_deploy_state("preparing", "Preparing " + project, path=path)

    def die(message):
        set_deploy_state("error", message, path=path)
        notify("DockBeam deploy failed: " + project, message + "\nLog: " + DEPLOY_LOG, "critical")
        fail(message, log=DEPLOY_LOG)

    with log:
        log.write("DockBeam deploy %s at %s\n" % (path, time.ctime()))
        error = prepare_docker_files(path, log)
        if error == NEEDS_AI:
            message = ("No Dockerfile yet. opencode can write one, but that sends this project's "
                       "files to the AI provider configured in opencode. Nothing is built until you review them.")
            set_deploy_state(NEEDS_AI, message, path=path, expose=expose)
            notify("DockBeam: %s needs a Dockerfile" % project, "Open DockBeam to choose whether opencode may write one.")
            out({"ok": True, "paused": NEEDS_AI, "path": path})
            return
        if error:
            die(error)

        set_deploy_state("building", "Building and starting with docker compose", path=path)
        notify("DockBeam: building " + project, "docker compose up -d --build")
        log.write("$ docker compose up -d --build\n")
        log.flush()
        code, _, _ = run(["docker", "compose", "up", "-d", "--build"], cwd=path, timeout=3600, log=log)
        if code != 0:
            die("docker compose up failed (exit %d)" % code)

        set_deploy_state("starting", "Waiting for the container to run", path=path)
        target = None
        deadline = time.time() + CONTAINER_START_TIMEOUT
        while time.time() < deadline:
            rows = compose_containers(path)
            running = [r for r in rows if r["state"] == "running"]
            if running and len(running) == len(rows):
                # Prefer the container that publishes a port: that's the one to tunnel.
                target = next((r for r in running if r["ports"]), running[0])
                break
            if any(r["state"] in ("exited", "dead") for r in rows):
                die("A container exited right after starting; check `docker compose logs`")
            time.sleep(1)
        if not target:
            die("Containers did not reach running within %ds" % CONTAINER_START_TIMEOUT)

    container = target["name"]
    if not expose:
        set_deploy_state("done", "%s is running" % container, path=path, container=container)
        notify("DockBeam: %s is running" % container,
               "Port %d" % target["ports"][0] if target["ports"] else "No published port")
        out({"ok": True, "container": container, "port": target["ports"][0] if target["ports"] else 0})
        return

    if not target["ports"]:
        message = "%s is running but publishes no port to tunnel" % container
        set_deploy_state("done", message, path=path, container=container)
        notify("DockBeam: %s is running" % container, message)
        out({"ok": True, "container": container, "port": 0, "warning": message})
        return

    set_deploy_state("exposing", "Opening a Cloudflare tunnel", path=path, container=container)
    url, port, error = start_tunnel(container)
    if error:
        set_deploy_state("error", "Running, but the tunnel failed: " + error, path=path, container=container)
        notify("DockBeam: tunnel failed for " + container, error, "critical")
        fail(error, container=container)
    copied = copy_to_clipboard(url)
    set_deploy_state("done", "Live at " + url, path=path, container=container, url=url)
    notify("DockBeam: %s is live" % container, url + ("\nCopied to clipboard" if copied else ""))
    out({"ok": True, "container": container, "port": port, "url": url, "copied": copied})


def cmd_generate(args):
    """Run opencode for a deploy that paused at needs-ai, then pause again for review."""
    path = os.path.realpath(os.path.expanduser(args[0])) if args else ""
    current = read_deploy_state()
    if current["stage"] != NEEDS_AI or not path or current["path"] != path:
        fail("generate only runs for a deploy that is waiting for permission to use opencode")
    if not shutil.which("opencode"):
        fail("opencode is not installed")
    expose = current["expose"]
    project = os.path.basename(path) or "project"
    try:
        log = open_private(DEPLOY_LOG, append=True)
    except OSError as e:
        fail(clip(str(e), 300))

    with log:
        set_deploy_state("generating", "opencode is writing a Dockerfile and compose.yaml", path=path, expose=expose)
        notify("DockBeam: opencode", "Generating a Dockerfile and compose.yaml for " + project + "…")
        log.write("$ opencode run %r  (shell, web and subagent tools denied)\n" % OPENCODE_PROMPT)
        log.flush()
        env = dict(os.environ, OPENCODE_CONFIG_CONTENT=json.dumps(OPENCODE_POLICY))
        before = snapshot(path)
        run(["opencode", "run", OPENCODE_PROMPT], cwd=path, timeout=1800, log=log, env=env)
        files = changed_files(before, snapshot(path))
        log.write("changed: %s\n" % (", ".join(files) or "nothing"))

    if not os.path.isfile(os.path.join(path, "Dockerfile")):
        message = "opencode did not write a Dockerfile"
        set_deploy_state("error", message, path=path)
        notify("DockBeam deploy failed: " + project, message + "\nLog: " + DEPLOY_LOG, "critical")
        fail(message, log=DEPLOY_LOG)

    message = ("opencode changed %d file%s. Review them before building: the Dockerfile and compose "
               "file run on this machine." % (len(files), "" if len(files) == 1 else "s"))
    set_deploy_state("review", message, path=path, expose=expose, files=files[:20])
    notify("DockBeam: review %s" % project, "opencode wrote the Docker files. Review them, then Build & Run from DockBeam.")
    out({"ok": True, "paused": "review", "path": path, "files": files[:20]})


def cmd_clear_deploy(_args):
    current = read_deploy_state()
    if current["stage"] in ("done", "error") + PAUSED_STAGES:
        set_deploy_state("idle", "")
    out({"ok": True})


COMMANDS = {
    "list": cmd_list,
    "deploy": cmd_deploy,
    "generate": cmd_generate,
    "stop-container": cmd_stop_container,
    "restart-container": cmd_restart_container,
    "expose": cmd_expose,
    "stop-tunnel": cmd_stop_tunnel,
    "clear-deploy": cmd_clear_deploy,
}


def main(argv):
    if len(argv) < 2 or argv[1] not in COMMANDS:
        sys.stderr.write(__doc__)
        return 2
    COMMANDS[argv[1]](argv[2:])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
