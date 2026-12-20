"""Unit tests for scripts/manager.py parsing and sanitizing. Run: python3 -I -m unittest discover tests"""
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("manager", os.path.join(ROOT, "scripts", "manager.py"))
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)


class TunnelUrl(unittest.TestCase):
    def test_picks_quick_tunnel_url(self):
        log = "INF Requesting new quick Tunnel on trycloudflare.com...\n" \
              "INF |  https://brave-fox-river-lake.trycloudflare.com  |\n"
        self.assertEqual(manager.parse_tunnel_url(log), "https://brave-fox-river-lake.trycloudflare.com")

    def test_ignores_api_host_and_other_domains(self):
        self.assertEqual(manager.parse_tunnel_url("https://api.trycloudflare.com https://evil.example.com"), "")

    def test_no_url(self):
        self.assertEqual(manager.parse_tunnel_url(""), "")


class Ports(unittest.TestCase):
    def test_docker_ps_ports(self):
        self.assertEqual(manager.parse_ports("0.0.0.0:8080->80/tcp, [::]:8080->80/tcp, 0.0.0.0:53->53/udp"), [8080])
        self.assertEqual(manager.parse_ports("80/tcp"), [])

    def test_docker_port(self):
        self.assertEqual(manager.parse_docker_port("80/tcp -> 0.0.0.0:32768\n80/tcp -> [::]:32768\n"), 32768)
        self.assertEqual(manager.parse_docker_port(""), 0)


class Sanitize(unittest.TestCase):
    def test_drops_markup_and_bad_entries(self):
        data = {
            "web-1": {"port": 8080, "url": "https://ok-name.trycloudflare.com", "startedAt": 5},
            "bad name; rm -rf": {"port": 1, "url": "https://x.trycloudflare.com"},
            "img": {"port": "80", "url": "<img src='https://example.invalid/t'>"},
        }
        clean = manager.sanitize_tunnels(data)
        self.assertEqual(set(clean), {"web-1", "img"})
        self.assertEqual(clean["web-1"]["url"], "https://ok-name.trycloudflare.com")
        self.assertEqual(clean["img"]["url"], "")
        self.assertEqual(clean["img"]["port"], 0)
        self.assertEqual(clean["web-1"]["unit"], "omarchy-cf-web-1")

    def test_container_names(self):
        self.assertTrue(manager.valid_container("my_app-web.1"))
        for bad in ("", "-x", "a b", "a/b", "$(id)", "x" * 200, "<b>"):
            self.assertFalse(manager.valid_container(bad), bad)

    def test_status_tone(self):
        self.assertEqual(manager.status_tone("running", "Up 3 minutes"), "running")
        self.assertEqual(manager.status_tone("running", "Up 3s (health: starting)"), "starting")
        self.assertEqual(manager.status_tone("running", "Up 1h (unhealthy)"), "error")
        self.assertEqual(manager.status_tone("exited", "Exited (1)"), "stopped")


class QmlPlainText(unittest.TestCase):
    """Every Text element must render as plain text so container names, images,
    paths, and URLs can never be interpreted as rich text."""

    def test_all_text_is_plain(self):
        for dirpath, _, files in os.walk(ROOT):
            if "/.git" in dirpath:
                continue
            for name in files:
                if not name.endswith(".qml"):
                    continue
                with open(os.path.join(dirpath, name)) as f:
                    src = f.read()
                for m in re.finditer(r"\bText\s*\{", src):
                    block = src[m.end():m.end() + 400]
                    self.assertIn("textFormat: Text.PlainText", block, "%s: Text without PlainText near offset %d" % (name, m.start()))


