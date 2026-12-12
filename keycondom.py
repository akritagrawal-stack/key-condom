#!/usr/bin/env python3
"""Key Condom: move an API key from A to B. The agent never sees the key.

The key goes from the clipboard (or stdin) into the macOS Keychain, or on Windows
into a file that Windows encrypts for this user account (DPAPI).
Each command prints the name and the length of the key only.
Standard library only. macOS and Windows.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

SERVICE = "keycondom"
HOME = Path(os.environ.get("KEYCONDOM_HOME", str(Path.home() / ".keycondom")))
INDEX = HOME / "index.json"
DEFAULT_TTL_MIN = 15
WIN = sys.platform == "win32"
# Windows: an agent in a desktop app presses Ctrl+V itself after a model round trip, often more than 30 s
CLIP_CLEAR_S = 60 if WIN else 30
FROZEN = getattr(sys, "frozen", False)      # the Windows installer ships this file as keycondom.exe, with Python inside
BASE = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
CLAW = BASE / ("claw.exe" if WIN else "claw")
if FROZEN and not os.environ.get("PUBLIK_APP_TOKEN") and (BASE / "publik-app-token.txt").exists():
    os.environ["PUBLIK_APP_TOKEN"] = (BASE / "publik-app-token.txt").read_text().strip()
PASTE_KEY = "Ctrl+V" if WIN else "Cmd+V"
# a helper process that lives after this command ends, with no console window
DETACHED = {"creationflags": 0x08000000 | 0x00000200} if WIN else {"start_new_session": True}
QUIET = {"creationflags": 0x08000000} if WIN else {}
SPOOL = HOME / "claw"
EDITABLE = ("AXTextField", "AXTextArea", "AXComboBox", "AXSearchField")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def die(msg, code=1):
    print(f"keycondom: {msg}", file=sys.stderr)
    sys.exit(code)


# ---------- keychain ----------

def _dpapi(data, protect):
    """Windows encrypts / decrypts for the signed-in user account. Another account cannot read it."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("p", ctypes.POINTER(ctypes.c_char))]

    src = Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        return None
    try:
        return ctypes.string_at(out.p, out.cb)
    finally:
        ctypes.windll.kernel32.LocalFree(out.p)


def _store(name):
    return HOME / "store" / (name + ".bin")


def kc_get(name):
    if WIN:
        try:
            plain = _dpapi(_store(name).read_bytes(), False)
            return None if plain is None else plain.decode()
        except Exception:
            return None
    r = subprocess.run(
        ["security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
        capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        return base64.b64decode(r.stdout.strip()).decode()
    except Exception:
        return None


def kc_set(name, secret):
    if WIN:
        _store(name).parent.mkdir(parents=True, exist_ok=True)
        blob = _dpapi(secret.encode(), True)
        if blob is None:
            die("Windows did not encrypt the key")
        _store(name).write_bytes(blob)
        if kc_get(name) != secret:
            die("the store did not keep the key")
        return
    # The command goes through stdin. The key never shows in the process list.
    blob = base64.b64encode(secret.encode()).decode()
    subprocess.run(
        ["security", "-i"],
        input=f"add-generic-password -U -s {SERVICE} -a {name} -w {blob}\n",
        capture_output=True, text=True)
    if kc_get(name) != secret:
        die("the Keychain did not store the key")


def kc_del(name):
    if WIN:
        try:
            f = _store(name)
            f.write_bytes(os.urandom(max(1, f.stat().st_size)))
            f.unlink()
        except OSError:
            pass
        return
    subprocess.run(
        ["security", "delete-generic-password", "-s", SERVICE, "-a", name],
        capture_output=True, text=True)


# ---------- index (names and times only, no keys) ----------

def load_index():
    try:
        return json.loads(INDEX.read_text())
    except Exception:
        return {}


def save_index(idx):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = INDEX.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(idx, f)
    os.replace(tmp, INDEX)


def drop(name):
    kc_del(name)
    claw_send("drop", name=name)
    idx = load_index()
    if idx.pop(name, None) is not None:
        save_index(idx)


def purge_expired():
    now = time.time()
    for name, e in list(load_index().items()):
        if now >= e["created"] + e["ttl"]:
            drop(name)


def need(name):
    check_name(name)
    if name not in load_index():
        die(f'no key with the name "{name}" (it can be expired). Run: keycondom list')
    secret = kc_get(name)
    if secret is None:
        drop(name)
        die(f'the key "{name}" is not in the {"key store" if WIN else "Keychain"}')
    return secret


def check_name(name):
    if not NAME_RE.match(name):
        die("a name can contain letters, digits, '_', '.', '-' only (64 maximum)")


# ---------- clipboard ----------

def clip_get():
    if WIN:
        if CLAW.exists():
            return subprocess.run([str(CLAW), "clipget"], capture_output=True, **QUIET).stdout.decode("utf-8", errors="replace")
        return subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                              capture_output=True, **QUIET).stdout.decode(errors="replace").rstrip("\r\n")
    return subprocess.run(["pbpaste"], capture_output=True).stdout.decode(errors="replace")


def clip_set(text):
    if WIN:
        if CLAW.exists():
            subprocess.run([str(CLAW), "clipset" if text else "clipclear"], input=text.encode("utf-8"), check=True, **QUIET)
        else:   # the text goes through stdin, never through the command line
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            "$t=[Console]::In.ReadToEnd(); if($t){Set-Clipboard -Value $t}else{Set-Clipboard -Value $null}"],
                           input=text.encode(), check=True, **QUIET)
        return
    subprocess.run(["pbcopy"], input=text.encode(), check=True)


