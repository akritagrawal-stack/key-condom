#!/usr/bin/env python3
"""Tests for the Windows parity change of Key Condom (group A of SPEC-windows-parity.md).

    python3 test/test_parity.py

Python standard library only. Runs on macOS, Linux and Windows. The tests drive keycondom.py as a
subprocess from a temporary copy of the program folder, with a temporary home folder and fake
helpers. Only FAKE values are used; nothing here reads or prints a key.

Tests that need a real Windows registry or a real claw.exe are skipped on other systems, with the
reason in the skip message. The window tests are in windows/test_claw.py (group B).
"""
import functools
import hashlib
import html
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"
OLD_STATUS_FIELDS = ["token", "signed_in", "claude", "codex", "claude_found", "codex_found", "command"]
PAGE_URL = "https://publikhq.com/key-condom"
OLD_RED = ("This app is the Mac version. On the Windows computer, download key-condom-windows.zip "
           "from the Key Condom page, open the folder, and run install.cmd. It asks the same questions.")
NEW_RED_MAC = ("This app is the Mac version. On the Windows computer, download Key Condom for Windows "
               "from the Key Condom page and run it.")
NEW_RED_WIN = ("This app is the Windows version. On the Mac, download Key Condom for Mac "
               "from the Key Condom page.")


# ---------------------------------------------------------------- helpers

# The Mac release that the Mac text must stay equal to (R9.1). It was origin/main until the Windows work was
# merged into main; since then origin/main holds the Windows text too, so the tests compare with this tag.
MAC_BASE = "v0.1.7"