class StateDir(unittest.TestCase):
    """Review finding: no predictable shared /tmp path, even without XDG_RUNTIME_DIR."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved_env = dict(os.environ)
        self.saved = (manager.RUNTIME_DIR, manager.TUNNELS_FILE, manager.DEPLOY_STATE, manager.DEPLOY_LOG)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        manager.RUNTIME_DIR, manager.TUNNELS_FILE, manager.DEPLOY_STATE, manager.DEPLOY_LOG = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def point_at(self, directory):
        manager.RUNTIME_DIR = directory
        manager.TUNNELS_FILE = os.path.join(directory, "tunnels.json")
        manager.DEPLOY_STATE = os.path.join(directory, "deploy.json")
        manager.DEPLOY_LOG = os.path.join(directory, "deploy.log")

    def test_never_falls_back_to_tmp(self):
        os.environ.pop("XDG_RUNTIME_DIR", None)
        os.environ.pop("XDG_STATE_HOME", None)
        os.environ["HOME"] = self.tmp
        self.assertEqual(manager.state_dir(), os.path.join(self.tmp, ".local", "state", "dockbeam"))
        os.environ["XDG_RUNTIME_DIR"] = "relative/dir"
        self.assertFalse(manager.state_dir().startswith(tempfile.gettempdir() + "/dockbeam"))
        os.environ["XDG_RUNTIME_DIR"] = "/run/user/1000"
        self.assertEqual(manager.state_dir(), "/run/user/1000/dockbeam")

    def test_tunnels_file_is_in_state_dir(self):
        self.assertTrue(self.saved[1].startswith(self.saved[0] + os.sep))

    def test_dir_is_private(self):
        self.point_at(os.path.join(self.tmp, "dockbeam"))
        manager.ensure_runtime_dir()
        self.assertEqual(stat.S_IMODE(os.stat(manager.RUNTIME_DIR).st_mode), 0o700)

    def test_refuses_symlinked_dir(self):
        target = os.path.join(self.tmp, "elsewhere")
        os.mkdir(target)
        os.symlink(target, os.path.join(self.tmp, "dockbeam"))
        self.point_at(os.path.join(self.tmp, "dockbeam"))
        with self.assertRaises(OSError):
            manager.ensure_runtime_dir()

    def test_log_never_follows_a_planted_symlink(self):
        self.point_at(os.path.join(self.tmp, "dockbeam"))
        manager.ensure_runtime_dir()
        victim = os.path.join(self.tmp, "victim")
        with open(victim, "w") as f:
            f.write("keep me")
        os.symlink(victim, manager.DEPLOY_LOG)
        with self.assertRaises(OSError):
            manager.open_private(manager.DEPLOY_LOG)
        with open(victim) as f:
            self.assertEqual(f.read(), "keep me")

    def test_log_is_0600(self):
        self.point_at(os.path.join(self.tmp, "dockbeam"))
        manager.ensure_runtime_dir()
        manager.open_private(manager.DEPLOY_LOG).close()
        self.assertEqual(stat.S_IMODE(os.stat(manager.DEPLOY_LOG).st_mode), 0o600)


class AiConsent(unittest.TestCase):
    """Review finding: opencode only runs after explicit consent, and its output is reviewed before building."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.project = os.path.join(self.tmp, "app")
        os.mkdir(self.project)
        self.saved = (manager.RUNTIME_DIR, manager.TUNNELS_FILE, manager.DEPLOY_STATE, manager.DEPLOY_LOG,
                      manager.run, manager.notify, manager.shutil.which)
        state = os.path.join(self.tmp, "state")
        manager.RUNTIME_DIR = state
        manager.TUNNELS_FILE = os.path.join(state, "tunnels.json")
        manager.DEPLOY_STATE = os.path.join(state, "deploy.json")
        manager.DEPLOY_LOG = os.path.join(state, "deploy.log")
        self.calls = []

        def fake_run(cmd, **kwargs):
            self.calls.append((cmd, kwargs))
            if cmd[0] == "opencode":
                with open(os.path.join(self.project, "Dockerfile"), "w") as f:
                    f.write("FROM scratch\n")
            return 0, "", ""
        manager.run = fake_run
        manager.notify = lambda *a, **k: None
        manager.shutil.which = lambda name: "/usr/bin/" + name

    def tearDown(self):
        (manager.RUNTIME_DIR, manager.TUNNELS_FILE, manager.DEPLOY_STATE, manager.DEPLOY_LOG,
         manager.run, manager.notify, manager.shutil.which) = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def command(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                manager.main(["manager.py"] + list(argv))
            except SystemExit:
                pass
        return json.loads(buf.getvalue().strip().splitlines()[-1])

    def ran(self, name):
        return [c for c, _ in self.calls if c[0] == name]

    def test_deploy_pauses_instead_of_running_opencode(self):
        result = self.command("deploy", self.project, "--expose")
        self.assertEqual(result.get("paused"), "needs-ai")
        self.assertEqual(self.ran("opencode"), [])
        self.assertEqual(self.ran("docker")[1:], [])  # no build
        state = manager.read_deploy_state()
        self.assertEqual(state["stage"], "needs-ai")
        self.assertTrue(state["expose"])
        self.assertIn("AI provider", state["message"])

    def test_generate_needs_a_paused_deploy(self):
        result = self.command("generate", self.project)
        self.assertFalse(result["ok"])
        self.assertEqual(self.ran("opencode"), [])

    def test_generate_then_review_without_building(self):
        self.command("deploy", self.project)
        result = self.command("generate", self.project)
        self.assertEqual(result.get("paused"), "review")
        self.assertIn("Dockerfile", result["files"])
        self.assertEqual(len(self.ran("opencode")), 1)
        self.assertFalse(any(c[:2] == ["docker", "compose"] for c in self.ran("docker")))
        env = [k for c, k in self.calls if c[0] == "opencode"][0]["env"]
        policy = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        denied = {p["resource"] for p in policy["policies"] if p["effect"] == "deny"}
        self.assertIn("shell:*", denied)
        self.assertIn("webfetch:*", denied)
        self.assertEqual(manager.read_deploy_state()["stage"], "review")

    def test_changed_files(self):
        self.assertEqual(manager.changed_files({"a": (1, 1), "b": (1, 1)}, {"a": (1, 1), "b": (2, 1), "c": (1, 1)}), ["b", "c"])


if __name__ == "__main__":
    unittest.main()