def spawn(*args):
    subprocess.Popen(
        [sys.executable, *args] if FROZEN else [sys.executable, os.path.abspath(__file__), *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, **DETACHED)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


# ---------- the claw (overlay + Accessibility helper) ----------

def claw_on():
    return CLAW.exists() and not os.environ.get("KEYCONDOM_NO_CLAW")


def claw_json(*args, timeout=8):
    """Run the helper and parse its JSON. None if there is no helper or it fails."""
    if not CLAW.exists():
        return None
    try:
        r = subprocess.run([str(CLAW), *args], capture_output=True, timeout=timeout, **QUIET)
        return json.loads(r.stdout.decode("utf-8", errors="replace"))
    except Exception:
        return None


def daemon_alive():
    if WIN:     # os.kill(pid, 0) stops the process on Windows: ask the system instead
        try:
            import ctypes
            pid = int((SPOOL / "pid").read_text().strip())
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            ctypes.windll.kernel32.CloseHandle(h)
            return code.value == 259
        except Exception:
            return False
    try:
        os.kill(int((SPOOL / "pid").read_text().strip()), 0)
        return True
    except Exception:
        return False


def claw_send(op, wait=0.0, **kw):
    """Give a command to the overlay. With `wait`, return True when the claw opens."""
    if not claw_on():
        return False
    alive = daemon_alive()
    if not alive and op == "drop":
        return False
    for d in ("in", "out"):
        (SPOOL / d).mkdir(mode=0o700, parents=True, exist_ok=True)
    if not alive:
        for f in list((SPOOL / "in").iterdir()) + list((SPOOL / "out").iterdir()):
            f.unlink(missing_ok=True)
    cid = str(time.time_ns())
    tmp = SPOOL / "in" / f".{cid}.tmp"
    tmp.write_text(json.dumps({"id": cid, "op": op, **kw}))
    os.replace(tmp, SPOOL / "in" / f"{cid}.json")
    if not alive:
        subprocess.Popen([str(CLAW), "daemon"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **DETACHED)
    if not wait:
        return True
    mark, end = SPOOL / "out" / cid, time.time() + wait
    while time.time() < end:
        if mark.exists():
            mark.unlink(missing_ok=True)
            return True
        time.sleep(0.02)
    return False


def ancestors():
    if WIN:
        return set(claw_json("ancestors", str(os.getpid())) or [os.getpid()])
    pids, pid = set(), os.getpid()
    while pid > 1 and pid not in pids:
        pids.add(pid)
        try:
            pid = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)],
                                     capture_output=True, text=True).stdout.strip())
        except ValueError:
            break
    return pids


def own_app(info):
    """True if the front app is the app that runs this agent (its terminal)."""
    return bool(info and info.get("front") and info["front"]["pid"] in ancestors())


OWN_APP_HINT = ' Or name the target app: --app "Name" (its process name or a part of its window title).'


def bring_app(app):
    """Bring the target app to the front. An agent in a desktop app (Claude, Codex) holds the foreground
    while its command runs, so the app the agent just clicked is behind it. The agent's own windows are never picked."""
    if WIN:
        r = claw_json("raise", app, ",".join(str(p) for p in sorted(ancestors())))
        if not r or not r.get("ok"):
            why = (r or {}).get("error") or "no answer from the helper"
            die(f'no window of "{app}" came to the front ({why}). '
                "Use its process name (for example iris) or a part of its window title.")
        time.sleep(0.3)     # the app gives the focus back to its last field
        return r
    if subprocess.run(["open", "-a", app], capture_output=True).returncode != 0:
        die(f'no app named "{app}"')
    time.sleep(0.5)
    return {"ok": True, "name": app}


def read_stdin():
    """The key from stdin. Bytes first: Windows PowerShell can put a byte order mark (UTF-8 or UTF-16) before the text."""
    if sys.stdin is None:
        die("there is no stdin")
    data = sys.stdin.buffer.read()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def spot(info, small=False):
    """Where the claw goes: the focused element, or the mouse pointer."""
    if not info:
        return {}
    f = info.get("focus")
    if f and not own_app(info) and (not small or f["w"] <= 500):
        return {k: f[k] for k in ("x", "y", "w", "h")}
    m = info.get("mouse") or {}
    return {"x": m.get("x", 0) - 14, "y": m.get("y", 0) - 14, "w": 28, "h": 28} if m else {}


def need_permission(info):
    if not CLAW.exists():
        die("the animation helper is not built. Run: keycondom setup")
    if not info or not info.get("trusted"):
        die("no Accessibility permission. Run: keycondom setup")


# ---------- Sign in with publik ----------

GATE_STATE = HOME / "publik.json"
GATE_RECHECK_S = 12 * 3600      # ask publik again after this time
USAGE_EVERY_S = 30 * 60         # one app_opened for each 30 minutes of use


def gate_state():
    try:
        return json.loads(GATE_STATE.read_text())
    except Exception:
        return {}


def gate_save(**kw):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = {**gate_state(), **kw}
    fd = os.open(GATE_STATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)


def count_use(publik):
    """publik usage counting, but not one event for each command."""
    if time.time() - gate_state().get("usage_at", 0) >= USAGE_EVERY_S:
        gate_save(usage_at=time.time())
        publik.start_telemetry()


def signed_in(publik):
    """True / False from publik. None = publik is not reachable. Raises RuntimeError with a readable message."""
    for _ in range(2):
        try:
            c = publik.read_credential() or publik.provision()
            status, w, message = publik.read_wallet(c["key"])
        except OSError:
            return None
        if status == 401:
            publik._write_credential(None)      # a revoked key: get a new one
            continue
        if not w:
            raise RuntimeError(message or f"publik answered {status}.")
        return w["claim_state"] == "claimed"
    return None


def gate():
    """Each command passes here first. A person must be signed in with publik."""
    import publik
    if not publik._app_token():
        return      # a source copy from before the publik listing: there is no app token, thus no gate
    state = gate_state()
    if time.time() - state.get("claimed_at", 0) < GATE_RECHECK_S:
        return count_use(publik)
    try:
        ok = signed_in(publik)
    except RuntimeError as e:
        die(str(e))
    if ok is None:
        if state.get("claimed_at"):
            return      # signed in before on this computer: it works when publik is not reachable
        die("publik is not reachable. Check your connection.")
    if not ok:
        gate_save(claimed_at=0)
        die("Sign in with publik first. Run: keycondom login\n"
            "The sign-in opens for the person at this computer. Give the command 10 minutes. "
            "Then run your command again.", 3)
    gate_save(claimed_at=time.time())
    count_use(publik)


def web_view():
    """Windows: True when claw.exe finds a WebView2 Runtime on this computer. The app window and the sign-in window need it."""
    try:
        return subprocess.run([str(CLAW), "webview"], capture_output=True, timeout=10, **QUIET).returncode == 0
    except Exception:
        return False


NO_WEB_VIEW = False     # set when `claw app` said exit 69: this run has no web view, so the sign-in goes to the browser


def signin_window():
    """True when a sign-in window can open here: the Mac with the helper; Windows with the helper and a web view."""
    return bool(CLAW.exists()) and not NO_WEB_VIEW and (not WIN or web_view())


class LoginUI:
    """The gate of publik.py for `keycondom login`: the command is the click on Sign in with publik."""

    def __init__(self):
        self.asked = 0
        if signin_window():
            self.sign_in = self._window      # the sign-in runs in a window of Key Condom; no browser opens

    def show(self, screen, stop):
        if screen["id"] == "unreachable":
            die(screen["body"])
        self.asked += 1
        if self.asked > 1 and hasattr(self, "sign_in"):
            die("The sign-in window closed before the sign-in was complete. Run: keycondom login")
        if self.asked > 2:      # the browser wait of 10 minutes is over: end here, never hang
            die("No sign-in after 10 minutes. Run: keycondom login")
        print(f'{screen["title"]}\n{screen["body"]}' + (f'\n{screen["note"]}' if screen["note"] else ""), flush=True)
        if self.asked > 1:          # browser: the link is open, wait for the person
            stop.wait()
            return None
        return "sign_in"

    def _window(self, embed_url):
        r = subprocess.run([str(CLAW), "signin", embed_url], capture_output=True, text=True, **QUIET)
        if r.returncode == 69:      # no web view after all: the browser flow of publik.py takes over
            del self.sign_in
            self.asked = 0
        return "done" if r.returncode == 0 else "closed"

    def open_url(self, url):
        if os.environ.get("KEYCONDOM_NO_BROWSER") == "1":      # tests only: print the link, start no browser
            print(f"Open this link to sign in: {url}", flush=True)
            return
        import webbrowser
        print(f"Open this link if your browser does not open: {url}", flush=True)
        webbrowser.open(url)