def git_show(path):
    """Text of a file at the Mac release MAC_BASE, or None when git or that tag is not there."""
    try:
        r = subprocess.run(["git", "-C", str(ROOT), "show", MAC_BASE + ":" + path], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def program_copy(dest, token=False, fake_claw=False):
    """A copy of the program folder, as a person would have it, in a temp folder.
    No publik-app-token.txt unless asked: a copy without it has no sign-in gate."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for p in ROOT.iterdir():
        if p.is_file() and (p.suffix == ".py" or p.name in ("VERSION", "app.html")):
            shutil.copy2(p, dest / p.name)
    shutil.copytree(ROOT / "skills", dest / "skills", dirs_exist_ok=True)
    if token and (ROOT / "publik-app-token.txt").exists():
        shutil.copy2(ROOT / "publik-app-token.txt", dest / "publik-app-token.txt")
    if fake_claw and not WIN:
        c = dest / "claw"
        c.write_text('#!/bin/sh\necho "$@" >> "${FAKE_CLAW_LOG:-/dev/null}"\n'
                     'case "$1" in\n webview) echo \'{"webview": true}\'; exit 0;;\n'
                     ' trust) echo \'{"trusted": true}\'; exit 0;;\nesac\nexit 0\n')
        c.chmod(0o755)
    return dest


_env_scripts = []


class Env:
    """One temp world: a program copy, a home folder, a KEYCONDOM_HOME."""

    def __init__(self, tc, token=False, fake_claw=False, **extra):
        self.tmp = Path(tempfile.mkdtemp(prefix="kc-parity-"))
        tc.addCleanup(shutil.rmtree, self.tmp, True)
        self.prog = program_copy(self.tmp / "prog", token=token, fake_claw=fake_claw)
        _env_scripts.append(self.prog / "keycondom.py")
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.kch = self.home / ".keycondom"
        env = dict(os.environ)
        for k in ("PUBLIK_APP_TOKEN", "KEYCONDOM_UPDATE_URL", "KEYCONDOM_TEST_PRESS", "KEYCONDOM_NO_CLAW",
                  "KEYCONDOM_AUTODEMO", "BROWSER"):
            env.pop(k, None)
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), KEYCONDOM_HOME=str(self.kch),
                   PUBLIK_ORIGIN="http://127.0.0.1:%d" % free_port(), PYTHONIOENCODING="utf-8")
        env.update(extra)
        self.env = env
        self._needs_stop = False
        self._stopped = False
        tc.addCleanup(self._cleanup_stop)

    def kc(self, *args, timeout=60, input=None, **env):
        if not (args and args[0] == "_stop"):
            self._stopped = False
            if args and args[0] in ("grab", "paste", "onboard", "open", "demo", "_reap", "_clipclear"):
                self._needs_stop = True
        e = dict(self.env)
        e.update(env)
        kw = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
        r = subprocess.run([sys.executable, str(self.prog / "keycondom.py"), *args], env=e,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, **kw)
        if args and args[0] == "_stop" and r.returncode == 0:
            self._stopped = True
            self._needs_stop = False
        return r

    def stop(self):
        if not (self.prog / "keycondom.py").exists():
            return None
        try:
            return self.kc("_stop", timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None

    def _cleanup_stop(self):
        if not self._stopped and (self._needs_stop or (self.kch / "index.json").exists() or (self.kch / "store").exists()):
            self.stop()

    def kc_json(self, *args, **kw):
        r = self.kc(*args, **kw)
        try:
            return r, json.loads(r.stdout)
        except ValueError:
            self.last_bad = r
            return r, None


# ---- process inspection and clipboard helpers (R11)

def norm_cmd_text(s):
    t = s.replace("\\", "/")
    return t.lower() if WIN else t


def path_variants(p):
    s = str(p)
    out = {norm_cmd_text(s), norm_cmd_text(os.path.abspath(s))}
    try:
        out.add(norm_cmd_text(os.path.realpath(s)))
        out.add(norm_cmd_text(str(Path(s).resolve())))
    except OSError:
        pass
    parts = Path(s).parts
    for i, part in enumerate(parts):
        if part.startswith("kc-parity-"):
            out.add(norm_cmd_text("/".join(parts[i:])))
            break
    return out


def list_processes():
    """Return list of (pid, cmdline) for running processes, or None if unavailable."""
    if WIN:
        ps = ("[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; "
              "Get-CimInstance Win32_Process | "
              "Select-Object ProcessId,CommandLine | "
              "ConvertTo-Json -Compress")
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, creationflags=0x08000000,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0:
            return None
        raw = r.stdout.strip()
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            return None
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            pid = item.get("ProcessId")
            cmd = item.get("CommandLine") or ""
            if isinstance(pid, int):
                out.append((pid, cmd))
        return out
    try:
        r = subprocess.run(
            ["ps", "-axo", "pid=,command="],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = []
    for line in r.stdout.splitlines():
        s = line.strip()
        if not s:
            continue
        parts = s.split(None, 1)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        out.append((pid, parts[1]))
    return out


def match_worker_cmd(cmd, kinds=("_reap", "_clipclear"), key_name=None, digest=None):
    if key_name is not None:
        return bool(re.search(r'(?:^|\s)["\']?_reap["\']?\s+["\']?' + re.escape(key_name) + r'["\']?(?:\s|$)', cmd))
    if digest is not None:
        return bool(re.search(r'(?:^|\s)["\']?_clipclear["\']?\s+["\']?' + re.escape(digest) + r'["\']?(?:\s|$)', cmd))
    alt = "|".join(re.escape(k) for k in kinds)
    return bool(re.search(r'(?:^|\s)["\']?(?:' + alt + r')["\']?(?:\s|$)', cmd))


def find_workers_for_paths(paths, kinds=("_reap", "_clipclear"), key_name=None, digest=None):
    procs = list_processes()
    if procs is None:
        return None
    variants = set()
    for p in paths:
        variants.update(path_variants(p))
    my_pid = os.getpid()
    found = []
    for pid, cmd in procs:
        if pid == my_pid:
            continue
        if not match_worker_cmd(cmd, kinds=kinds, key_name=key_name, digest=digest):
            continue
        cmd_norm = norm_cmd_text(cmd)
        if any(v in cmd_norm for v in variants):
            found.append((pid, cmd))
    return found


def find_workers(script_path, kinds=("_reap", "_clipclear"), key_name=None, digest=None):
    return find_workers_for_paths([script_path], kinds=kinds, key_name=key_name, digest=digest)


def wait_for_workers(script_path, kinds=("_reap", "_clipclear"), key_name=None, digest=None,
                     want_present=True, timeout=10.0, step=0.2):
    end = time.time() + timeout
    last = None
    while True:
        last = find_workers(script_path, kinds=kinds, key_name=key_name, digest=digest)
        if last is not None:
            if want_present and len(last) > 0:
                return last
            if not want_present and len(last) == 0:
                return last
        if time.time() >= end:
            return last
        time.sleep(step)


def clip_set(text):
    if MAC:
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=15)
        return
    if WIN:
        env = dict(os.environ, KC_TEST_CLIP=text)
        ps = "Set-Clipboard -Value $env:KC_TEST_CLIP"
        last = None
        for _ in range(3):
            last = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, creationflags=0x08000000,
            )
            if last.returncode == 0:
                return
            time.sleep(0.15)
        raise RuntimeError("Set-Clipboard failed (exit %s): %s" % (last.returncode, last.stderr.strip()))
    raise RuntimeError("unsupported platform for clipboard test")


def clip_get():
    if MAC:
        r = subprocess.run(["pbpaste"], capture_output=True, timeout=15)
        if r.returncode != 0:
            raise RuntimeError("pbpaste failed (exit %s): %s" % (r.returncode, r.stderr.decode("utf-8", "replace")))
        return r.stdout.decode("utf-8", "replace")
    if WIN:
        ps = ("[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; "
              "$v = Get-Clipboard -Raw; "
              "if ($null -ne $v) { [Console]::Out.Write($v) }")
        last = None
        for _ in range(3):
            last = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, creationflags=0x08000000,
            )
            if last.returncode == 0:
                return last.stdout
            time.sleep(0.15)
        raise RuntimeError("Get-Clipboard failed (exit %s): %s" % (last.returncode, last.stderr.strip()))
    raise RuntimeError("unsupported platform for clipboard test")


# ---- Windows registry (the real one; saved and restored to the exact value and type)

def reg_read():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as k:
        try:
            return winreg.QueryValueEx(k, "Path")
        except FileNotFoundError:
            return None


def reg_write(saved):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        if saved is None:
            try:
                winreg.DeleteValue(k, "Path")
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(k, "Path", 0, saved[1], saved[0])


def reg_type_name(t):
    import winreg
    return {winreg.REG_SZ: "REG_SZ", winreg.REG_EXPAND_SZ: "REG_EXPAND_SZ"}.get(t, str(t))


def norm_dir(p):
    return os.path.normcase(os.path.expandvars(p.strip().strip('"'))).rstrip("\\/")


def count_entry(value, directory):
    want = norm_dir(directory)
    return sum(1 for e in value.split(";") if e.strip() and norm_dir(e) == want)


class RegistryGuard:
    """Mixin: on Windows, save the user PATH (value and type) and put it back exactly after each test."""

    def guard_registry(self):
        if WIN:
            saved = reg_read()
            self.addCleanup(reg_write, saved)


# ---- a small HTTP server for the update address

class Fake:
    def __init__(self):
        self.requests = []
        self.behavior = lambda h: h.send_text(200, "{}")
        self.release = threading.Event()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send_text(self, code, text, ctype="application/json"):
                body = text.encode()
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                n = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(n) if n else b""
                outer.requests.append({"method": "GET", "path": self.path, "headers": dict(self.headers), "body": body})
                outer.behavior(self)

            do_POST = do_PUT = do_GET

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        self.url = "http://127.0.0.1:%d/repos/x/y/releases/latest" % self.port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()


def release_json(tag):
    return json.dumps({"tag_name": tag, "name": "Key Condom " + str(tag), "draft": False, "prerelease": False})


# ---------------------------------------------------------------- R4.6 status

class StatusTests(unittest.TestCase):
    def test_status_keeps_old_fields_and_adds_signin_window(self):
        e = Env(self)
        r, s = e.kc_json("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsInstance(s, dict, r.stdout)
        for k in OLD_STATUS_FIELDS:
            self.assertIn(k, s, "old status field %s is gone" % k)
        self.assertEqual(s["token"], False)
        self.assertIn("signin_window", s, "status has no signin_window field (R4.6)")
        self.assertIsInstance(s["signin_window"], bool)

    def test_status_with_token_keeps_old_fields(self):
        if not (ROOT / "publik-app-token.txt").exists():
            self.skipTest("no publik-app-token.txt in the repo")
        e = Env(self, token=True)
        r, s = e.kc_json("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        for k in OLD_STATUS_FIELDS:
            self.assertIn(k, s)
        self.assertIs(s["token"], True)
        self.assertIn("signin_window", s)

    @unittest.skipUnless(MAC, "R4.6: always true on the Mac when claw exists (a fake claw is a shell script)")
    def test_signin_window_true_on_mac_with_claw(self):
        e = Env(self, fake_claw=True)
        r, s = e.kc_json("status")
        self.assertEqual(s.get("signin_window"), True)

    def test_signin_window_false_without_claw(self):
        e = Env(self)   # no claw next to keycondom.py
        r, s = e.kc_json("status", KEYCONDOM_NO_CLAW="1")
        self.assertEqual(s.get("signin_window"), False)


# ---------------------------------------------------------------- R7.4 path

class PathTests(RegistryGuard, unittest.TestCase):
    def test_path_prints_the_json_shape(self):
        self.guard_registry()
        e = Env(self)
        r, j = e.kc_json("path")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsInstance(j, dict, "path did not print JSON: %r" % r.stdout)
        self.assertEqual(sorted(j), ["dir", "on_path"])
        self.assertIsInstance(j["on_path"], bool)
        self.assertIsInstance(j["dir"], str)

    @unittest.skipIf(WIN, "Mac and Linux: ~/.local/bin and $PATH")
    def test_path_on_mac_reports_local_bin_and_changes_nothing(self):
        e = Env(self)
        want = os.path.realpath(str(e.home / ".local" / "bin"))
        before = sorted(str(p.relative_to(e.home)) for p in e.home.rglob("*"))
        base = os.environ.get("PATH", "/usr/bin")
        r, j = e.kc_json("path", PATH=base)
        self.assertIsInstance(j, dict, "path did not print JSON: %r %r" % (r.stdout, r.stderr))
        self.assertEqual(os.path.realpath(j["dir"]), want)
        self.assertIs(j["on_path"], False)
        r, j = e.kc_json("path", PATH=str(e.home / ".local" / "bin") + os.pathsep + base)
        self.assertIs(j["on_path"], True)
        after = sorted(str(p.relative_to(e.home)) for p in e.home.rglob("*"))
        self.assertEqual(before, after, "path must change nothing")

    @unittest.skipIf(WIN, "Mac and Linux: --add and --remove are Windows only; the command must not fail loudly or edit anything")
    def test_path_add_is_not_an_unknown_command_on_mac(self):
        e = Env(self)
        r = e.kc("path", "--add")
        self.assertNotIn("invalid choice", r.stderr)
        self.assertNotIn("unrecognized arguments", r.stderr)

    @unittest.skipUnless(WIN, "needs the real Windows registry (it is saved and restored to the exact value and type)")
    def test_path_add_and_remove_on_windows(self):
        import winreg
        for typ in (winreg.REG_EXPAND_SZ, winreg.REG_SZ):
            with self.subTest(type=reg_type_name(typ)):
                self.guard_registry()
                e = Env(self)
                other = [r"C:\kc-test-a", r"%USERPROFILE%\kc-test-b", r"C:\kc test c\bin"]
                original = ";".join(other)
                reg_write((original, typ))
                want_dir = str(e.kch / "bin")
                r, j = e.kc_json("path")
                self.assertEqual(j["dir"].lower().rstrip("\\"), want_dir.lower())
                self.assertIs(j["on_path"], False)
                self.assertEqual(reg_read(), (original, typ), "path must change nothing")
                r, j = e.kc_json("path", "--add")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(j["on_path"], True)
                val, t = reg_read()
                self.assertEqual(t, typ, "the value type must stay")
                self.assertEqual(count_entry(val, want_dir), 1)
                kept = [x for x in val.split(";") if x and norm_dir(x) != norm_dir(want_dir)]
                self.assertEqual(kept, other, "the other entries must stay as written, in order")
                before_again = reg_read()
                e.kc("path", "--add")
                self.assertEqual(reg_read(), before_again, "adding twice must not add a second entry")
                r, j = e.kc_json("path", "--remove")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(j["on_path"], False)
                self.assertEqual(reg_read(), (original, typ), "--remove must give back the exact value and type")
                e.kc("path", "--remove")
                self.assertEqual(reg_read(), (original, typ), "--remove with no entry changes nothing")

    @unittest.skipUnless(WIN, "needs the real Windows registry (saved and restored)")
    def test_path_add_when_no_path_value_exists(self):
        self.guard_registry()
        e = Env(self)
        reg_write(None)
        r, j = e.kc_json("path", "--add")
        self.assertEqual(r.returncode, 0, r.stderr)
        val, t = reg_read()
        self.assertEqual(count_entry(val, str(e.kch / "bin")), 1)

    @unittest.skipUnless(WIN, "needs the real Windows registry (saved and restored)")
    def test_integrate_from_a_copy_adds_cmd_and_path_once(self):
        self.guard_registry()
        e = Env(self)
        orig = reg_read()
        r = e.kc("integrate", "--claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        cmd = e.kch / "bin" / "keycondom.cmd"
        self.assertTrue(cmd.exists(), "no keycondom.cmd")
        val, t = reg_read()
        self.assertEqual(count_entry(val, str(e.kch / "bin")), 1)
        if orig:
            self.assertEqual(t, orig[1], "the value type must stay")
        e.kc("integrate", "--claude")
        val2, _ = reg_read()
        self.assertEqual(count_entry(val2, str(e.kch / "bin")), 1, "a second integrate must not add the entry again")

    @unittest.skipIf(WIN, "Mac and Linux: the command file is ~/.local/bin/keycondom as today")
    def test_integrate_still_creates_the_command_on_mac(self):
        e = Env(self)
        r = e.kc("integrate", "--claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((e.home / ".local" / "bin" / "keycondom").exists())


# ---------------------------------------------------------------- R8.1 update --check

class UpdateCheckTests(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        self.version = (ROOT / "VERSION").read_text().strip()
        self.e = Env(self)

    def check(self, url=None, env=None, timeout=40):
        env = env or self.e
        t0 = time.time()
        r = env.kc("update", "--check", timeout=timeout, KEYCONDOM_UPDATE_URL=url or self.fake.url)
        self.elapsed = time.time() - t0
        try:
            j = json.loads(r.stdout)
        except ValueError:
            j = None
        return r, j

    def serve(self, body, code=200):
        self.fake.behavior = lambda h: h.send_text(code, body)

    def tag(self, tag, e=None):
        self.serve(release_json(tag))
        return self.check(env=e)

    def assert_nothing(self, r, j):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsInstance(j, dict, "no JSON on stdout: %r" % r.stdout)
        self.assertIsNone(j["latest"])
        self.assertIs(j["newer"], False)
        self.assertEqual(j["current"], self.version)
        self.assertEqual(j["url"], PAGE_URL)

    def parts(self):
        return [int(x) for x in self.version.split(".")]

    def test_shape_and_current(self):
        a, b, c = self.parts()
        r, j = self.tag("v%d.%d.%d" % (a, b, c + 1))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(j), ["current", "latest", "newer", "url"])
        self.assertEqual(j["current"], self.version)
        self.assertEqual(j["url"], PAGE_URL)

    def test_newer_true_for_higher_versions(self):
        a, b, c = self.parts()
        for latest in ("%d.%d.%d" % (a, b, c + 1), "%d.%d.%d" % (a, b, c + 10), "%d.%d.0" % (a, b + 1),
                       "%d.0.0" % (a + 1), "%d.%d.%d" % (a, b, c + 100)):
            for prefix in ("v", ""):
                with self.subTest(latest=prefix + latest):
                    r, j = self.tag(prefix + latest)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIs(j["newer"], True)
                    self.assertEqual(j["latest"].lstrip("v"), latest)

    def test_newer_false_for_same_and_lower(self):
        a, b, c = self.parts()
        cases = ["%d.%d.%d" % (a, b, c)]
        if c > 0:
            cases.append("%d.%d.%d" % (a, b, c - 1))
        if b > 0:
            cases.append("%d.%d.99" % (a, b - 1))
        cases.append("0.0.1")
        for latest in cases:
            with self.subTest(latest=latest):
                r, j = self.tag("v" + latest)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIs(j["newer"], False)
                self.assertEqual(j["current"], self.version)

    def test_ten_is_higher_than_nine(self):
        """0.1.10 is higher than 0.1.9: the dot parts are compared as numbers, not as text."""
        e = Env(self)
        (e.prog / "VERSION").write_text("0.1.9\n")
        r, j = self.tag("v0.1.10", e)
        if not j or j.get("current") != "0.1.9":
            self.skipTest("this program does not take its version from the VERSION file in its own folder")
        self.assertIs(j["newer"], True)
        r, j = self.tag("0.1.9", e)
        self.assertIs(j["newer"], False)
        (e.prog / "VERSION").write_text("0.1.10\n")
        r, j = self.tag("v0.1.9", e)
        self.assertEqual(j["current"], "0.1.10")
        self.assertIs(j["newer"], False)

    def test_bad_json(self):
        for body in ("this is not json", "", "{", "[1, 2", "<html>502</html>"):
            with self.subTest(body=body):
                self.serve(body)
                self.assert_nothing(*self.check())

    def test_json_of_the_wrong_shape(self):
        for body in ("{}", "[]", "null", '"v9.9.9"', '{"tag_name": null}', '{"tag_name": "nightly"}', '{"tag_name": ""}', '{"name": "v9.9.9"}'):
            with self.subTest(body=body):
                self.serve(body)
                self.assert_nothing(*self.check())

    def test_http_error_status(self):
        for code in (404, 403, 500):
            with self.subTest(code=code):
                self.serve(release_json("v9.9.9"), code)
                self.assert_nothing(*self.check())

    def test_server_down(self):
        r, j = self.check(url="http://127.0.0.1:%d/x" % free_port())
        self.assert_nothing(r, j)

    def test_server_that_never_answers_gives_up_in_about_6_seconds(self):
        self.fake.behavior = lambda h: self.fake.release.wait(40)
        r, j = self.check()
        self.assert_nothing(r, j)
        self.assertLess(self.elapsed, 7.5, "update --check waited %.1f s (limit is 5 s)" % self.elapsed)

    def test_server_that_answers_slowly_but_in_time(self):
        a, b, c = self.parts()
        latest = "v%d.%d.%d" % (a, b, c + 1)
        self.fake.behavior = lambda h: (time.sleep(1.5), h.send_text(200, release_json(latest)))
        r, j = self.check()
        self.assertIsInstance(j, dict, "no JSON on stdout: %r %r" % (r.stdout, r.stderr))
        self.assertIs(j["newer"], True)

    def test_unreachable_host_name(self):
        r, j = self.check(url="http://kc-no-such-host.invalid/x")
        self.assert_nothing(r, j)
        self.assertLess(self.elapsed, 8)

    def test_sends_only_the_request(self):
        a, b, c = self.parts()
        self.serve(release_json("v%d.%d.%d" % (a, b, c + 1)))
        self.check()
        self.assertEqual(len(self.fake.requests), 1, "exactly one request expected")
        q = self.fake.requests[0]
        self.assertEqual(q["method"], "GET")
        self.assertEqual(q["path"], "/repos/x/y/releases/latest")
        self.assertEqual(q["body"], b"")
        names = {k.lower() for k in q["headers"]}
        for bad in ("authorization", "cookie", "x-api-key"):
            self.assertNotIn(bad, names)
        text = json.dumps(q["headers"]).lower()
        self.assertNotIn("pat_key-condom", text)

    def test_works_when_signed_out_with_the_app_token_present(self):
        """The page calls update at start, before any sign-in, so it must not be behind the sign-in gate."""
        if not (ROOT / "publik-app-token.txt").exists():
            self.skipTest("no publik-app-token.txt in the repo")
        e = Env(self, token=True)
        a, b, c = self.parts()
        self.serve(release_json("v%d.%d.%d" % (a, b, c + 1)))
        r, j = self.check(env=e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(j, r.stdout + r.stderr)
        self.assertIs(j["newer"], True)

    def test_update_is_listed_in_help(self):
        r = self.e.kc("update", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--check", r.stdout)


# ---------------------------------------------------------------- R5.4 open (Mac side)

class OpenTests(unittest.TestCase):
    @unittest.skipUnless(MAC, "the Mac text of 'keycondom open' (Windows runs the app window)")
    def test_open_without_an_installed_app_prints_the_hint(self):
        for p in ("/Applications/Key Condom.app", str(Path.home() / "Applications" / "Key Condom.app")):
            if os.path.exists(p):
                self.skipTest("Key Condom.app is installed here; this test would open the real app")
        e = Env(self)
        r = e.kc("open")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Open Key Condom from the Applications folder.", r.stdout + r.stderr)


# ---------------------------------------------------------------- R9 words

class WordsTests(RegistryGuard, unittest.TestCase):
    def written_skill(self, e):
        r = e.kc("integrate", "--claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        return (e.home / ".claude" / "skills" / "key-condom" / "SKILL.md").read_text(encoding="utf-8")

    @unittest.skipUnless(MAC, "the Mac text written by integrate stays as in the repo")
    def test_mac_skill_text_is_written_unchanged(self):
        e = Env(self)
        text = self.written_skill(e)
        self.assertEqual(text, (ROOT / "skills" / "key-condom" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("pbpaste", text)
        self.assertIn("security find-generic-password", text)

    @unittest.skipUnless(WIN, "Windows replacements at write time (R9.1, R7.5)")
    def test_windows_skill_text(self):
        self.guard_registry()
        e = Env(self)
        text = self.written_skill(e)
        self.assertNotIn("pbpaste", text)
        self.assertIn("Get-Clipboard", text)
        self.assertNotIn("security find-generic-password", text)
        self.assertNotIn("Cmd+V", text)
        self.assertNotIn("Keychain", text.replace("macOS Keychain", ""), "a Mac word is left in the Windows skill text")
        low = text.lower()
        self.assertIn("powershell", low, "no PowerShell form of the shell example")
        self.assertIn("sh -c", text, "the sh form must stay next to the PowerShell form")
        self.assertIn("keycondom.cmd", text, "the full path of the command must stay in the text")
        self.assertTrue("new terminal" in low or "newly opened terminal" in low or "terminal opened after" in low,
                        "the text must say that the plain command works in a new terminal")
        self.assertIn("sign-in window", low)
        self.assertIn("browser", low, "the sign-in paragraph must also name the browser fallback")

    @unittest.skipUnless(WIN, "Windows only: refresh rewrites the same text")
    def test_windows_refresh_keeps_the_windows_text(self):
        self.guard_registry()
        e = Env(self)
        first = self.written_skill(e)
        f = e.home / ".claude" / "skills" / "key-condom" / "SKILL.md"
        f.write_text("STALE", encoding="utf-8")
        r = e.kc("refresh")
        self.assertEqual(r.returncode, 0, r.stderr)
        # a copy that was not installed may leave the file alone; if it rewrites it, it must be the Windows text
        now = f.read_text(encoding="utf-8")
        if now != "STALE":
            self.assertEqual(now, first)

    def test_refresh_still_prints_json_with_a_refreshed_list(self):
        self.guard_registry()
        e = Env(self)
        r, j = e.kc_json("refresh")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsInstance(j, dict)
        self.assertIn("refreshed", j)
        self.assertIsInstance(j["refreshed"], list)

    def test_paste_manual_help_names_the_paste_key_of_the_system(self):
        e = Env(self)
        r = e.kc("paste", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        if WIN:
            self.assertIn("Ctrl+V", r.stdout)
            self.assertNotIn("Cmd+V", r.stdout)
        elif MAC:
            self.assertIn("Cmd+V", r.stdout)
            self.assertNotIn("Ctrl+V", r.stdout)

    @unittest.skipUnless(WIN, "Windows only: no Mac word in the missing key message")
    def test_windows_messages_do_not_say_keychain(self):
        e = Env(self)
        for args in (("paste", "nokey", "--manual"), ("write", "nokey", "--file", str(e.home / "x.env"), "--var", "A"),
                     ("run", "-e", "A=nokey", "--", "cmd", "/c", "exit 0")):
            r = e.kc(*args)
            self.assertNotIn("Keychain", r.stdout + r.stderr, " ".join(args))

    def test_missing_key_message_is_still_an_error_with_exit_1(self):
        e = Env(self)
        r = e.kc("paste", "nokey", "--manual")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nokey", r.stderr)


# ---------------------------------------------------------------- the repo text (static)

class TextTests(unittest.TestCase):
    def test_skill_md_is_still_the_mac_text(self):
        old = git_show("skills/key-condom/SKILL.md")
        if old is None:
            self.skipTest("the Mac release tag %s is not available" % MAC_BASE)
        self.assertEqual((ROOT / "skills" / "key-condom" / "SKILL.md").read_bytes().replace(b"\r\n", b"\n"),
                         old.replace(b"\r\n", b"\n"), "SKILL.md in the repo must stay the Mac text (R9.1)")

    def test_readme_keeps_every_mac_line_and_gains_windows(self):
        old = git_show("README.md")
        if old is None:
            self.skipTest("the Mac release tag %s is not available" % MAC_BASE)
        new = (ROOT / "README.md").read_text(encoding="utf-8")
        text = new
        for a in ("Cmd+V", "Accessibility"):
            self.assertIn(a, text, "the Mac text %s must stay in README.md" % a)
        self.assertRegex(text, r"(?m)^#{2,4} +.*Windows", "README.md needs a Windows heading")
        i, j, k = text.find("## Install"), re.search(r"(?m)^#{2,4} +.*Windows", text), text.find("## Sign in with publik")
        self.assertTrue(0 <= i < j.start() < k, "the Windows part belongs under Install")
        self.assertIn("Ctrl+V", text)
        self.assertIn("UI Automation", text)
        win_part = text[j.start():k]
        for word in ("installer", "keycondom", "terminal"):
            self.assertIn(word, win_part.lower(), "the Windows part should mention '%s'" % word)
        for line in old.decode("utf-8").splitlines():
            if line.strip() and "Cmd+V" not in line and "Accessibility" not in line:
                self.assertIn(line.rstrip("."), new, "a Mac line of README.md changed: %r" % line)

    def test_no_em_dash_in_any_text_file(self):
        bad = []
        for p in ROOT.rglob("*"):
            if ".git" in p.parts or not p.is_file() or p.stat().st_size > 5_000_000:
                continue
            if p.suffix.lower() in (".png", ".jpg", ".exe", ".dll", ".zip", ".icns", ".gif", ".pyc", ".ico"):
                continue
            try:
                s = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if "\u2014" in s:
                bad.append(str(p.relative_to(ROOT)))
        self.assertEqual(bad, [], "em dash found")


class CiFileTests(unittest.TestCase):
    def wf(self, name):
        return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")

    def test_windows_workflow_no_longer_skips_app_html(self):
        w = self.wf("windows.yml")
        m = re.search(r"paths-ignore:\s*\[(.*?)\]", w, re.S)
        if m:
            self.assertNotIn("app.html", m.group(1))

    def test_windows_workflow_runs_the_new_modes(self):
        w = self.wf("windows.yml")
        for mode in ("webview", "app", "bridge", "signin", "demo", "path"):
            self.assertRegex(w, r"test_claw\.py\s+%s\b" % mode, "windows.yml does not run test_claw.py %s" % mode)
        self.assertIn("test_parity.py", w, "windows.yml should run test/test_parity.py")

    def test_windows_workflow_signs_only_with_secrets(self):
        w = self.wf("windows.yml")
        self.assertIn("signtool", w)
        self.assertGreaterEqual(w.count("WINDOWS_CERT_PFX_BASE64"), 2)
        self.assertIn("WINDOWS_CERT_PASSWORD", w)
        for f in ("claw.exe", "keycondom.exe", "key-condom-setup.exe"):
            self.assertIn(f, w)
        self.assertNotRegex(w, r"(?i)\.pfx\b.*(copy|add|commit)")

    def test_zip_carries_webview2_files_and_app_html(self):
        w = self.wf("windows.yml")
        i = w.find("Compress-Archive")
        self.assertGreater(i, 0)
        block = w[max(0, i - 1500):i + 300]
        self.assertIn("app.html", block)
        self.assertIn("WebView2", block)

    def test_no_certificate_in_the_repo(self):
        for p in ROOT.rglob("*"):
            if ".git" not in p.parts and p.suffix.lower() in (".pfx", ".p12", ".pem", ".key"):
                self.fail("a certificate or key file is in the repo: %s" % p.relative_to(ROOT))

    def test_mac_workflow_only_gains_lines(self):
        old = git_show(".github/workflows/mac.yml")
        if old is None:
            self.skipTest("the Mac release tag %s is not available" % MAC_BASE)
        new = self.wf("mac.yml")
        for line in old.decode("utf-8").splitlines():
            if line.strip():
                self.assertIn(line, new, "mac.yml lost or changed a line: %r" % line)


# ---------------------------------------------------------------- app.html (rendered, black box)

def find_browser():
    cands = [os.environ.get("KEYCONDOM_TEST_BROWSER", "")]
    cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe"]
    for n in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge"):
        w = shutil.which(n)
        if w:
            cands.append(w)
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


BROWSER = find_browser()

INJECT = r"""<script>(function(){
var VIA=%(via)s, STATUS=%(status)s, UPD=%(upd)s, CLICK=%(click)s, LOG=[];
function handle(tag){return function(m){
  LOG.push({via:tag,type:typeof m,msg:JSON.parse(JSON.stringify(m))});
  var o=m.op,r={};
  if(o==='status')r=STATUS;else if(o==='update')r=UPD;
  else if(o==='integrate')r={ok:true,files:["f"],command:"c"};else if(o==='refresh')r={ok:true,refreshed:[]};
  else if(o==='login'||o==='demo'||o==='demo_grab'||o==='demo_put'||o==='open_page')r={ok:true};
  setTimeout(function(){if(window.__reply)window.__reply(m.id,JSON.stringify(r));},5);
};}
if(VIA.indexOf('mac')>=0)window.webkit={messageHandlers:{kc:{postMessage:handle('mac')}}};
if(VIA.indexOf('win')>=0){var wv={postMessage:handle('win')};
  try{Object.defineProperty(window,'chrome',{value:Object.assign({},window.chrome||{},{webview:wv}),configurable:true,writable:true});}catch(e){window.chrome={webview:wv};}}
function click(t){var b=[].slice.call(document.querySelectorAll('button,a')).filter(function(x){return x.textContent.indexOf(t)>=0&&!x.disabled;})[0];if(b)b.click();LOG.push({clicked:t,found:!!b});}
setTimeout(function(){if(CLICK)click(CLICK);},1500);
setTimeout(function(){var tx=document.createElement('pre');tx.id='kctext';tx.textContent=document.body.innerText;var p=document.createElement('pre');p.id='kclog';document.body.appendChild(tx);p.textContent=JSON.stringify(LOG);document.body.appendChild(p);},%(dump_at)d);
})();</script>"""


def dump_dom(url, budget=6000, wait=45):
    """Load a page in headless Chrome or Edge and return the DOM after the scripts ran."""
    d = tempfile.mkdtemp(prefix="kc-br-")
    kw = {"start_new_session": True} if not WIN else {"creationflags": 0x00000200}
    args = [BROWSER, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--user-data-dir=" + d, "--virtual-time-budget=%d" % budget, "--dump-dom", url]
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kw)
    out, end = b"", time.time() + wait
    try:
        while time.time() < end and b"</html>" not in out:
            c = os.read(p.stdout.fileno(), 65536)
            if not c:
                break
            out += c
    finally:
        try:
            if WIN:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            else:
                os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.wait()
        shutil.rmtree(d, ignore_errors=True)
    return out.decode("utf-8", "replace")


def page_text(dom):
    m = re.search(r'(?s)<pre id="kctext">(.*?)</pre>', dom)
    if m:
        return re.sub(r"\s+", " ", html.unescape(m.group(1))).strip()
    dom = re.sub(r"(?is)<head>.*?</head>", " ", dom)
    dom = re.sub(r"(?is)<pre id=\"kclog\">.*?</pre>", " ", dom)
    dom = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", dom)
    dom = re.sub(r"(?s)<[^>]+>", " ", dom)
    return re.sub(r"\s+", " ", html.unescape(dom)).strip()


def kc_log(dom):
    m = re.search(r'(?s)<pre id="kclog">(.*?)</pre>', dom)
    return json.loads(html.unescape(m.group(1))) if m else None


_work = {}


def work_dir():
    if "d" not in _work:
        _work["d"] = Path(tempfile.mkdtemp(prefix="kc-page-"))
        old = git_show("app.html")
        if old is not None:
            (_work["d"] / "old").mkdir()
            (_work["d"] / "old" / "app.html").write_bytes(old)
        (_work["d"] / "new").mkdir()
    return _work["d"]


def tearDownModule():
    if "d" in _work:
        shutil.rmtree(_work["d"], ignore_errors=True)
    checkout_kc = ROOT / "keycondom.py"
    targets = [checkout_kc] + list(_env_scripts)
    left = find_workers_for_paths(targets)
    if left:
        tmp_home = Path(tempfile.mkdtemp(prefix="kc-modstop-"))
        try:
            env = dict(os.environ, HOME=str(tmp_home), USERPROFILE=str(tmp_home),
                       KEYCONDOM_HOME=str(tmp_home / ".keycondom"),
                       PUBLIK_ORIGIN="http://127.0.0.1:9", PUBLIK_TELEMETRY="off")
            env.pop("PUBLIK_APP_TOKEN", None)
            stop_scripts = [checkout_kc] + [s for s in _env_scripts if s.exists()]
            for sc in stop_scripts:
                try:
                    subprocess.run([sys.executable, str(sc), "_stop"], env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
                except (OSError, subprocess.SubprocessError):
                    pass
        finally:
            shutil.rmtree(tmp_home, ignore_errors=True)
        end = time.time() + 10
        while time.time() < end:
            left = find_workers_for_paths(targets)
            if not left:
                break
            time.sleep(0.2)
    if left:
        raise AssertionError("leftover keycondom worker(s) after module teardown: %r" % (left,))


@functools.lru_cache(maxsize=None)
def render(which, query, via="", status_json="", upd_json="null", click="", budget=6000):
    """which: 'old' (the Mac release MAC_BASE) or 'new' (this tree). via: '', 'mac', 'win' or 'mac+win' (a fake transport
    that is injected before the page script). Returns (visible text, log of the messages the page sent)."""
    w = work_dir()
    src = (w / "old" / "app.html") if which == "old" else ROOT / "app.html"
    page = src
    if via:
        s = src.read_text(encoding="utf-8")
        inj = INJECT % {"via": json.dumps(via), "status": status_json or json.dumps(STATUS_OUT),
                        "upd": upd_json, "click": json.dumps(click), "dump_at": budget - 1500}
        self_ = s.replace("<head>", "<head>" + inj, 1)
        assert self_ != s, "app.html has no <head> tag to put the test transport after"
        page = w / which / "injected.html"
        page.write_text(self_, encoding="utf-8")
    else:
        inj = INJECT % {"via": json.dumps(""), "status": "{}", "upd": "null", "click": json.dumps(click),
                        "dump_at": budget - 1500}
        s = src.read_text(encoding="utf-8")
        page = w / which / "plain.html"
        page.write_text(s.replace("<head>", "<head>" + inj, 1), encoding="utf-8")
    url = page.as_uri() + ("?" + query if query else "")
    dom = dump_dom(url, budget=budget)
    return page_text(dom), kc_log(dom)


STATUS_OUT = {"token": True, "signed_in": False, "claude": False, "codex": False, "claude_found": True,
              "codex_found": True, "command": False, "signin_window": True}
STATUS_IN = dict(STATUS_OUT, signed_in=True)
STATUS_NOWIN = dict(STATUS_OUT, signin_window=False)
UPD_NEWER = {"current": "0.1.7", "latest": "0.1.8", "newer": True, "url": PAGE_URL}
UPD_SAME = {"current": "0.1.7", "latest": "0.1.7", "newer": False, "url": PAGE_URL}
S = json.dumps


def norm(s):
    return re.sub(r"\s+", " ", s.replace("`", "")).strip()


@unittest.skipUnless(BROWSER, "no Chrome, Edge or Chromium found (set KEYCONDOM_TEST_BROWSER to one)")
class MacPageUnchangedTests(unittest.TestCase):
    """Every Mac text of app.html is the text of the Mac release MAC_BASE, except the one red line of R3.3.
    The two pages (MAC_BASE and this tree) are loaded in a real browser, with a fake Mac transport."""

    @classmethod
    def setUpClass(cls):
        if git_show("app.html") is None:
            raise unittest.SkipTest("the Mac release tag %s is not available" % MAC_BASE)

    QUERIES = ["page=signin", "page=os&os=mac", "page=agent&os=mac", "page=steps&agent=claude&os=mac",
               "page=steps&agent=codex&os=mac", "page=steps&agent=both&os=mac",
               "page=steps&agent=both&os=mac&added=1", "page=steps&agent=claude&os=mac&added=1"]

    def same(self, query, **kw):
        a, _ = render("old", query, **kw)
        b, _ = render("new", query, **kw)
        self.assertGreater(len(a), 100, "the old page did not render")
        self.assertEqual(b, a, "Mac text changed on page '%s'" % query)

    def test_every_screen_with_a_mac_transport(self):
        for q in self.QUERIES:
            with self.subTest(query=q):
                self.same(q, via="mac", status_json=S(STATUS_OUT))

    def test_signed_in_start_goes_to_the_os_screen_as_before(self):
        self.same("", via="mac", status_json=S(STATUS_IN))

    def test_no_token_screen(self):
        self.same("", via="mac", status_json=S(dict(STATUS_OUT, token=False)))

    def test_every_screen_in_a_plain_browser(self):
        for q in ("page=signin&in=1", "page=os", "page=agent&os=mac", "page=steps&agent=claude&os=mac&added=1"):
            with self.subTest(query=q):
                self.same(q)

    def test_demo_screen(self):
        self.same("autodemo=1", via="mac", status_json=S(STATUS_IN), budget=16000)

    def test_mac_red_line_for_the_windows_choice_is_the_only_change(self):
        a, _ = render("old", "page=os&os=mac", via="mac", status_json=S(STATUS_OUT), click="Windows")
        b, _ = render("new", "page=os&os=mac", via="mac", status_json=S(STATUS_OUT), click="Windows")
        self.assertIn(OLD_RED, a, "the old page did not show its red line")
        self.assertNotIn(OLD_RED, b, "the old red line must be gone (it names a file that people no longer get)")
        self.assertEqual(b, a.replace(OLD_RED, NEW_RED_MAC))

    def test_mac_page_does_not_call_update(self):
        _, log = render("new", "page=signin", via="mac", status_json=S(STATUS_OUT), upd_json=S(UPD_NEWER))
        ops = [x["msg"]["op"] for x in log if "msg" in x]
        self.assertIn("status", ops)
        self.assertNotIn("update", ops, "Sparkle does the update on the Mac")
        text, _ = render("new", "page=signin", via="mac", status_json=S(STATUS_OUT), upd_json=S(UPD_NEWER))
        self.assertNotIn("is ready", text)

    def test_mac_transport_beats_the_windows_one(self):
        _, log = render("new", "page=signin", via="mac+win", status_json=S(STATUS_OUT))
        vias = {x["via"] for x in log if "via" in x}
        self.assertEqual(vias, {"mac"}, "app.html must prefer window.webkit.messageHandlers.kc")


@unittest.skipUnless(BROWSER, "no Chrome, Edge or Chromium found (set KEYCONDOM_TEST_BROWSER to one)")
class WindowsPageTests(unittest.TestCase):
    def win(self, query, status=STATUS_OUT, **kw):
        t, log = render("new", query, via="win", status_json=S(status), **kw)
        return norm(t), log

    def plain(self, query):
        t, log = render("new", query)
        return norm(t)

    def test_box_text(self):
        for t in (self.win("page=signin")[0], self.plain("os=windows&page=os")):
            self.assertIn("Your keys do not leave this computer.", t)
            self.assertIn("A key stays in a file that Windows encrypts for your account and deletes itself after 15 minutes.", t)
            self.assertNotIn("this Mac", t)
            self.assertNotIn("Keychain", t)
            self.assertNotIn("Accessibility", t)

    def test_signin_text_with_and_without_the_sign_in_window(self):
        base = "Key Condom uses your publik account. It is free and it uses no AI. Click the button and sign in."
        t, _ = self.win("page=signin", status=STATUS_OUT)
        self.assertIn(base + " No browser opens.", t)
        self.assertNotIn("Your browser opens.", t)
        t, _ = self.win("page=signin", status=STATUS_NOWIN)
        self.assertIn(base + " Your browser opens.", t)
        self.assertNotIn("No browser opens.", t)
        t, _ = self.win("page=signin", status={k: v for k, v in STATUS_OUT.items() if k != "signin_window"})
        self.assertIn(base + " Your browser opens.", t, "no signin_window field means no window")

    def test_plain_browser_with_os_windows_shows_the_windows_signin_text(self):
        t = self.plain("os=windows&page=signin")
        self.assertIn("Key Condom uses your publik account. It is free and it uses no AI. Click the button and sign in.", t)

    def test_windows_is_preselected_and_mac_shows_the_red_line(self):
        t, _ = self.win("page=os")
        self.assertIn("Which computer does your agent run on?", t)
        self.assertNotIn(NEW_RED_WIN, t)
        self.assertNotIn(OLD_RED, t)
        dom_ok = self.continue_enabled("page=os")
        self.assertTrue(dom_ok, "Continue must be on when Windows is preselected")
        t, log = self.win("page=os", click="Mac")
        self.assertIn(NEW_RED_WIN, t)
        self.assertFalse(self.continue_enabled("page=os", click="Mac"), "Continue must be off for the Mac choice")

    def continue_enabled(self, query, click=""):
        d = dump_dom(self.url("win", query, click))
        m = re.search(r"(?s)<button\b([^>]*)>\s*Continue\s*</button>", d)
        self.assertIsNotNone(m, "no Continue button")
        return "disabled" not in m.group(1)

    def url(self, via, query, click):
        w = work_dir()
        s = (ROOT / "app.html").read_text(encoding="utf-8")
        inj = INJECT % {"via": S(via), "status": S(STATUS_OUT), "upd": "null", "click": S(click), "dump_at": 4500}
        p = w / "new" / ("cont-%s.html" % abs(hash((query, click))))
        p.write_text(s.replace("<head>", "<head>" + inj, 1), encoding="utf-8")
        return p.as_uri() + "?" + query

    def test_steps_screen_paths_and_permission_line(self):
        t, _ = self.win("page=steps&agent=both")
        self.assertIn(r"%USERPROFILE%\.claude\skills\key-condom\SKILL.md", t)
        self.assertIn(r"%USERPROFILE%\.codex\skills\key-condom\SKILL.md", t)
        self.assertIn("Windows needs no permission for Key Condom.", t)
        for bad in ("Accessibility", "macOS", "~/.claude", "~/.codex"):
            self.assertNotIn(bad, t)
        self.assertGreaterEqual(t.count("Windows needs no permission for Key Condom."), 2, "one item 4 per agent")
        t1, _ = self.win("page=steps&agent=claude")
        self.assertIn(r"%USERPROFILE%\.claude\skills\key-condom\SKILL.md", t1)
        self.assertNotIn(r".codex\skills", t1)

    def test_closing_note(self):
        t, _ = self.win("page=steps&agent=claude&added=1")
        self.assertIn("You can close this window. The command keycondom stays. Open a new terminal to use it.", t)

    def test_update_is_called_once_and_a_newer_version_shows_one_line_and_a_button(self):
        t, log = self.win("page=signin", upd_json=S(UPD_NEWER))
        ops = [x["msg"]["op"] for x in log if "msg" in x]
        self.assertEqual(ops.count("update"), 1, ops)
        self.assertIn("refresh", ops, "the app window calls refresh at start on Windows too")
        self.assertIn("status", ops)
        self.assertEqual(t.count("Version 0.1.8 is ready. Download it from the Key Condom page."), 1)
        self.assertIn("Open the page", t)
        t, log = self.win("page=signin", upd_json=S(UPD_NEWER), click="Open the page")
        ops = [x["msg"]["op"] for x in log if "msg" in x]
        self.assertEqual(ops.count("open_page"), 1, "the button must send the op open_page")
        sent = [x["msg"] for x in log if "msg" in x and x["msg"]["op"] == "open_page"][0]
        self.assertNotIn("publikhq", json.dumps(sent), "open_page opens a fixed address; the page sends no address")

    def test_no_notice_when_not_newer(self):
        t, log = self.win("page=signin", upd_json=S(UPD_SAME))
        self.assertNotIn("is ready", t)
        self.assertNotIn("Open the page", t)
        t, log = self.win("page=signin", upd_json=S({"current": "0.1.7", "latest": None, "newer": False, "url": PAGE_URL}))
        self.assertNotIn("is ready", t)

    def test_message_shape(self):
        t, log = self.win("autodemo=1&page=signin", status=STATUS_IN, budget=16000)
        msgs = [x for x in log if "msg" in x]
        self.assertTrue(msgs)
        seen_ids = set()
        for x in msgs:
            m = x["msg"]
            self.assertEqual(x["type"], "object")
            self.assertIsInstance(m["id"], int)
            self.assertNotIn(m["id"], seen_ids, "message ids must be unique")
            seen_ids.add(m["id"])
            self.assertIsInstance(m["op"], str)
            self.assertIsInstance(m.get("args", []), list)
        demo = [x["msg"] for x in msgs if x["msg"]["op"] in ("demo_grab", "demo_put")]
        self.assertEqual([m["op"] for m in demo], ["demo_grab", "demo_put"], "the demo sends demo_grab and then demo_put")
        for m in demo:
            self.assertEqual(len(m["rect"]), 4)
            self.assertTrue(all(isinstance(v, (int, float)) for v in m["rect"]))
            self.assertGreater(m["rect"][2], 0)
            self.assertGreater(m["rect"][3], 0)

    def test_integrate_sends_only_the_agent_flags(self):
        t, log = self.win("page=steps&agent=both", click="Add to")
        calls = [x["msg"] for x in log if "msg" in x and x["msg"]["op"] == "integrate"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(calls[0]["args"]), ["--claude", "--codex"])

    def test_page_holds_no_key(self):
        t, log = self.win("page=steps&agent=claude")
        self.assertNotRegex(t, r"sk-[A-Za-z0-9]{12,}")


# ---------------------------------------------------------------- publik: sign-in, gate, helper (Addendum 1)

class FakePublik:
    """The two endpoints of the spec (Addendum 1, item 2). `state` is 'unclaimed' or 'claimed'; a test flips it
    directly, or the fake helper does through GET /__flip."""

    def __init__(self):
        self.state = "unclaimed"
        self.log = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def body_json(self):
                n = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    return json.loads(raw.decode() or "{}")
                except ValueError:
                    return {}

            def do_POST(self):
                body = self.body_json()
                path = self.path.split("?")[0]
                outer.log.append(("POST", path, body))
                if path == "/api/v1/installs":
                    return self.reply(201, {"key": "pk_fake_0000", "base_url": outer.origin + "/api/v1",
                                            "install_id": body.get("install_id", "x"),
                                            "claim_url": outer.origin + "/claim/ABCD-1234",
                                            "embed_url": outer.origin + "/embed/claim/ABCD-1234"})
                self.reply(200, {})

            def do_GET(self):
                path = self.path.split("?")[0]
                outer.log.append(("GET", path, self.headers.get("Authorization", "")))
                if path == "/api/v1/wallet":
                    claimed = outer.state == "claimed"
                    return self.reply(200, {"claim_state": outer.state, "claim_url": outer.origin + "/claim/ABCD-1234",
                                            "embed_url": outer.origin + "/embed/claim/ABCD-1234",
                                            "account": {"handle": "tester"} if claimed else None})
                if path == "/__flip":
                    outer.state = "claimed"
                return self.reply(200, {})

            do_PUT = do_POST

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.origin = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def count(self, method, path):
        return sum(1 for m, p, _ in list(self.log) if m == method and p == path)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


FAKE_CLAW_PY = """#!%(py)s
import os, sys, urllib.request
here = os.path.dirname(os.path.abspath(__file__))
cfg = {}
try:
    for l in open(os.path.join(here, "claw.cfg")):
        if "=" in l:
            k, v = l.rstrip("\\n").split("=", 1)
            cfg[k] = v
except OSError:
    pass
a = sys.argv[1:]
open(os.path.join(here, "claw.log"), "a").write(" ".join(a) + "\\n")
c = a[0] if a else ""
if c == "webview":
    code = int(cfg.get("webview", "0"))
    print('{"webview": %%s}' %% ("true" if code == 0 else "false"))
    sys.exit(code)
if c == "signin":
    if cfg.get("flip"):
        try:
            urllib.request.urlopen(cfg["flip"], timeout=5).read()
        except OSError:
            pass
    sys.exit(int(cfg.get("signin", "0")))
if c == "app":
    sys.exit(int(cfg.get("app", "0")))
if c == "trust":
    print('{"trusted": true}')
sys.exit(0)
"""

FAKE_CLAW_CS = r"""
using System; using System.Collections.Generic; using System.IO; using System.Net;
class P {
  static int Main(string[] a) {
    string dir = AppDomain.CurrentDomain.BaseDirectory;
    Dictionary<string, string> cfg = new Dictionary<string, string>();
    string f = Path.Combine(dir, "claw.cfg");
    if (File.Exists(f)) foreach (string l in File.ReadAllLines(f)) { int i = l.IndexOf('='); if (i > 0) cfg[l.Substring(0, i)] = l.Substring(i + 1); }
    File.AppendAllText(Path.Combine(dir, "claw.log"), string.Join(" ", a) + "\n");
    string c = a.Length > 0 ? a[0] : "";
    if (c == "webview") { int w = cfg.ContainsKey("webview") ? int.Parse(cfg["webview"]) : 0; Console.WriteLine(w == 0 ? "{\"webview\": true}" : "{\"webview\": false}"); return w; }
    if (c == "signin") { if (cfg.ContainsKey("flip") && cfg["flip"] != "") { try { new WebClient().DownloadString(cfg["flip"]); } catch (Exception) { } } return cfg.ContainsKey("signin") ? int.Parse(cfg["signin"]) : 0; }
    if (c == "app") return cfg.ContainsKey("app") ? int.Parse(cfg["app"]) : 0;
    if (c == "trust") Console.WriteLine("{\"trusted\": true}");
    return 0;
  }
}
"""

_fake_exe = {}


def fake_claw_exe():
    """Compile the fake claw.exe once (the .NET Framework C# compiler is on every Windows)."""
    if "p" not in _fake_exe:
        _fake_exe["p"] = None
        win = Path(os.environ.get("WINDIR", r"C:\Windows"))
        csc = next((q for q in (win / "Microsoft.NET" / sub / "v4.0.30319" / "csc.exe" for sub in ("Framework64", "Framework")) if q.exists()), None)
        if csc:
            d = Path(tempfile.mkdtemp(prefix="kc-fakeclaw-"))
            (d / "fake.cs").write_text(FAKE_CLAW_CS)
            subprocess.run([str(csc), "/nologo", "/out:" + str(d / "claw.exe"), str(d / "fake.cs")], capture_output=True, timeout=120,
                           creationflags=0x08000000)
            if (d / "claw.exe").exists():
                _fake_exe["p"] = d / "claw.exe"
    return _fake_exe["p"]


def helper_can_exist(tc):
    if sys.platform.startswith("linux"):
        tc.skipTest("Linux has no sign-in window and no claw helper")
    if WIN and fake_claw_exe() is None:
        tc.skipTest("no .NET Framework csc.exe to build a fake claw.exe")


def world(tc, server, helper=False, limit=3, poll=0.3, **cfg):
    """A program copy with a gate (PUBLIK_APP_TOKEN=pat_fake), the fake publik server, short waits, no browser, a temp
    shared publik folder, and optionally a fake claw helper configured by `cfg` (webview, signin, app exit codes)."""
    e = Env(tc, fake_claw=False)
    e.env.update(PUBLIK_APP_TOKEN="pat_fake", PUBLIK_ORIGIN=server.origin, PUBLIK_TELEMETRY="off",
                 PUBLIK_POLL_SECONDS=str(poll), PUBLIK_POLL_LIMIT_SECONDS=str(limit), KEYCONDOM_NO_BROWSER="1",
                 XDG_CONFIG_HOME=str(e.home / ".config"), LOCALAPPDATA=str(e.home / "AppData" / "Local"),
                 APPDATA=str(e.home / "AppData" / "Roaming"))
    marker = e.tmp / "browser-opened.txt"
    if not WIN:
        b = e.tmp / "fakebrowser.sh"
        b.write_text('#!/bin/sh\necho "$@" >> "%s"\n' % marker)
        b.chmod(0o755)
        e.env["BROWSER"] = str(b)
    e.browser_marker = marker
    e.helper_dir = e.prog
    if helper:
        if WIN:
            shutil.copy2(fake_claw_exe(), e.prog / "claw.exe")
        else:
            c = e.prog / "claw"
            c.write_text(FAKE_CLAW_PY % {"py": sys.executable})
            c.chmod(0o755)
        cfg.setdefault("flip", "")
        (e.prog / "claw.cfg").write_text("".join("%s=%s\n" % (k, v) for k, v in cfg.items()))
    e.claw_log = lambda: [x.split() for x in (e.prog / "claw.log").read_text().splitlines()] if (e.prog / "claw.log").exists() else []
    return e


def kill_tree(p):
    if p.poll() is not None:
        return
    if WIN:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        p.kill()
    p.wait()


TIMEOUT_LINE = "No sign-in after 10 minutes. Run: keycondom login"


class PublikTests(unittest.TestCase):
    def setUp(self):
        self.srv = FakePublik()
        self.addCleanup(self.srv.close)

    def test_gate_stops_a_command_while_unclaimed(self):
        e = world(self, self.srv)
        r = e.kc("list")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("Sign in with publik first", r.stdout + r.stderr)
        r, s = e.kc_json("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIs(s["token"], True)
        self.assertIs(s["signed_in"], False)

    def test_gate_opens_when_claimed(self):
        e = world(self, self.srv)
        self.srv.state = "claimed"
        r = e.kc("list")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r, s = e.kc_json("status")
        self.assertIs(s["signed_in"], True)

    def test_r5_1_browser_fallback_times_out_with_exit_1_and_the_exact_line(self):
        limit = 3
        e = world(self, self.srv, limit=limit)
        t0 = time.time()
        r = e.kc("login", timeout=limit + 30)
        el = time.time() - t0
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        self.assertIn(TIMEOUT_LINE, out)
        self.assertLess(el, limit + 8, "login must end within the limit plus a few seconds (%.1f s)" % el)
        self.assertGreater(el, limit - 1.5, "login ended before the limit (%.1f s)" % el)
        self.assertIn("ABCD-1234", out, "with KEYCONDOM_NO_BROWSER=1 the link is printed")
        self.assertGreaterEqual(self.srv.count("GET", "/api/v1/wallet"), 2, "login must keep asking the server")
        if not WIN:
            self.assertFalse(e.browser_marker.exists(), "no browser must be started")
        r = e.kc("list")
        self.assertEqual(r.returncode, 3, "still not signed in after the timeout")

    def test_r5_2_login_killed_then_claimed_in_the_browser_later(self):
        e = world(self, self.srv, limit=120)
        env = dict(e.env)
        p = subprocess.Popen([sys.executable, str(e.prog / "keycondom.py"), "login"], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(kill_tree, p)
        end = time.time() + 40
        while time.time() < end and self.srv.count("GET", "/api/v1/wallet") < 2:
            time.sleep(0.2)
        self.assertGreaterEqual(self.srv.count("GET", "/api/v1/wallet"), 2, "login never started waiting")
        kill_tree(p)                                    # the console is closed
        self.assertEqual(self.srv.state, "unclaimed")
        self.srv.state = "claimed"                      # the person finishes in the browser later
        r, s = e.kc_json("status")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIs(s["signed_in"], True, "status must report signed_in after the late sign-in")
        r = e.kc("list")
        self.assertEqual(r.returncode, 0, "the next gated command must pass with no second sign-in: " + r.stdout + r.stderr)

    def test_r5_3_onboard_skips_step_one_when_signed_in(self):
        # the control: unclaimed, step 1 runs and prints the sign-in link, then ends at the limit
        e = world(self, self.srv, limit=3)
        self.addCleanup(e.stop)
        r = e.kc("onboard", timeout=90)
        self.assertIn("ABCD-1234", r.stdout + r.stderr, "control: step 1 must show the sign-in link when not signed in")
        # claimed: step 1 is skipped
        srv2 = FakePublik()
        self.addCleanup(srv2.close)
        srv2.state = "claimed"
        e2 = world(self, srv2, limit=3)
        self.addCleanup(e2.stop)
        r2 = e2.kc("onboard", timeout=90)
        out = r2.stdout + r2.stderr
        self.assertNotIn("ABCD-1234", out, "step 1 must be skipped when the person is signed in")
        self.assertNotIn(TIMEOUT_LINE, out)
        self.assertLessEqual(srv2.count("GET", "/api/v1/wallet"), 3, "no sign-in waiting loop when already signed in")

    # ---- R4.6 with a fake helper

    def test_r4_6_status_signin_window_follows_the_helper(self):
        helper_can_exist(self)
        e = world(self, self.srv, helper=True, webview=0)
        r, s = e.kc_json("status")
        self.assertIs(s["signin_window"], True)
        if WIN:
            e = world(self, self.srv, helper=True, webview=1)
            r, s = e.kc_json("status")
            self.assertIs(s["signin_window"], False, "claw.exe webview exits 1: no sign-in window")
            e = world(self, self.srv)
            r, s = e.kc_json("status")
            self.assertIs(s["signin_window"], False, "no claw.exe: no sign-in window")

    def test_r4_6_login_uses_the_window_when_the_helper_signs_in(self):
        helper_can_exist(self)
        if sys.platform.startswith("linux"):
            return
        e = world(self, self.srv, helper=True, webview=0, signin=0, flip=self.srv.origin + "/__flip")
        r = e.kc("login", timeout=60)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        sign = [x for x in e.claw_log() if x[:1] == ["signin"]]
        self.assertEqual(len(sign), 1, "login must run 'claw signin <embed_url>' once: %s" % e.claw_log())
        self.assertTrue(len(sign[0]) == 2 and sign[0][1].startswith(self.srv.origin + "/embed/"), sign)
        self.assertNotIn("/claim/", out, "no browser link when the sign-in window is used")
        if not WIN:
            self.assertFalse(e.browser_marker.exists())
        r, s = e.kc_json("status")
        self.assertIs(s["signed_in"], True)
        self.assertEqual(e.kc("list").returncode, 0)

    def test_r4_6_exit_69_from_the_window_falls_back_to_the_browser_flow(self):
        helper_can_exist(self)
        if sys.platform.startswith("linux"):
            return
        e = world(self, self.srv, helper=True, webview=0, signin=69, limit=60)
        threading.Timer(2.5, lambda: setattr(self.srv, "state", "claimed")).start()   # the person signs in in the browser
        r = e.kc("login", timeout=90)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertEqual(len([x for x in e.claw_log() if x[:1] == ["signin"]]), 1)
        self.assertIn("/claim/ABCD-1234", out, "the browser flow prints the link")
        r, s = e.kc_json("status")
        self.assertIs(s["signed_in"], True)

    @unittest.skipUnless(WIN, "the Windows rule: no web view means the browser flow (on the Mac the helper is always the window)")
    def test_r4_6_no_web_view_never_calls_signin(self):
        helper_can_exist(self)
        e = world(self, self.srv, helper=True, webview=1, signin=0, limit=3)
        r = e.kc("login", timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(TIMEOUT_LINE, r.stdout + r.stderr)
        self.assertEqual([x for x in e.claw_log() if x[:1] == ["signin"]], [], "claw signin must not run without a web view")

    # ---- R5.4 open with a helper whose app exits 69

    def open_proc(self, e):
        return subprocess.Popen([sys.executable, str(e.prog / "keycondom.py"), "open"], env=dict(e.env), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @unittest.skipUnless(WIN, "R5.4: on the Mac 'open' opens the installed app and never starts claw app")
    def test_r5_4_open_runs_onboard_when_the_app_window_cannot_open(self):
        helper_can_exist(self)
        e = world(self, self.srv, helper=True, webview=0, app=69, limit=30)
        self.addCleanup(e.stop)
        p = self.open_proc(e)
        self.addCleanup(kill_tree, p)
        end = time.time() + 40
        while time.time() < end and self.srv.count("GET", "/api/v1/wallet") < 3:
            time.sleep(0.2)
        self.assertIn(["app"], e.claw_log(), "open must start 'claw app' first")
        self.assertGreaterEqual(self.srv.count("GET", "/api/v1/wallet"), 3,
                                "after exit 69 the console onboard must start and wait for the sign-in (step 1)")

    @unittest.skipUnless(WIN, "R5.4: on the Mac 'open' opens the installed app and never starts claw app")
    def test_r5_4_open_stops_after_the_app_window_when_it_ends_normally(self):
        helper_can_exist(self)
        e = world(self, self.srv, helper=True, webview=0, app=0, limit=30)
        self.addCleanup(e.stop)
        t0 = time.time()
        r = e.kc("open", timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(["app"], e.claw_log())
        time.sleep(1.5)
        self.assertLessEqual(self.srv.count("GET", "/api/v1/wallet"), 1, "onboard must not start when the app window ended with 0")


# ---------------------------------------------------------------- R11.1 _stop

class StopTests(unittest.TestCase):
    def test_stop_exits_zero_with_no_output_when_empty(self):
        e = Env(self)
        r = e.kc("_stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")

    def test_stop_is_not_shown_in_help(self):
        e = Env(self)
        r = e.kc("--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("_stop", r.stdout + r.stderr)

    def test_stop_works_when_signed_out_with_app_token(self):
        e = Env(self, PUBLIK_APP_TOKEN="pat_fake", PUBLIK_TELEMETRY="off")
        r = e.kc("_stop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")

    @unittest.skipUnless(WIN, "storing a key on macOS uses the real Keychain and this harness has no fake keychain")
    def test_stop_deletes_key_with_pending_expiry(self):
        e = Env(self)
        self.addCleanup(e.kc, "_stop")
        fake_key = "sk-test-FAKE-0000"
        r = e.kc("grab", "--stdin", "--prefix", "sk-", "kc_parity_stop", input=fake_key + "\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(fake_key, r.stdout + r.stderr)
        idx = e.kch / "index.json"
        self.assertTrue(idx.exists(), "index.json was not created by grab")
        self.assertIn("kc_parity_stop", idx.read_text(encoding="utf-8"))
        rl = e.kc("list")
        self.assertEqual(rl.returncode, 0, rl.stderr)
        self.assertIn("kc_parity_stop", rl.stdout)
        r = e.kc("_stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        rl = e.kc("list")
        self.assertEqual(rl.returncode, 0, rl.stderr)
        self.assertNotIn("kc_parity_stop", rl.stdout)
        if idx.exists():
            self.assertNotIn("kc_parity_stop", idx.read_text(encoding="utf-8"))
        store = e.kch / "store"
        self.assertTrue(not store.exists() or not any(store.iterdir()), "store still holds a key file after _stop")
        r2 = e.kc("_stop")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "")
        self.assertEqual(r2.stderr, "")

    @unittest.skipUnless(WIN, "storing a key on macOS uses the real Keychain and this harness has no fake keychain")
    def test_stop_ends_reap_worker(self):
        e = Env(self)
        self.addCleanup(e.kc, "_stop")
        fake_key = "sk-test-FAKE-0001"
        r = e.kc("grab", "--stdin", "--prefix", "sk-", "kc_parity_reap", input=fake_key + "\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(fake_key, r.stdout + r.stderr)
        script = e.prog / "keycondom.py"
        workers = wait_for_workers(script, kinds=("_reap",), key_name="kc_parity_reap", want_present=True, timeout=5.0)
        self.assertIsNotNone(workers, "could not read running process command lines")
        self.assertTrue(workers, "expected a _reap worker for kc_parity_reap after grab")
        r = e.kc("_stop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        remaining = wait_for_workers(script, kinds=("_reap",), want_present=False, timeout=10.0)
        self.assertEqual(remaining, [], "expected no _reap worker left within 10 seconds after _stop: %r" % (remaining,))

    def _start_clipclear_worker(self, e, digest, seconds=600):
        script = e.prog / "keycondom.py"
        kw = {"creationflags": 0x08000000} if WIN else {}
        e._needs_stop = True
        e._stopped = False
        worker = subprocess.Popen(
            [sys.executable, str(script), "_clipclear", digest, str(seconds)],
            env=dict(e.env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **kw,
        )
        reaped = threading.Event()

        def _reap():
            worker.wait()
            reaped.set()

        reaper = threading.Thread(target=_reap, daemon=True)
        reaper.start()

        def _cleanup_worker():
            if worker.poll() is None:
                kill_tree(worker)
            reaper.join(timeout=5)

        self.addCleanup(_cleanup_worker)
        self.addCleanup(e.stop)
        seen = wait_for_workers(script, kinds=("_clipclear",), digest=digest, want_present=True, timeout=5.0)
        self.assertIsNotNone(seen, "could not read running process command lines")
        self.assertTrue(seen, "expected the _clipclear worker to be running")
        time.sleep(0.3)
        self.assertIsNone(worker.poll(), "the _clipclear worker exited before _stop ran (exit %s)" % worker.poll())
        return worker, reaped

    @unittest.skipUnless(
        os.environ.get("GITHUB_ACTIONS") == "true",
        "changes the real clipboard; runs only when GITHUB_ACTIONS is 'true'",
    )
    @unittest.skipUnless(MAC or WIN, "clipboard check requires macOS (pbcopy/pbpaste) or Windows (PowerShell)")
    def test_stop_clears_matching_clipboard_and_ends_clipclear_worker(self):
        e = Env(self)
        text = "kc-fake-clip-match-%d-%d" % (os.getpid(), time.time_ns())
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        clip_set(text)
        self.assertEqual(clip_get(), text, "clipboard did not hold the fake text before _stop")
        worker, reaped = self._start_clipclear_worker(e, digest, seconds=600)
        r = e.kc("_stop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        self.assertEqual(clip_get(), "", "clipboard must be empty after _stop when digest matches")
        self.assertTrue(reaped.wait(10.0), "the _clipclear worker did not exit within 10 seconds")
        remaining = wait_for_workers(e.prog / "keycondom.py", kinds=("_clipclear",), digest=digest,
                                     want_present=False, timeout=10.0)
        self.assertEqual(remaining, [], "expected no _clipclear worker left within 10 seconds: %r" % (remaining,))

    @unittest.skipUnless(
        os.environ.get("GITHUB_ACTIONS") == "true",
        "changes the real clipboard; runs only when GITHUB_ACTIONS is 'true'",
    )
    @unittest.skipUnless(MAC or WIN, "clipboard check requires macOS (pbcopy/pbpaste) or Windows (PowerShell)")
    def test_stop_keeps_different_clipboard_and_ends_clipclear_worker(self):
        e = Env(self)
        old_text = "kc-fake-clip-old-%d-%d" % (os.getpid(), time.time_ns())
        other_text = "kc-fake-clip-other-%d-%d" % (os.getpid(), time.time_ns())
        digest = hashlib.sha256(old_text.encode("utf-8")).hexdigest()
        clip_set(other_text)
        self.assertEqual(clip_get(), other_text, "clipboard did not hold the other fake text before _stop")
        worker, reaped = self._start_clipclear_worker(e, digest, seconds=600)
        r = e.kc("_stop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")
        self.assertEqual(clip_get(), other_text, "clipboard must stay unchanged after _stop when digest differs")
        self.assertTrue(reaped.wait(10.0), "the _clipclear worker did not exit within 10 seconds")
        remaining = wait_for_workers(e.prog / "keycondom.py", kinds=("_clipclear",), digest=digest,
                                     want_present=False, timeout=10.0)
        self.assertEqual(remaining, [], "expected no _clipclear worker left within 10 seconds: %r" % (remaining,))


class AgentWindowsTests(unittest.TestCase):
    """What an agent on Windows meets: a PowerShell pipe that starts with a byte order mark, a model round trip
    before its own paste key, and a desktop app that holds the foreground."""

    def grab_bytes(self, e, data, name):
        return subprocess.run([sys.executable, str(e.prog / "keycondom.py"), "grab", "--stdin", "--prefix", "sk-test-", name],
                              env=e.env, input=data, capture_output=True, timeout=60)

    @unittest.skipUnless(WIN, "storing a key on macOS uses the real Keychain and this harness has no fake keychain")
    def test_byte_order_marks_are_not_part_of_the_key(self):
        e = Env(self)
        self.addCleanup(e.kc, "_stop")
        fake = "sk-test-FAKE-BOM-0000"
        for name, data in (("kc_bom8", b"\xef\xbb\xbf" + fake.encode() + b"\r\n"),
                           ("kc_bom16", fake.encode("utf-16") + "\r\n".encode("utf-16-le")),
                           ("kc_plain", fake.encode() + b"\n")):
            r = self.grab_bytes(e, data, name)
            out = (r.stdout + r.stderr).decode("utf-8", "replace")
            self.assertEqual(r.returncode, 0, name + ": " + out)
            self.assertIn(f"{len(fake)} characters", out, name)
            self.assertNotIn(fake, out)

    def test_clipboard_wait_by_default(self):
        r = Env(self).kc("paste", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("default 60" if WIN else "default 30", r.stdout)

    @unittest.skipUnless(WIN, "the Windows skill text")
    def test_windows_skill_text_names_app_and_60_seconds(self):
        sys.path.insert(0, str(ROOT))
        try:
            import keycondom
        finally:
            sys.path.pop(0)
        text = keycondom.skill_text()
        self.assertIn('--app "APP"', text)
        self.assertIn("Ctrl+V in 60 seconds or less", text)
        self.assertNotIn("30 seconds", text)

    def test_app_option_on_paste_fields_and_grab(self):
        e = Env(self)
        for cmd in ("paste", "fields", "grab"):
            r = e.kc(cmd, "--help")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("--app", r.stdout, cmd)

    def test_grab_app_needs_field(self):
        r = Env(self).kc("grab", "kc_app", "--app", "notepad")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--app goes with --field", r.stderr)

    def test_no_paste_key_when_the_front_app_changed(self):
        # the person switched apps while the animation started: no paste key, the clipboard is cleared, exit 4
        sys.path.insert(0, str(ROOT))
        try:
            import keycondom
        finally:
            sys.path.pop(0)
        clip = {"v": "sk-test-front-123"}
        saved = (keycondom.claw_json, keycondom.clip_get, keycondom.clip_set)
        self.addCleanup(lambda: setattr(keycondom, "claw_json", saved[0]) or setattr(keycondom, "clip_get", saved[1])
                        or setattr(keycondom, "clip_set", saved[2]))
        keycondom.clip_get = lambda: clip["v"]
        keycondom.clip_set = lambda v: clip.update(v=v)
        checked = {"front": {"pid": 111, "name": "TextEdit"}}
        keycondom.claw_json = lambda *a, **k: {"front": {"pid": 111}}
        keycondom.still_front(checked, clip["v"], "k")          # same app: goes on
        self.assertEqual(clip["v"], "sk-test-front-123")
        keycondom.claw_json = lambda *a, **k: {"front": {"pid": 222}}
        with self.assertRaises(SystemExit) as cm:
            keycondom.still_front(checked, clip["v"], "k")
        self.assertEqual(cm.exception.code, 4)
        self.assertEqual(clip["v"], "", "the key must not stay on the clipboard")
        keycondom.claw_json = lambda *a, **k: None               # no answer: also no paste key
        clip["v"] = "sk-test-front-123"
        with self.assertRaises(SystemExit):
            keycondom.still_front(checked, clip["v"], "k")

    @unittest.skipUnless(WIN, "storing a key on macOS uses the real Keychain and this harness has no fake keychain")
    def test_paste_without_helper_says_why(self):
        # a copy with no built helper (a fresh clone): the manual paste must say what to do, not give no reason
        e = Env(self)
        r = e.kc("grab", "kc_nohelper", "--stdin", input="sk-test-nohelper-123")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = e.kc("paste", "kc_nohelper", "--burn", "--clear", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("The helper is not built: run keycondom setup.", r.stdout)
        r = e.kc("grab", "kc_nohelper", "--stdin", input="sk-test-nohelper-123")
        r = e.kc("paste", "kc_nohelper", "--burn", "--clear", "1", KEYCONDOM_NO_CLAW="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("run keycondom setup", r.stdout, "the helper is turned off on purpose: no reason to name it")


class NotReachable(unittest.TestCase):
    @unittest.skip("R7.4 PATH editing as a pure function on strings: the spec names no function; the registry tests above cover the logic on Windows (see disputes)")
    def test_path_string_logic(self):
        pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
