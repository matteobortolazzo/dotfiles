#!/usr/bin/env python3
"""Run bootstrap scripts with temporary homes and no network or host changes."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from check_config import render


FAKE_CURL = r'''
import json
import os
from pathlib import Path
import sys

url = sys.argv[-1]
with open(os.environ["BOOTSTRAP_CALLS"], "a") as log:
    log.write(json.dumps(url) + "\n")
if os.environ.get("FAIL_DOWNLOAD") == url:
    sys.exit(22)
binary = {
    "https://herdr.dev/install.sh": "herdr",
    "https://releases.herdr.dev/core/install.sh": "herdr-core",
    "https://releases.herdr.dev/app/install.sh": "herdr-app",
}[url]
print('mkdir -p "$HOME/.local/bin"')
print("printf '#!/bin/sh\\nexit 0\\n' > \"$HOME/.local/bin/" + binary + '"')
print('chmod +x "$HOME/.local/bin/' + binary + '"')
if binary == "herdr-app":
    print('mkdir -p "$HOME/.local/share/applications"')
    print('echo "[Desktop Entry]" > "$HOME/.local/share/applications/herdr-app.desktop"')
'''

FAKE_TAILSCALE = r'''
import json
import os
from pathlib import Path
import sys

state = Path(os.environ["SSH_TEST_STATE"])
if sys.argv[1:] != ["debug", "prefs"]:
    sys.exit("unexpected tailscale command")
if os.environ.get("FAIL_PREFS"):
    sys.exit(1)
print(json.dumps({"RunSSH": state.exists()}))
'''

FAKE_SUDO = r'''
import os
from pathlib import Path
import sys

if sys.argv[1:] != ["tailscale", "set", "--ssh"]:
    sys.exit("unexpected privileged command")
Path(os.environ["SSH_TEST_STATE"]).touch()
'''


FAKE_INSTALL_SUDO = r'''
import json
import os
import sys

with open(os.environ["SUDO_CALLS"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
'''


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "tools"
        self.bin.mkdir()
        # Avoid picking up the real installed herdr or sudo from the test host.
        for name in ("sh", "mkdir", "chmod", "jq", "cmp"):
            (self.bin / name).symlink_to(shutil.which(name))
        self.env = {**os.environ, "HOME": str(self.root), "PATH": str(self.bin),
                    "BOOTSTRAP_CALLS": str(self.root / "calls"),
                    "SSH_TEST_STATE": str(self.root / "ssh-enabled")}

    def fake(self, name, source):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n" + source)
        path.chmod(0o755)

    def run_script(self, name, profile="main", **roles):
        return subprocess.run([shutil.which("bash")],
                              input=render(name, profile, **roles),
                              text=True, capture_output=True, env=self.env)

    def test_herdr_installs_core_and_gui_unless_headless(self):
        self.fake("curl", FAKE_CURL)
        self.fake("sudo", "")
        for profile, roles, gui in (
            ("main", {"headless": True}, False), ("wsl", {}, True),
            ("main", {}, True), ("mac", {"macMode": "minimal"}, True),
            ("mac", {"macMode": "full-dev"}, True),
        ):
            with self.subTest(profile=profile, roles=roles):
                installed = self.root / ".local/bin"
                if installed.exists():
                    shutil.rmtree(installed)
                result = self.run_script("run_onchange_after_43-herdr.sh.tmpl", profile, **roles)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((installed / "herdr").is_file())
                self.assertTrue((installed / "herdr-core").is_file())
                self.assertEqual((installed / "herdr-app").exists(), gui)
                calls = (self.root / "calls").read_text()
                result = self.run_script("run_onchange_after_43-herdr.sh.tmpl", profile, **roles)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.root / "calls").read_text(), calls)

    def test_wsl_mirrors_launcher_for_wslg_start_menu(self):
        self.fake("curl", FAKE_CURL)
        self.fake("sudo", FAKE_INSTALL_SUDO)
        sudo_calls = self.root / "sudo-calls"
        self.env["SUDO_CALLS"] = str(sudo_calls)
        for profile in ("main", "mac", "wsl"):
            with self.subTest(profile=profile):
                result = self.run_script("run_onchange_after_43-herdr.sh.tmpl", profile)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(sudo_calls.exists(), profile == "wsl")
        launcher = str(self.root / ".local/share/applications/herdr-app.desktop")
        self.assertIn(["install", "-Dm644", launcher, "/usr/share/applications/herdr-app.desktop"],
                      [json.loads(c) for c in sudo_calls.read_text().splitlines()])

    def test_failed_core_download_is_retryable(self):
        self.fake("curl", FAKE_CURL)
        self.env["FAIL_DOWNLOAD"] = "https://releases.herdr.dev/core/install.sh"
        result = self.run_script("run_onchange_after_43-herdr.sh.tmpl", headless=True)
        self.assertNotEqual(result.returncode, 0)
        del self.env["FAIL_DOWNLOAD"]
        result = self.run_script("run_onchange_after_43-herdr.sh.tmpl", headless=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / ".local/bin/herdr-core").exists())

    def test_tailscale_ssh_is_linux_baseline_and_idempotent(self):
        self.fake("tailscale", FAKE_TAILSCALE)
        self.fake("sudo", FAKE_SUDO)
        state = Path(self.env["SSH_TEST_STATE"])
        result = self.run_script("run_onchange_after_24-tailscale-ssh.sh.tmpl", "mac")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(state.exists())
        for profile in ("wsl", "main"):
            state.unlink(missing_ok=True)
            result = self.run_script("run_onchange_after_24-tailscale-ssh.sh.tmpl", profile)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(state.exists(), profile)
        # A host that already enables SSH must not need sudo on later applies.
        (self.bin / "sudo").unlink()
        result = self.run_script("run_onchange_after_24-tailscale-ssh.sh.tmpl")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unreadable_tailscale_state_does_not_attempt_privileged_change(self):
        self.fake("tailscale", FAKE_TAILSCALE)
        self.fake("sudo", FAKE_SUDO)
        self.env["FAIL_PREFS"] = "1"
        result = self.run_script("run_onchange_after_24-tailscale-ssh.sh.tmpl")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(Path(self.env["SSH_TEST_STATE"]).exists())


class HerdrKeysTests(unittest.TestCase):
    def merge(self, original, profile="main"):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".sh") as script:
            script.write(render("dot_config/herdr-app/modify_keys.json.tmpl", profile))
            script.flush()
            return subprocess.run(["bash", script.name], input=original,
                                  text=True, capture_output=True)

    def test_fresh_install_preserves_platform_default_shortcuts(self):
        for profile, shortcut in (("main", "ctrl-shift-t"), ("mac", "cmd-t")):
            with self.subTest(profile=profile):
                result = self.merge("", profile)
                self.assertEqual(result.returncode, 0, result.stderr)
                keys = json.loads(result.stdout)
                self.assertEqual(keys["global"][shortcut],
                                 {"command": "tab.new", "args": {"focus": False}})
                self.assertEqual(keys["global"]["ctrl-s"], "mod.open:dotfiles-prefix")
                self.assertEqual(keys["terminal"]["ctrl-s"], "mod.open:dotfiles-prefix")

    def test_existing_shortcuts_are_preserved_and_reapply_converges(self):
        focused_tab = {"command": "tab.new", "args": {"focus": True}}
        original = json.dumps({"global": {"ctrl-b": "my.custom.command",
                                          "ctrl-shift-t": "tab.new", "alt-t": focused_tab},
                               "mod:editor": {"ctrl-s": "editor.save"}})
        result = self.merge(original)
        self.assertEqual(result.returncode, 0, result.stderr)
        keys = json.loads(result.stdout)
        self.assertEqual(keys["global"]["ctrl-b"], "my.custom.command")
        self.assertEqual(keys["global"]["ctrl-shift-t"],
                         {"command": "tab.new", "args": {"focus": False}})
        self.assertEqual(keys["global"]["alt-t"], focused_tab)
        self.assertEqual(keys["mod:editor"]["ctrl-s"], "editor.save")
        self.assertEqual(keys["mod:dotfiles-prefix"]["ctrl-s"], "dotfiles-prefix.send-prefix")
        reapplied = self.merge(result.stdout)
        self.assertEqual(reapplied.returncode, 0, reapplied.stderr)
        self.assertEqual(reapplied.stdout, result.stdout)

    def test_invalid_existing_file_is_not_silently_replaced(self):
        result = self.merge("{invalid")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