def cmd_login(a):
    import publik
    if not publik._app_token():
        die("this copy has no publik app token (publik-app-token.txt). Sign in with publik is off.")
    gate = publik.ensure_signed_in(LoginUI())
    gate_save(claimed_at=time.time(), usage_at=time.time())
    handle = ((gate["wallet"] or {}).get("account") or {}).get("handle")
    print(f"Signed in to publik{' as @' + handle if handle else ''}. Key Condom is ready.")


# ---------- the app: status and "add to my agent" ----------

HERE = BASE
SKILL_SRC = HERE / "skills" / "key-condom" / "SKILL.md"
AGENTS = {"claude": Path.home() / ".claude", "codex": Path.home() / ".codex"}
BIN = HOME / "bin" / "keycondom.cmd" if WIN else Path.home() / ".local" / "bin" / "keycondom"


def skill_path(agent):
    return AGENTS[agent] / "skills" / "key-condom" / "SKILL.md"


def cmd_status(a):
    """JSON for the app window. No secret is in it."""
    import publik
    token = bool(publik._app_token())
    signed = None
    if token:
        if time.time() - gate_state().get("claimed_at", 0) < GATE_RECHECK_S:
            signed = True
        else:
            try:
                signed = signed_in(publik)
                if signed:
                    gate_save(claimed_at=time.time())
            except RuntimeError:
                signed = None
    print(json.dumps({
        "token": token, "signed_in": signed,
        "claude": skill_path("claude").exists(), "codex": skill_path("codex").exists(),
        "claude_found": AGENTS["claude"].exists(), "codex_found": AGENTS["codex"].exists(),
        "command": BIN.exists(), "signin_window": signin_window(),
    }))


def install_command():
    """Make `keycondom` a command. A copy inside an app bundle moves to ~/.keycondom/bin first, so the app can move or go."""
    import shutil
    src = HERE
    if FROZEN:      # the installed program is the command: the .cmd file starts it in place (the installer puts the folder on the PATH)
        BIN.parent.mkdir(parents=True, exist_ok=True)
        BIN.write_text(f'@echo off\r\n"{sys.executable}" %*\r\n')
        return
    if WIN or ".app/Contents/" in str(HERE):
        dest = HOME / "bin"
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in ("keycondom.py", "publik.py", "claw", "claw.exe", "publik-app-token.txt") + (("app.html",) if WIN else ()):
            if (HERE / name).exists() and HERE.resolve() != dest.resolve():
                shutil.copy2(HERE / name, dest / name)
        (dest / "skills" / "key-condom").mkdir(parents=True, exist_ok=True)
        if HERE.resolve() != dest.resolve():
            shutil.copy2(SKILL_SRC, dest / "skills" / "key-condom" / "SKILL.md")
        src = dest
    target = src / "keycondom.py"
    if WIN:     # a .cmd file is the command; it starts the Python that ran this install
        BIN.write_text(f'@echo off\r\n"{sys.executable}" "{target}" %*\r\n')
        try:
            set_user_path(str(BIN.parent), True)
        except Exception:
            pass        # the full path of the command still works
        return
    os.chmod(target, 0o755)
    BIN.parent.mkdir(parents=True, exist_ok=True)
    if BIN.is_symlink() or BIN.exists():
        if BIN.resolve() == target.resolve():
            return
        BIN.unlink()
    BIN.symlink_to(target)


def skill_text():
    """The skill file for this system. The file in the repo is the Mac text; Windows changes it as it is written."""
    text = SKILL_SRC.read_text()
    if not WIN:
        return text
    for old, new in (
        ("- If the shell does not find `keycondom`, use `~/.local/bin/keycondom`.",
         f"- The plain command `keycondom` works in a terminal opened after the install. If the shell does not find `keycondom`, use `{BIN}`."),
        ("`pbpaste`, `security find-generic-password`, ", "`Get-Clipboard`, "),
        ("1. Tell the person that a sign-in window will open.",
         "1. Tell the person that a sign-in window will open. If this computer has no web view for it, the browser opens instead."),
        ("Use single quotes around the `sh -c` script. The output is masked.",
         "In PowerShell:\n\n```powershell\n"
         "keycondom run -e KEY=NAME -- powershell -NoProfile -Command 'curl.exe -s -H (''Authorization: Bearer '' + $env:KEY) https://api.example.com/v1/models'\n"
         "```\n\nUse single quotes around the `sh -c` or `powershell -Command` script. "
         "Use the `sh` form only where `sh` exists, for example in Git Bash. The output is masked."),
        ("`~/.local/bin/keycondom`", f"`{BIN}`"),
        ("4. Run `keycondom paste NAME`. Key Condom presses Cmd+V itself.",
         "4. Run `keycondom paste NAME`. Key Condom presses Cmd+V itself. If you run in a desktop app (Claude, Codex), "
         "your own window is in front while the command runs: run `keycondom paste NAME --app \"APP\"` instead, with the "
         "process name or a part of the window title of the target app. Key Condom brings that app to the front first."),
        ("press Cmd+V in 30 seconds or less.", f"press Cmd+V in {CLIP_CLEAR_S} seconds or less."),
        ("Cmd+V", "Ctrl+V"),
    ):
        text = text.replace(old, new)
    return text


def cmd_integrate(a):
    """Add Key Condom to Claude Code and/or Codex: the command, and the skill file that tells the agent to use it."""
    agents = [x for x in ("claude", "codex") if getattr(a, x)]
    if not agents:
        die("give --claude, --codex, or the two.")
    if not SKILL_SRC.exists():
        die(f"the skill file is not here: {SKILL_SRC}")
    install_command()
    text = skill_text()
    done = []
    for agent in agents:
        p = skill_path(agent)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        done.append(str(p))
    if a.json:
        print(json.dumps({"ok": True, "files": done, "command": str(BIN)}))
    else:
        print("Added the Key Condom skill:\n  " + "\n  ".join(done) + f"\nThe command is {BIN}.\nStart a new agent session.")


