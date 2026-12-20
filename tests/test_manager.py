"""Unit tests for scripts/manager.py parsing and sanitizing. Run: python3 -I -m unittest discover tests"""
import importlib.util
import os
import re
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


if __name__ == "__main__":
    unittest.main()
