# DockBeam

**Docker containers and Cloudflare tunnels, one click from your Omarchy bar.**

<p align="center"><img src="preview.png" alt="The DockBeam card: deploy a folder, two running containers, and one live Cloudflare tunnel" width="460"></p>

<p align="center"><img src="screenshots/pill.png" alt="The DockBeam bar pill: 2 containers running, 1 tunnel live" height="34"></p>

DockBeam is an [Omarchy](https://omarchy.org) shell plugin. A small pill in the bar shows how many containers are running and how many Cloudflare quick tunnels are live. Click it to deploy a local project folder into Docker, manage running containers, and share them on a public `https://*.trycloudflare.com` URL.

## Features

### Deploy & Host
- **Choose Folder** opens a native folder picker (`zenity`). Long paths are shortened from the left so you always see the project name.
- **Build, Run & Host** runs the whole pipeline:
  1. If the folder has no `Dockerfile` or compose file, `docker init` opens in a terminal so you can answer its questions.
  2. If there is still no `Dockerfile`, the deploy **stops and asks**. The card explains that `opencode` would send the project's files to the AI provider configured in opencode. Nothing goes to the AI unless you press **Send to opencode**. If there is a `Dockerfile` but no compose file, DockBeam writes a minimal `compose.yaml` itself, without AI.
  3. When opencode has written the files, the deploy **stops again for review**. The card lists every file opencode changed, and **Open Folder** lets you read them. Nothing is built until you press **Reviewed · Build & Run**. While opencode generates, its shell, web, and subagent tools are denied, so it can only read and write files.
  4. `docker compose up -d --build`, then DockBeam waits for the containers to be running.
  5. With **Auto-expose with Cloudflare Tunnel** on (the default), it starts a tunnel to the container's published port and copies the public URL to your clipboard.
- Live progress in the card, and desktop notifications for each step, success (with the URL), or failure.

### Container Monitor
- Every running container with a color-coded status dot, its status and image, and its published host port.
- **Stop** (also stops its tunnel), **Restart**, and **Expose** for containers that publish a port and aren't tunneled yet.

### Cloudflare Tunnel Manager
- Every live tunnel with its container, local port, and public URL.
- **Copy URL** (with "Copied!" feedback) and **Stop Tunnel**.
- Tunnels run as systemd user units (`omarchy-cf-<container>`), so they survive a shell reload or a bar restart.

Status colors: green is running or live, amber is starting or building, red is stopped or failed.

## Screenshots

| Deploying | Empty |
|-----------|-------|
| <img src="screenshots/deploying.png" alt="DockBeam building a project, with live progress" width="380"> | <img src="screenshots/empty.png" alt="DockBeam with no containers or tunnels" width="380"> |

## Prerequisites

| Tool | Used for | Arch package |
|------|----------|--------------|
| `docker` with the compose plugin | building and running containers | `docker`, `docker-compose` |
| `cloudflared` | quick tunnels | `cloudflared` |
| `opencode` (optional) | generating a Dockerfile when `docker init` doesn't, only after you allow it | `opencode` |
| `zenity` | the folder picker | `zenity` |
| `wl-clipboard` | copying URLs | `wl-clipboard` |
| `python3` | the backend (`scripts/manager.py`) | `python` |

Your user must be able to talk to Docker without `sudo`:

```bash
sudo usermod -aG docker "$USER"   # then log out and back in
sudo systemctl enable --now docker.socket
```

## Installation

### From the Omarchy plugin marketplace

Find **DockBeam** at [plugins.omarchy.org](https://plugins.omarchy.org) or in the Plugin Manager, or add it from its repository:

```bash
omarchy plugin add https://github.com/Adicodes270/dockbeam.git --enable
omarchy bar put dockbeam --section right
```

### Local test install

From a clone of this repository (it must have at least one commit):

```bash
omarchy plugin add file:///absolute/path/to/dockbeam --enable
omarchy bar put dockbeam --section right
```

### Updating

```bash
omarchy plugin update dockbeam
```

### Removal

```bash
omarchy plugin remove dockbeam
```

This disables DockBeam and deletes its folder, so the widget leaves the bar. Tunnels DockBeam started keep running until you stop them, so stop any you still have first, from the card or with `systemctl --user stop 'omarchy-cf-*'`. Containers are never touched. To clear DockBeam's state as well, run `rm -rf "$XDG_RUNTIME_DIR/dockbeam" ~/.local/state/dockbeam`.

### Editing the installed copy

For development, edit the installed copy in `~/.config/omarchy/plugins/dockbeam/`: saving any file reloads the plugin on the bar.

## Usage

- **Left-click** the pill to open the card; **right-click** refreshes.
- The pill reads `<docker> 3  <cloud> 1`: three running containers, one live tunnel. A small green dot appears while a tunnel is up, amber while a deploy is running.
- The backend also works on its own:

```bash
scripts/manager.py list                    # JSON: containers, tunnels, deploy state
scripts/manager.py deploy ~/code/app --expose
scripts/manager.py generate ~/code/app     # only after a deploy paused to ask for opencode
scripts/manager.py expose app-web-1
scripts/manager.py stop-tunnel app-web-1
scripts/manager.py restart-container app-web-1
scripts/manager.py stop-container app-web-1
```

## How it works

- `list` reads `docker ps --format '{{json .}}'`, reconciles the active `omarchy-cf-*` user units with `tunnels.json` in DockBeam's state directory, and returns one JSON document for the card.
- The bar polls every 15 s while the card is closed, every 3 s while it's open, and every 1.5 s while a deploy or action is in flight.
- All state lives in `$XDG_RUNTIME_DIR/dockbeam`, or `~/.local/state/dockbeam` when there is no runtime directory. It is never in a shared `/tmp` path. The directory is checked to be a real directory you own, set to `0700`, and logs are opened without following symlinks. Tunnel output goes to `omarchy-cf-<container>.log` there, and deploy progress to `deploy.json` and `deploy.log`.
- A deploy runs detached from the shell, so reloading the bar doesn't kill it.

## Troubleshooting

- **"Docker is unavailable: permission denied"**: add yourself to the `docker` group (see Prerequisites) and log in again.
- **Expose is missing on a container**: it only appears for containers that publish a TCP port (`ports:` in compose, or `-p` on `docker run`).
- **Tunnel stuck on "waiting for URL…"**: check the log with `cat $XDG_RUNTIME_DIR/dockbeam/omarchy-cf-<container>.log` or `journalctl --user -u omarchy-cf-<container>`. Quick tunnels need outbound access to Cloudflare on port 7844.
- **Deploy failed**: the full build output is in `$XDG_RUNTIME_DIR/dockbeam/deploy.log`.
- **A stale tunnel**: `systemctl --user stop omarchy-cf-<container>`; DockBeam drops it from the list on the next refresh.
- **The widget isn't on the bar**: `omarchy bar put dockbeam --section right`, or `omarchy-shell shell reloadPlugins`.

Quick tunnels are meant for sharing and testing: anyone with the URL can reach the container, and the URL changes each time the tunnel starts.

## Development

```bash
python3 -I -m unittest discover -s tests
omarchy plugin validate .
omarchy agent look plugin .
```

## License

MIT