def cmd_refresh(a):
    """After an update: bring the installed command and the skill files up to date. Does nothing if not installed (the installed Windows program always is)."""
    done = []
    if FROZEN or ((HOME / "bin" / "keycondom.py").exists() and HERE.resolve() != (HOME / "bin").resolve() and SKILL_SRC.exists()):
        install_command()
        if SKILL_SRC.exists():
            text = skill_text()
            for agent in AGENTS:
                if skill_path(agent).exists():
                    skill_path(agent).write_text(text)
                    done.append(agent)
    print(json.dumps({"ok": True, "refreshed": done}))


# ---------- the command on the PATH ----------

def _path_key(entry):
    """One PATH entry as a comparable text: no quotes, %VAR% expanded, one slash kind, no end slash, no case."""
    e = re.sub(r"%([^%]+)%", lambda m: os.environ.get(m.group(1), m.group(0)), entry.strip().strip('"'))
    return e.replace("/", "\\").rstrip("\\").casefold()


def edit_path(path, folder, add=True, sep=";"):
    """The PATH text with `folder` in it exactly once (add) or not at all (remove). Every other entry stays as it was written."""
    want, kept, seen = _path_key(folder), [], False
    for part in path.split(sep) if path else []:
        if part.strip() and _path_key(part) == want:
            if add and not seen:
                kept.append(part)       # the first one stays as it was written
                seen = True
            continue
        kept.append(part)
    if add and not seen:
        while kept and not kept[-1].strip():
            kept.pop()
        kept.append(folder)
    return sep.join(kept)


def _reg_read():
    """(value, type) of the user PATH in the registry. Windows only."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        try:
            return winreg.QueryValueEx(k, "Path")
        except FileNotFoundError:
            return "", winreg.REG_EXPAND_SZ


def _reg_write(value, kind):
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "Path", 0, kind, value)


def _env_changed():
    """Tell the running programs that the environment changed, so a terminal opened now sees the new PATH."""
    import ctypes
    from ctypes import wintypes
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_wchar_p,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    send.restype = ctypes.c_ssize_t
    send(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(ctypes.c_size_t()))      # HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG


def path_has(path, folder, sep=";"):
    return _path_key(folder) in [_path_key(x) for x in path.split(sep) if x.strip()]


def set_user_path(folder, add):
    """Windows: put `folder` on the PATH of this user (HKCU\\Environment, value Path), or take it off. The value type stays."""
    value, kind = _reg_read()
    new = edit_path(value, folder, add)
    if new != value:
        _reg_write(new, kind)
        _env_changed()


def cmd_path(a):
    """Is the folder of the command on the PATH? On Windows --add and --remove change the PATH of the user; the Mac changes nothing."""
    folder = str(BIN.parent)
    if WIN and a.add:
        set_user_path(folder, True)
    elif WIN and a.remove:
        set_user_path(folder, False)
    on = path_has(_reg_read()[0], folder) if WIN else path_has(os.environ.get("PATH", ""), folder, os.pathsep)
    print(json.dumps({"on_path": on, "dir": folder}))


def cmd_onboard(a):
    """The first-run flow in a terminal: sign in, pick the agent, add the skill. Windows uses this; the Mac has the app window too."""
    import publik
    ask = lambda q: input(q).strip().lower()
    print("Key Condom\n\nYour keys do not leave this computer.\n"
          "- Key Condom sends no key to publik, to us, or to any server.\n"
          f"- A key stays in {'a file that Windows encrypts for your account' if WIN else 'the macOS Keychain'} and deletes itself after 15 minutes.\n"
          "- publik gets only your sign-in and a count that you used the app.\n")
    print(f"This computer: {'Windows' if WIN else 'Mac'}.\n")
    if publik._app_token() and not (time.time() - gate_state().get("claimed_at", 0) < GATE_RECHECK_S):
        print("Step 1. Sign in with publik.")
        cmd_login(a)
    print("\nStep 2. Which agent do you use?\n  1. Claude Code\n  2. Codex\n  3. Both")
    pick = ""
    while pick not in ("1", "2", "3"):
        pick = ask("Type 1, 2 or 3 and press Enter: ")
    a.claude, a.codex, a.json = pick in ("1", "3"), pick in ("2", "3"), False
    print("\nStep 3. Add Key Condom to your agent.")
    cmd_integrate(a)
    for agent, on in (("Claude Code", a.claude), ("Codex", a.codex)):
        if on:
            print(f"\n{agent}:\n  1. Start a new {agent} session. An open session does not see the new skill.\n"
                  "  2. Give the agent a task that needs a key. Example:\n"
                  "     Copy my API key from this page into the .env file with Key Condom.")
            if not WIN:
                print(f"  3. macOS asks for the Accessibility permission the first time. Allow it for the app that runs {agent}.")
    if FROZEN:
        input("\nDone. Press Enter to close this window.")


def _console(show):
    """A double-clicked keycondom.exe has a console of its own: hide it while the app window is open. A shell that owns the console keeps it."""
    try:
        import ctypes
        from ctypes import wintypes
        k, u = ctypes.windll.kernel32, ctypes.windll.user32
        if k.GetConsoleProcessList((ctypes.c_ulong * 2)(), 2) > 1:
            return
        k.GetConsoleWindow.restype = wintypes.HWND
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        hwnd = k.GetConsoleWindow()
        if hwnd:
            u.ShowWindow(hwnd, 5 if show else 0)
    except Exception:
        pass


def cmd_open(a):
    """Open the first-run app window. Windows: claw.exe app; with no web view (exit 69) the console steps of `onboard` run instead."""
    if not WIN:
        apps = [p for p in HERE.parents if p.suffix == ".app"][:1] + [Path("/Applications/Key Condom.app"), Path.home() / "Applications" / "Key Condom.app"]
        for app in apps:
            if app.exists():
                subprocess.run(["open", str(app)])
                return
        print("Open Key Condom from the Applications folder.")
        return
    if CLAW.exists():
        _console(False)
        rc = subprocess.run([str(CLAW), "app"], **QUIET).returncode
        _console(True)
        if rc != 69:
            sys.exit(rc)
        global NO_WEB_VIEW
        NO_WEB_VIEW = True
        print("The Key Condom window needs Microsoft Edge WebView2, which is not on this computer. The steps continue here.\n")
    try:
        cmd_onboard(a)
    except SystemExit as e:
        if FROZEN and e.code:
            input("\nPress Enter to close this window.")
        raise


UPDATE_URL = "https://api.github.com/repos/Blueturboguy07/key-condom/releases/latest"
PAGE_URL = "https://publikhq.com/key-condom"


def _version(text):
    """"v0.1.10" -> (0, 1, 10). None when the text is not a dotted number."""
    m = re.fullmatch(r"[vV]?(\d+(?:\.\d+)*)", str(text).strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def cmd_update(a):
    """Is a newer Key Condom out? One GET to the GitHub release list. Any problem: latest is null. The person installs the update."""
    import publik
    import urllib.request
    current, latest = publik.APP_VERSION, None
    try:
        with urllib.request.urlopen(os.environ.get("KEYCONDOM_UPDATE_URL") or UPDATE_URL, timeout=5) as r:
            v = _version(json.loads(r.read(1 << 20)).get("tag_name"))
        latest = ".".join(str(x) for x in v) if v else None
    except Exception:
        latest = None
    newer = False
    if latest:
        n = max(len(_version(latest)), len(_version(current) or ()))
        pad = lambda t: tuple(t) + (0,) * (n - len(t))
        newer = pad(_version(latest)) > pad(_version(current) or ())
    print(json.dumps({"current": current, "latest": latest, "newer": newer, "url": PAGE_URL}))


# ---------- commands ----------

def cmd_grab(a):
    check_name(a.name)
    if a.app and not a.field:
        die("--app goes with --field")
    if a.app:
        bring_app(a.app)
    info = claw_json("rect") if claw_on() or a.field else None
    where = None
    if a.field:
        need_permission(info)
        if own_app(info):
            die("the front app is the terminal of the agent. Bring the app with the key to the front." + OWN_APP_HINT)
        hit = claw_json("focus", a.field) if a.field != "focused" else info.get("focus")
        if not hit or hit.get("ok") is False:
            die(f'no field matches "{a.field}". Run: keycondom fields')
        where = {k: hit[k] for k in ("x", "y", "w", "h")}
        r = subprocess.run([str(CLAW), "value", a.field], capture_output=True, timeout=10, **QUIET)
        secret = r.stdout.decode(errors="replace").strip()
        source = "the field"
    else:
        secret = (read_stdin() if a.stdin else clip_get()).strip()
        source = "stdin" if a.stdin else "the clipboard"
        if not a.stdin:
            where = spot(info, small=True)
    if not secret:
        die(f"{source} is empty")
    if "\n" in secret and not a.multiline:
        die(f"{source} holds more than one line. That is not a key. "
            "Copy the key again, or use --multiline.")
    if a.prefix and not secret.startswith(a.prefix):
        die(f'the value does not start with "{a.prefix}". Nothing is stored. Copy the key again.')
    kc_set(a.name, secret)
    created = time.time()
    idx = load_index()
    idx[a.name] = {"created": created, "ttl": a.ttl * 60, "len": len(secret)}
    save_index(idx)
    spawn("_reap", a.name, repr(created), str(a.ttl * 60))
    msg = f'Stored "{a.name}": {len(secret)} characters. It expires in {a.ttl} min.'
    claw_send("grab", name=a.name, len=len(secret), **(where or {}))
    if not a.stdin and not a.field:
        clip_set("")
        msg += " The clipboard is clear."
    if re.search(r"\s", secret):
        msg += " WARNING: the value contains spaces."
    print(msg)


def arrived(sel, secret):
    """True: the field holds the key. False: it does not. None: the field cannot be read (a password field)."""
    try:
        r = subprocess.run([str(CLAW), "value", sel], capture_output=True, timeout=10, **QUIET)
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return secret in r.stdout.decode("utf-8", errors="replace")


def arrived_soon(sel, secret, seconds=2.0):
    """An app can take a moment to show a paste. Say False only after `seconds`; a second paste would double the key."""
    end = time.time() + seconds
    while True:
        ok = arrived(sel, secret)
        if ok is not False or time.time() >= end:
            return ok
        time.sleep(0.25)


def still_front(info, secret, name):
    """Right before the paste key: the app that was checked must still be the front app. The animation start
    can take seconds, and the person may switch apps meanwhile: the paste key would then put the key into
    whatever app is in front. If the front app changed, clear the clipboard and stop."""
    now = claw_json("rect") or {}
    if (now.get("front") or {}).get("pid") != ((info or {}).get("front") or {}).get("pid"):
        if sha(clip_get()) == sha(secret):
            clip_set("")
        die(f'the front app changed before the paste, thus Key Condom did not press {PASTE_KEY}. '
            f'The clipboard is clear. The stored key "{name}" is still here. '
            "Bring the target app to the front and run the command again.", 4)


def cmd_paste(a):
    secret = need(a.name)
    if a.app:
        bring_app(a.app)
    info = claw_json("rect") if claw_on() or a.field or a.app else None
    trusted = bool(info and info.get("trusted"))
    if a.field:
        need_permission(info)
        if own_app(info):
            die("the front app is the terminal of the agent. Bring the target app to the front." + OWN_APP_HINT)
        hit = claw_json("focus", a.field)
        if not hit or not hit.get("ok"):
            die(f'no field matches "{a.field}". Run: keycondom fields')
        info = claw_json("rect")
    focus = (info or {}).get("focus")
    # Key Condom presses the paste key itself only if it is sure that a text field of another app has the focus.
    # One exception: the agent named the app with --app, and that app does not show its focus to the system
    # (an Electron app shows no focus, or only its page as a whole). The agent clicked the field; the check
    # below says if the key arrived.
    named_unknown = bool(a.app and (not focus or (focus.get("document") and not focus.get("editable"))))
    auto = trusted and (named_unknown or (focus and focus.get("editable"))) and not own_app(info) and not a.manual
    opened = claw_send("put", wait=4.0, name=a.name, len=len(secret), **spot(info)) if info else False
    clip_set(secret)
    if auto:
        sel = a.field or "focused"
        still_front(info, secret, a.name)
        subprocess.run([str(CLAW), "pastekey"], timeout=5, **QUIET)
        time.sleep(0.35)
        # the field of an app that shows only its page cannot be read back: reading the page would say "not there"
        # and a second paste would double the key
        ok = None if named_unknown else arrived_soon(sel, secret)
        if ok is False:     # the paste key went to a different place: give the field the focus again, one more time
            if a.field:
                claw_json("focus", a.field)
                time.sleep(0.2)
            clip_set(secret)
            still_front(info, secret, a.name)
            subprocess.run([str(CLAW), "pastekey"], timeout=5, **QUIET)
            time.sleep(0.5)
            ok = arrived_soon(sel, secret)
        if sha(clip_get()) == sha(secret):
            clip_set("")
        label = (focus or {}).get("label") or (focus or {}).get("role") or "focused field"
        if ok is False:
            die(f'the key "{a.name}" did not arrive in the field "{label}". The clipboard is clear. '
                "The stored key is still here. Click the field and run the command again.", 4)
        if named_unknown:
            msg = (f'Pasted "{a.name}" into the focused field of {info["front"]["name"]}. The clipboard is clear. '
                   "This app does not let Key Condom see its fields, thus this is not checked: look at the field.")
        else:
            msg = f'Pasted "{a.name}" into the field "{label}" of {info["front"]["name"]}. The clipboard is clear.'
            msg += " Checked: the field holds the key." if ok else " The field does not let Key Condom read it back, thus this is not checked."
    else:
        spawn("_clipclear", sha(secret), str(a.clear))
        why = ""
        if own_app(info):
            why = " (The front app is the terminal of the agent." + OWN_APP_HINT + ")"
        elif info and not trusted:
            why = " (No Accessibility permission: run keycondom setup.)"
        elif info and not a.manual:
            why = " (No text field has the focus.)"
        elif not info and not a.manual and not os.environ.get("KEYCONDOM_NO_CLAW"):
            why = (" (The helper did not answer: run keycondom setup.)" if CLAW.exists()
                   else " (The helper is not built: run keycondom setup.)")
        msg = (f'"{a.name}" is on the clipboard. Press {PASTE_KEY} in the target field now. '
               f"The clipboard clears in {a.clear} s.{why}")
    if a.burn:
        drop(a.name)
        msg += " The stored key is deleted."
    _ = opened
    print(msg)


def cmd_fields(a):
    if a.app:
        bring_app(a.app)
    info = claw_json("rect")
    need_permission(info)
    if own_app(info):
        die("the front app is the terminal of the agent. Bring the target app to the front." + OWN_APP_HINT)
    found = claw_json("fields") or {}
    fields = found.get("fields", [])
    if not fields:
        msg = f'No text fields found in {info["front"]["name"]}.'
        if found.get("timeout") or found.get("web") or not found:
            app = info["front"]["name"]
            if WIN and info["front"].get("bundle"):
                app = re.sub(r"\.exe$", "", info["front"]["bundle"], flags=re.I)
            msg += (" This app does not show its fields to the system (Electron apps often do not). "
                    f'Click the field, then run: keycondom paste NAME --app "{app}"')
        print(msg)
        return
    print(f'Text fields in {info["front"]["name"]}:')
    for i, f in enumerate(fields, 1):
        secure = " (secure)" if "Secure" in f.get("subrole", "") else ""
        print(f'{i:>3}  {f["label"] or "(no label)"}{secure}')


def cmd_setup(a):
    if WIN:
        src, csc = HERE / "windows" / "claw.cs", Path(os.environ.get("WINDIR", "C:/Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not CLAW.exists():
            if not (src.exists() and csc.exists()):
                die("claw.exe is not here. Download key-condom-windows.zip from the GitHub release.")
            print("Building the animation...")
            r = subprocess.run([str(HERE / "windows" / "build.cmd")], capture_output=True, text=True, cwd=str(HERE))
            if not CLAW.exists():
                die("the build failed:\n" + (r.stdout + r.stderr)[-2000:])
        print("Ready. Windows needs no permission for Key Condom.")
        return
    src = CLAW.with_suffix(".swift")
    if not CLAW.exists() or CLAW.stat().st_mtime < src.stat().st_mtime:
        print("Building the animation...")
        r = subprocess.run(["swiftc", "-O", str(src), "-o", str(CLAW)], capture_output=True, text=True)
        if r.returncode != 0:
            die("the build failed:\n" + r.stderr[-2000:])
    info = claw_json("trust") or {}
    if info.get("trusted"):
        print("Ready. Key Condom has the Accessibility permission.")
    else:
        print("macOS shows a request now. Open System Settings > Privacy & Security > Accessibility.\n"
              "Turn on the app that runs your agent (your terminal or Claude). Then run this command again.")


DEMO_TEXT = "sk-demo-4f9a-x7Q"      # the fake key of the demo. It is not a key.


def cmd_demo(a):
    info = claw_json("rect")
    if not info:
        die("the animation helper is not built. Run: keycondom setup")
    if a.phase:     # the app window: a fake dashboard gives the place of its fields; no key is read or pasted
        try:
            x, y, w, h = (int(v) for v in a.at.split(","))
        except Exception:
            die("demo --phase needs --at x,y,w,h")
        if a.phase == "grab":
            claw_send("grab", name="demo", len=16, demo=DEMO_TEXT, x=x, y=y, w=w, h=h)
            time.sleep(3.35)        # pouch, flight, cut, stretch, snap: the characters are in the condom now
        else:
            claw_send("put", wait=8.0, name="demo", len=16, x=x, y=y, w=w, h=h)
            claw_send("drop", name="demo")
        print(json.dumps({"ok": True}))
        return
    m = info["mouse"]
    claw_send("grab", name="demo", len=24, x=m["x"] - 90, y=m["y"] - 13, w=180, h=26)
    time.sleep(a.seconds)
    m = (claw_json("rect") or info)["mouse"]
    claw_send("put", wait=6.0, name="demo", len=24, x=m["x"] - 100, y=m["y"] - 16, w=200, h=32)
    claw_send("drop", name="demo")
    print("Demo done. No key was read or pasted.")


def cmd_write(a):
    if not VAR_RE.match(a.var):
        die("the variable name is not valid")
    secret = need(a.name)
    value = secret
    if re.search(r"[\s#'\"\\$`]", secret):
        value = '"' + re.sub(r'(["\\$`])', r"\\\1", secret) + '"'
    path = Path(a.file).expanduser()
    lines = path.read_text().splitlines() if path.exists() else []
    pat = re.compile(rf"^\s*(export\s+)?{re.escape(a.var)}\s*=")
    new, done = [], False
    for line in lines:
        if pat.match(line):
            if not done:
                new.append(f"{a.var}={value}")
                done = True
        else:
            new.append(line)
    if not done:
        new.append(f"{a.var}={value}")
    if path.exists():
        path.write_text("\n".join(new) + "\n")
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(new) + "\n")
    if a.burn:
        drop(a.name)
    print(f'{"Updated" if done else "Added"} {a.var} in {path}. Do not read that file.')


def cmd_run(a):
    cmd = a.cmd[1:] if a.cmd and a.cmd[0] == "--" else a.cmd
    if not cmd:
        die("give a command after '--'")
    env = os.environ.copy()
    masks = []
    for pair in a.env:
        var, _, name = pair.partition("=")
        if not VAR_RE.match(var) or not name:
            die("use -e VAR=name")
        secret = need(name)
        env[var] = secret
        mask = f"[keycondom:{name}]".encode()
        masks.append((secret.encode(), mask))
        masks.append((base64.b64encode(secret.encode()), mask))
    masks.sort(key=lambda m: -len(m[0]))
    try:
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        die(f"cannot start the command: {e}", 127)

    def pump(src, dst):
        for line in iter(src.readline, b""):
            for s, mask in masks:
                line = line.replace(s, mask)
            dst.write(line)
            dst.flush()

    threads = [threading.Thread(target=pump, args=(p.stdout, sys.stdout.buffer)),
               threading.Thread(target=pump, args=(p.stderr, sys.stderr.buffer))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    sys.exit(p.wait())


def cmd_list(a):
    idx = load_index()
    if not idx:
        print("No keys.")
        return
    now = time.time()
    print(f"{'NAME':<24} {'CHARS':>5}  EXPIRES IN")
    for name, e in sorted(idx.items()):
        left = max(0, int(e["created"] + e["ttl"] - now))
        print(f"{name:<24} {e['len']:>5}  {left // 60} min {left % 60} s")


def cmd_drop(a):
    check_name(a.name)
    drop(a.name)
    print(f'Deleted "{a.name}".')


def cmd_wipe(a):
    names = list(load_index())
    for name in names:
        drop(name)
    print(f"Deleted {len(names)} key(s).")


def _norm_path(p):
    import ntpath
    s = str(p or "").strip().strip('"')
    if not s:
        return ""
    if WIN:
        s = s.replace("/", "\\")
        try:
            if os.path.exists(s):
                s = str(Path(s).resolve())
        except Exception:
            pass
        if s.startswith("\\\\?\\"):
            s = s[4:]
        return ntpath.normpath(s).casefold()
    try:
        return str(Path(s).resolve())
    except Exception:
        return os.path.abspath(s)


def _win_argv(cmd):
    """Split a Windows command line into arguments, keeping path backslashes intact."""
    args, cur, quote, bs, in_tok = [], [], False, 0, False
    for ch in cmd or "":
        if ch == "\\":
            bs += 1
            in_tok = True
        elif ch == '"':
            cur.append("\\" * (bs // 2))
            if bs % 2 == 0:
                quote = not quote
            else:
                cur.append('"')
            bs = 0
            in_tok = True
        elif ch in (" ", "\t") and not quote:
            if bs:
                cur.append("\\" * bs)
                bs = 0
            if in_tok:
                args.append("".join(cur))
                cur, in_tok = [], False
        else:
            if bs:
                cur.append("\\" * bs)
                bs = 0
            cur.append(ch)
            in_tok = True
    if bs:
        cur.append("\\" * bs)
    if in_tok:
        args.append("".join(cur))
    return args


def _workers(timeout=8.0):
    """Running (_reap, _clipclear) workers of this program for this user: [(pid, kind, digest), ...], plus Windows claw daemon pids."""
    me = os.getpid()
    me_exes = {_norm_path(sys.executable)}
    if not FROZEN:
        me_exes.add(_norm_path(getattr(sys, "_base_executable", sys.executable)))
    me_script = None if FROZEN else _norm_path(__file__)
    workers, claw_pids = [], set()
    if WIN:
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                 "ConvertTo-Json -InputObject @(Get-CimInstance Win32_Process|"
                 "Select-Object ProcessId,ExecutablePath,CommandLine) -Compress"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, **QUIET)
            raw = r.stdout.decode("utf-8", errors="replace").strip()
            items = json.loads(raw) if raw else []
            if isinstance(items, dict):
                items = [items]
        except Exception:
            items = []
        claw_exe = _norm_path(CLAW) if CLAW.exists() else ""
        for it in items:
            try:
                pid = int(it.get("ProcessId") or 0)
            except Exception:
                continue
            if not pid or pid == me:
                continue
            argv = _win_argv(it.get("CommandLine") or "")
            exe = _norm_path(it.get("ExecutablePath") or (argv[0] if argv else ""))
            arg0 = _norm_path(argv[0]) if argv else ""
            if claw_exe and (exe == claw_exe or arg0 == claw_exe) and len(argv) >= 2 and argv[1] == "daemon":
                claw_pids.add(pid)
                continue
            if exe not in me_exes and arg0 not in me_exes:
                continue
            if FROZEN:
                if len(argv) < 2 or argv[1] not in ("_reap", "_clipclear"):
                    continue
                rest = argv[1:]
            else:
                if len(argv) < 3 or _norm_path(argv[1]) != me_script or argv[2] not in ("_reap", "_clipclear"):
                    continue
                rest = argv[2:]
            digest = rest[1].lower() if rest[0] == "_clipclear" and len(rest) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", rest[1]) else None
            workers.append((pid, rest[0], digest))
        return workers, claw_pids

    r = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        m = re.match(r"^\s*(\d+)\s+(.+)$", line)
        if not m:
            continue
        pid, cmd = int(m.group(1)), m.group(2).strip()
        if pid == me:
            continue
        for hit in re.finditer(r"\s+(_reap|_clipclear)(?=\s|$)", cmd):
            prefix = cmd[:hit.start()].strip()
            rest = cmd[hit.start():].split()
            ok = False
            if FROZEN:
                ok = _norm_path(prefix) in me_exes
            elif _norm_path(prefix) == me_script:
                ok = True
            else:
                for sp in re.finditer(r"\s+", prefix):
                    py_p, sc_p = prefix[:sp.start()].strip(), prefix[sp.end():].strip()
                    py_clean = py_p.strip('"')
                    if _norm_path(sc_p) == me_script and (
                        _norm_path(py_p) in me_exes
                        or py_clean in ("python", "python3")
                        or (os.path.isfile(py_clean) and Path(py_clean).name.lower().startswith("python"))
                    ):
                        ok = True
                        break
            if ok:
                digest = rest[1].lower() if rest[0] == "_clipclear" and len(rest) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", rest[1]) else None
                workers.append((pid, rest[0], digest))
                break
    return workers, claw_pids


def _k32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateProcess.restype = wintypes.BOOL
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.GetExitCodeProcess.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return k, wintypes


def _pid_alive(pid):
    if WIN:
        import ctypes
        if not hasattr(ctypes, "windll"):
            return False
        k, wintypes = _k32()
        h = k.OpenProcess(0x00100000, False, pid)
        if h:
            res = k.WaitForSingleObject(h, 0)
            k.CloseHandle(h)
            return res == 0x102
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = wintypes.DWORD()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(ok and code.value == 259)
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    s = r.stdout.strip()
    return bool(s) and not s.startswith("Z")


def _end_pid(pid):
    if pid == os.getpid():
        return False
    if WIN:
        import ctypes
        if hasattr(ctypes, "windll"):
            k, _ = _k32()
            h = k.OpenProcess(0x0001, False, pid)
            if not h:
                return False
            ok = k.TerminateProcess(h, 1)
            k.CloseHandle(h)
            return bool(ok) or _pid_alive(pid)
        return subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                              stdin=subprocess.DEVNULL, capture_output=True, **QUIET).returncode == 0
    import signal
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def cmd_stop():
    """Delete keys with an expiry pending, clear a matching clipboard, and end worker processes."""
    import signal
    deadline = time.monotonic() + 10.0
    for name, e in list(load_index().items()):
        if not isinstance(e, dict) or e.get("ttl") is not None:
            drop(name)
    workers, claw_pids = _workers(max(1.0, deadline - time.monotonic()))
    digests = {d for _, kind, d in workers if kind == "_clipclear" and d}
    if digests:
        try:
            if sha(clip_get()) in digests:
                clip_set("")
        except Exception:
            pass
    wait_pids = {pid for pid, _, _ in workers if _end_pid(pid)}
    quit_file = None
    if WIN and (claw_pids or daemon_alive()):
        try:
            (SPOOL / "in").mkdir(mode=0o700, parents=True, exist_ok=True)
            for f in list((SPOOL / "in").glob("*.json")):
                f.unlink(missing_ok=True)
            cid = str(time.time_ns())
            tmp = SPOOL / "in" / f".{cid}.tmp"
            tmp.write_text(json.dumps({"id": cid, "op": "quit"}))
            quit_file = SPOOL / "in" / f"{cid}.json"
            os.replace(tmp, quit_file)
        except OSError:
            pass
    kill_at, killed = time.monotonic() + 0.5, False
    while time.monotonic() < deadline:
        wait_pids = {pid for pid in wait_pids if _pid_alive(pid)}
        claw_pids = {pid for pid in claw_pids if _pid_alive(pid)}
        if not wait_pids and not claw_pids and not (WIN and quit_file and daemon_alive()):
            break
        if not WIN and wait_pids and not killed and time.monotonic() >= kill_at:
            for pid in list(wait_pids):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            killed = True
        time.sleep(0.03)
    if quit_file:
        quit_file.unlink(missing_ok=True)


def internal(argv):
    if argv[0] == "_reap":
        name, created, ttl = argv[1], float(argv[2]), float(argv[3])
        time.sleep(ttl)
        e = load_index().get(name)
        if e and abs(e["created"] - created) < 0.001:
            drop(name)
    elif argv[0] == "_clipclear":
        digest, seconds = argv[1], float(argv[2])
        time.sleep(seconds)
        if sha(clip_get()) == digest:
            clip_set("")
    elif argv[0] == "_stop":
        cmd_stop()


def main():
    if sys.platform not in ("darwin", "win32"):
        die("Key Condom runs on macOS and Windows only")
    if len(sys.argv) > 1 and sys.argv[1] in ("_reap", "_clipclear", "_stop"):
        return internal(sys.argv[1:])

    p = argparse.ArgumentParser(
        prog="keycondom",
        description="Move an API key from A to B. The agent never sees the key.")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("grab", help="store the key that is on the clipboard")
    s.add_argument("name")
    s.add_argument("--stdin", action="store_true", help="read the key from stdin, not the clipboard")
    s.add_argument("--field", help='read the key from a field of the front app: a number or label from "keycondom fields", or "focused"')
    s.add_argument("--app", help="with --field: first bring this app to the front (process name or a part of the window title)")
    s.add_argument("--prefix", help="refuse the value if it does not start with this text (example: sk-)")
    s.add_argument("--ttl", type=int, default=DEFAULT_TTL_MIN, help="minutes before the key is deleted (default 15)")
    s.add_argument("--multiline", action="store_true", help="accept a value with more than one line")
    s.set_defaults(fn=cmd_grab)

    s = sub.add_parser("paste", help="paste the key into the focused text field of the front app")
    s.add_argument("name")
    s.add_argument("--field", help='first give the focus to this field: a number or label from "keycondom fields"')
    s.add_argument("--app", help="first bring this app to the front (process name or a part of the window title); "
                                 "use it when the agent runs in a desktop app such as Claude")
    s.add_argument("--manual", action="store_true", help=f"do not press {PASTE_KEY}; only put the key on the clipboard")
    s.add_argument("--clear", type=int, default=CLIP_CLEAR_S, help=f"seconds before the clipboard clears (default {CLIP_CLEAR_S})")
    s.add_argument("--burn", action="store_true", help="delete the stored key after this use")
    s.set_defaults(fn=cmd_paste)

    s = sub.add_parser("write", help="write VAR=key into an env file")
    s.add_argument("name")
    s.add_argument("--file", required=True)
    s.add_argument("--var", required=True)
    s.add_argument("--burn", action="store_true", help="delete the stored key after this use")
    s.set_defaults(fn=cmd_write)

    s = sub.add_parser("run", help="run a command with the key in an environment variable; the output is masked")
    s.add_argument("-e", "--env", action="append", default=[], required=True, metavar="VAR=name")
    s.add_argument("cmd", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("fields", help="list the text fields of the front app (labels only)")
    s.add_argument("--app", help="first bring this app to the front (process name or a part of the window title)")
    s.set_defaults(fn=cmd_fields)
    sub.add_parser("status", help="JSON status for the app window").set_defaults(fn=cmd_status)
    s_int = sub.add_parser("integrate", help="Add Key Condom to Claude Code and/or Codex")
    s_int.add_argument("--claude", action="store_true")
    s_int.add_argument("--codex", action="store_true")
    s_int.add_argument("--json", action="store_true")
    s_int.set_defaults(fn=cmd_integrate)
    sub.add_parser("refresh", help="Update the installed command and skill files from this copy").set_defaults(fn=cmd_refresh)
    sub.add_parser("onboard", help="First-run steps in the terminal: sign in, pick the agent, add the skill").set_defaults(fn=cmd_onboard)
    sub.add_parser("open", help="Open the first-run app window (with no web view: the first-run steps in the terminal)").set_defaults(fn=cmd_open)
    s = sub.add_parser("path", help="Is the command on the PATH? On Windows --add and --remove change the PATH of the user")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--add", action="store_true", help="put the folder of the command on the PATH (Windows)")
    g.add_argument("--remove", action="store_true", help="take the folder of the command off the PATH (Windows)")
    s.set_defaults(fn=cmd_path)
    s = sub.add_parser("update", help="Is a newer Key Condom out? Prints JSON")
    s.add_argument("--check", action="store_true", help="ask GitHub for the latest release (the only thing this command does)")
    s.set_defaults(fn=cmd_update)
    sub.add_parser("login", help="Sign in with publik (a window opens for the person)").set_defaults(fn=cmd_login)
    sub.add_parser("setup", help="build the animation and ask for the Accessibility permission").set_defaults(fn=cmd_setup)
    s = sub.add_parser("demo", help="show the animation: it wraps a fake key at the pointer and puts it in at the pointer")
    s.add_argument("--seconds", type=float, default=6.0, help="time to move the pointer between grab and drop")
    s.add_argument("--phase", choices=["grab", "put"], help="the app window: one half of the demo over a fake field")
    s.add_argument("--at", help="x,y,w,h of the fake field on the screen")
    s.set_defaults(fn=cmd_demo)
    sub.add_parser("list", help="show names, lengths and expiry times").set_defaults(fn=cmd_list)
    s = sub.add_parser("drop", help="delete one key")
    s.add_argument("name")
    s.set_defaults(fn=cmd_drop)
    sub.add_parser("wipe", help="delete all keys").set_defaults(fn=cmd_wipe)

    a = p.parse_args()
    if a.command not in ("login", "setup", "drop", "wipe", "status", "integrate", "onboard", "refresh", "demo", "open", "path", "update"):
        gate()
    purge_expired()
    a.fn(a)


if __name__ == "__main__":
    main()
