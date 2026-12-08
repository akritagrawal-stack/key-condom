"""Windows CI tests of claw.exe and keycondom.py (see .github/workflows/windows.yml).

Only FAKE values are used. The tests print lengths and yes/no results, never a field value.

    python windows/test_claw.py frames|helper|overlay|e2e
    python windows/test_claw.py webview|app|bridge|signin|demo|path [installer.exe]

The last six modes test the Windows parity change (SPEC-windows-parity.md, group B). `path` runs after a
silent install of the built installer (it installs again, uninstalls and installs again; it saves the
user PATH value and type first and puts them back; it refuses to run outside GitHub Actions unless
KC_ALLOW_UNINSTALL=1).
"""
import ctypes
import ctypes.wintypes as wt
import hashlib
import http.server
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CLAW = ROOT / "claw.exe"            # keycondom.py looks for claw.exe in its own folder
FORM = HERE / "testform.exe"
OUT = ROOT / "out"
FAKE = "fake-KEY-0000-not-real-1234"
WORK = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "kc-test"
QUIET = {"creationflags": 0x08000000}                   # CREATE_NO_WINDOW, as keycondom.py does
DETACHED = {"creationflags": 0x08000000 | 0x00000200}   # and CREATE_NEW_PROCESS_GROUP
failed = []


def check(ok, what):
    print(("PASS: " if ok else "FAIL: ") + what, flush=True)
    if not ok:
        failed.append(what)
        fail_hook()


def fail_hook():
    """Set by the window modes: print the standard error (trace) of the claw.exe process that was started last."""


def claw(*args, data=None, timeout=30):
    """Run claw.exe as keycondom.py does: stdout and stderr captured through pipes."""
    return subprocess.run([str(CLAW), *args], input=data, capture_output=True, timeout=timeout, **QUIET)


def claw_json(*args, timeout=30):
    r = claw(*args, timeout=timeout)
    if r.returncode != 0:
        print(f"claw {args[0]}: exit {r.returncode}: {r.stderr.decode(errors='replace')[-800:]}")
    try:
        return json.loads(r.stdout.decode("utf-8"))
    except ValueError:
        print(f"claw {args[0]}: no JSON on stdout ({len(r.stdout)} bytes)")
        return None


def shot(name):
    OUT.mkdir(exist_ok=True)
    subprocess.run([str(FORM), "shot", str(OUT / name)], timeout=30)


def start_form():
    WORK.mkdir(parents=True, exist_ok=True)
    lenf, ready = WORK / "target-len.txt", WORK / "ready.txt"
    for f in (lenf, ready):
        f.unlink(missing_ok=True)
    form = subprocess.Popen([str(FORM), str(lenf), str(ready)])
    end = time.time() + 20
    while time.time() < end and not ready.exists():
        time.sleep(0.1)
    time.sleep(0.3)
    print("test window:", ready.read_text() if ready.exists() else "no ready file", flush=True)
    return form, lenf


def target_len(lenf, want, wait=5.0):
    end, got = time.time() + wait, None
    while time.time() < end:
        try:
            got = int(lenf.read_text().strip() or "0")
        except (OSError, ValueError):
            got = None
        if got == want:
            break
        time.sleep(0.1)
    return got


def by_label(fields, label):
    for f in fields:
        if label.lower() in f["label"].lower():
            return f
    return None


def send(spool, op, **kw):
    """A spool command, written as keycondom.py writes it."""
    cid = str(time.time_ns())
    tmp = spool / "in" / f".{cid}.tmp"
    tmp.write_text(json.dumps({"id": cid, "op": op, **kw}))
    os.replace(tmp, spool / "in" / f"{cid}.json")
    return cid


def rect(f):
    return {k: f[k] for k in ("x", "y", "w", "h")}


# ---------------------------------------------------------------- tests

def frames():
    shutil.rmtree(OUT, ignore_errors=True)
    r = claw("frames", str(OUT), timeout=120)
    print(r.stdout.decode(errors="replace").strip(), r.stderr.decode(errors="replace").strip())
    check(r.returncode == 0, "claw frames exits 0")
    for name in ("sheet.png", "close.png"):
        p = OUT / name
        check(p.exists() and p.stat().st_size > 10000, f"{name} is written ({p.stat().st_size if p.exists() else 0} bytes)")


def helper():
    info = claw_json("trust")
    check(info == {"trusted": True}, "trust: {\"trusted\": true}")
    form, lenf = start_form()
    try:
        info = claw_json("rect")
        print("rect:", json.dumps(info))
        check(bool(info) and info.get("trusted") is True and isinstance(info.get("mouse"), dict), "rect: JSON with trusted and mouse")
        check(bool(info) and (info.get("front") or {}).get("pid") == form.pid, "rect: the test window is the front app")
        fields = (claw_json("fields") or {}).get("fields", [])
        print("fields:", json.dumps(fields))
        src, dst = by_label(fields, "Source key"), by_label(fields, "Target key")
        check(src is not None and dst is not None, "fields: lists 'Source key' and 'Target key' by label")
        check(all(FAKE not in json.dumps(f) for f in fields), "fields: no field value in the output")
        check(bool(src) and src["role"] == "AXTextField" and src["editable"] is True, "fields: role AXTextField, editable")

        r = claw("value", "Source key")
        check(r.returncode == 0 and len(r.stdout) == 27, f"value 'Source key': exit {r.returncode}, {len(r.stdout)} bytes (27 expected)")
        check(r.stdout == FAKE.encode(), "value 'Source key': the bytes are the fake key")
        r = claw("value", "No such field")
        check(r.returncode == 3 and r.stdout == b"", f"value of a missing field: exit {r.returncode}, no output")

        probe = "fake-clip-üé-0000"      # non-ASCII text: UTF-8 both ways
        r1 = claw("clipset", data=probe.encode("utf-8"))
        got = claw("clipget").stdout.decode("utf-8")
        check(r1.returncode == 0 and got == probe, "clipset + clipget: round trip with UTF-8")
        claw("clipclear")
        check(claw("clipget").stdout == b"", "clipclear: the clipboard is empty")

        hit = claw_json("focus", "Target key")
        print("focus:", json.dumps(hit))
        check(bool(hit) and hit.get("ok") is True and "Target key" in hit.get("label", ""), "focus 'Target key': ok")
        info = claw_json("rect")
        f = (info or {}).get("focus") or {}
        check("Target key" in f.get("label", "") and f.get("editable") is True, "rect: the focus is on 'Target key', editable")
        claw("clipset", data=FAKE.encode())
        r = claw("pastekey")
        check(r.returncode == 0, "pastekey: exit 0")
        n = target_len(lenf, 27)
        check(n == 27, f"the target field holds {n} characters after Ctrl+V (27 expected)")
        claw("clipclear")

        hit = claw_json("focus", "nothing like this")
        check(bool(hit) and hit.get("ok") is False, "focus of a missing field: ok false")

        anc = claw_json("ancestors", str(os.getpid()))
        print("ancestors:", anc)
        check(isinstance(anc, list) and anc[:1] == [os.getpid()] and os.getppid() in anc, "ancestors: this pid, then its parents")
    finally:
        form.kill()


def overlay():
    home = WORK / "home-overlay"
    shutil.rmtree(home, ignore_errors=True)
    spool = home / "claw"
    for d in ("in", "out"):
        (spool / d).mkdir(parents=True)
    env = dict(os.environ, KEYCONDOM_HOME=str(home))
    form, lenf = start_form()
    daemon = None
    try:
        fields = (claw_json("fields") or {}).get("fields", [])
        src, dst = by_label(fields, "Source key"), by_label(fields, "Target key")
        check(src is not None and dst is not None, "overlay: both fields found")
        if not (src and dst):
            return
        send(spool, "grab", name="t", len=27, **rect(src))
        t0 = time.time()
        daemon = subprocess.Popen([str(CLAW), "daemon"], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **DETACHED)
        # a burst of screenshots over the grab: pouch, flight, cut, stretch, snap, shake
        for i, at in enumerate((1.0, 2.2, 2.9, 3.4, 4.4, 5.6)):
            time.sleep(max(0, at - (time.time() - t0)))
            shot(f"grab-{i + 1}.png")
            print(f"grab-{i + 1}.png at {time.time() - t0:.2f} s", flush=True)
        shutil.copy(OUT / "grab-4.png", OUT / "grab.png")
        pid = (spool / "pid").read_text().strip() if (spool / "pid").exists() else ""
        check(pid == str(daemon.pid), f"daemon: pid file holds its pid ({pid})")
        cid = send(spool, "put", name="t", len=27, **rect(dst))
        mark, end, seen = spool / "out" / cid, time.time() + 20, None
        while time.time() < end:
            if mark.exists():
                seen = time.time()
                break
            time.sleep(0.02)
        if seen:
            shot("put.png")
        check(seen is not None, f"daemon: the contact file out\\{cid} appears after a put"
              + (f" ({seen - t0:.2f} s after start)" if seen else ""))
        send(spool, "drop", name="t")
        time.sleep(1.4)
        shot("bin.png")
        try:
            code = daemon.wait(timeout=20)
        except subprocess.TimeoutExpired:
            code = None
        check(code == 0, f"daemon: exits with 0 after the drop (exit {code})")
        check(not (spool / "pid").exists(), "daemon: the pid file is removed at exit")
        log = spool / "daemon.log"
        if log.exists():
            print("daemon.log:\n" + log.read_text(errors="replace")[-3000:])
        check(not log.exists(), "daemon: no errors in daemon.log")
    finally:
        if daemon and daemon.poll() is None:
            daemon.kill()
        form.kill()


def e2e():
    """The real flow: keycondom.py grab from one field, paste into the other. claw.exe is next to keycondom.py."""
    home = WORK / "home-e2e"
    shutil.rmtree(home, ignore_errors=True)
    env = dict(os.environ, KEYCONDOM_HOME=str(home))
    env.pop("PUBLIK_APP_TOKEN", None)
    kc = kc_cmd()
    form, lenf = start_form()
    try:
        r = subprocess.run(kc + ["fields"], env=env, capture_output=True, text=True, timeout=60)
        print("keycondom fields:", r.returncode, r.stdout.strip(), r.stderr.strip())
        check(r.returncode == 0 and "Source key" in r.stdout and "Target key" in r.stdout, "keycondom fields: lists both")
        r = subprocess.run(kc + ["grab", "t", "--field", "Source key"], env=env, capture_output=True, text=True, timeout=60)
        print("keycondom grab:", r.returncode, r.stdout.strip(), r.stderr.strip())
        check(r.returncode == 0 and "27 characters" in r.stdout and FAKE not in r.stdout + r.stderr,
              "keycondom grab --field 'Source key': exit 0, 27 characters, the key is not in the output")
        time.sleep(2.5)
        if r.returncode == 0:
            reapers = kc_workers(kc, kinds=("_reap",))
            check(bool(reapers), "e2e: a _reap worker is running after grab (%s)" % (0 if not reapers else len(reapers)))
        shot("e2e-grab.png")
        r = subprocess.run(kc + ["paste", "t", "--field", "Target key", "--burn"], env=env, capture_output=True, text=True, timeout=90)
        print("keycondom paste:", r.returncode, r.stdout.strip(), r.stderr.strip())
        check(r.returncode == 0 and FAKE not in r.stdout + r.stderr, "keycondom paste --field 'Target key' --burn: exit 0, the key is not in the output")
        n = target_len(lenf, 27)
        check(n == 27, f"the target field holds {n} characters (27 expected)")
        check(claw("clipget").stdout == b"", "the clipboard is empty after the paste")
        r = subprocess.run(kc + ["list"], env=env, capture_output=True, text=True, timeout=60)
        check(r.returncode == 0 and "No keys." in r.stdout, "keycondom list: no keys after --burn")
        store = home / "store"
        check(not store.exists() or not any(store.iterdir()), "the store holds no file after --burn")
        shot("e2e-paste.png")
    finally:
        try:
            r_stop = subprocess.run(kc + ["_stop"], env=env, capture_output=True, text=True, timeout=30, **QUIET)
            check(r_stop.returncode == 0 and r_stop.stdout == "" and r_stop.stderr == "",
                  "e2e cleanup: _stop exits 0 with no output (exit %s)" % r_stop.returncode)
            gone = wait_for(lambda: kc_workers(kc) == [], 10, 0.3)
            check(bool(gone), "e2e cleanup: no _reap or _clipclear worker left within 10 seconds (%s)" % (kc_workers(kc),))
        except (OSError, subprocess.SubprocessError) as ex:
            check(False, "e2e cleanup: _stop failed (%s)" % ex)
        finally:
            form.kill()


# ---------------------------------------------------------------- Windows parity change: helpers
# (modes webview, app, bridge, signin, demo, path; SPEC-windows-parity.md, group B)

PAGE_URL = "https://publikhq.com/key-condom"
CLOSE_FAIL = "Key Condom could not start its program. Install Key Condom again."
FAKE_STATUS = {"token": True, "signed_in": False, "claude": False, "codex": False, "claude_found": True,
               "codex_found": True, "command": False, "signin_window": False, "fake": "status"}
FAKE_UPDATE = {"current": "0.0.1", "latest": "9.9.9", "newer": True, "url": PAGE_URL}

# A stand-in for the program that claw.exe app starts (keycondom.exe or python keycondom.py in its own folder).
# It logs each call, answers with fixed JSON and never touches a key.
FAKE_KC = r'''
import json, os, sys, time
a = sys.argv[1:]
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "calls.log"), "a") as f:
    f.write(json.dumps(a) + "\n")
c = a[0] if a else ""
if c == "status":
    print(json.dumps(%(status)s))
elif c == "login":
    m = os.environ.get("KC_FAKE_LOGIN", "")
    if m == "fail":
        sys.stderr.write("keycondom: Sign in with publik first. Run: keycondom login\n"); sys.exit(1)
    time.sleep(float(os.environ.get("KC_FAKE_LOGIN_SECONDS", "6")))
elif c == "integrate":
    print(json.dumps({"ok": True, "files": ["fake"], "args": a[1:]}))
elif c == "refresh":
    print(json.dumps({"ok": True, "refreshed": ["fake"]}))
elif c == "update":
    print(json.dumps(%(update)s))
elif c == "demo":
    time.sleep(0.3)
'''

_u = {}


def user32():
    if "u" not in _u:
        u = ctypes.windll.user32
        H, UINT, W, L = wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM
        spec = {"IsWindowVisible": ([H], wt.BOOL), "GetWindowThreadProcessId": ([H, ctypes.POINTER(wt.DWORD)], wt.DWORD),
                "GetWindowTextW": ([H, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
                "GetClassNameW": ([H, wt.LPWSTR, ctypes.c_int], ctypes.c_int),
                "GetClientRect": ([H, ctypes.POINTER(wt.RECT)], wt.BOOL),
                "ClientToScreen": ([H, ctypes.POINTER(wt.POINT)], wt.BOOL),
                "GetWindowRect": ([H, ctypes.POINTER(wt.RECT)], wt.BOOL),
                "GetWindowLongW": ([H, ctypes.c_int], ctypes.c_long), "GetWindow": ([H, UINT], H),
                "PostMessageW": ([H, UINT, W, L], wt.BOOL), "IsWindow": ([H], wt.BOOL)}
        for name, (args, res) in spec.items():
            f = getattr(u, name)
            f.argtypes, f.restype = args, res
        if hasattr(u, "GetDpiForWindow"):
            u.GetDpiForWindow.argtypes, u.GetDpiForWindow.restype = [H], UINT
        try:
            u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            u.SetProcessDPIAware()
        _u["u"] = u
    return _u["u"]


def windows_now():
    """All visible top-level windows: pid, title, class, style, client size and origin, DPI."""
    u, out = user32(), []
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, _):
        if not u.IsWindowVisible(h):
            return True
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        title, cls = ctypes.create_unicode_buffer(600), ctypes.create_unicode_buffer(260)
        u.GetWindowTextW(h, title, 600)
        u.GetClassNameW(h, cls, 260)
        cr, wr, pt = wt.RECT(), wt.RECT(), wt.POINT(0, 0)
        u.GetClientRect(h, ctypes.byref(cr))
        u.ClientToScreen(h, ctypes.byref(pt))
        u.GetWindowRect(h, ctypes.byref(wr))
        out.append({"hwnd": h, "pid": pid.value, "title": title.value, "cls": cls.value,
                    "style": u.GetWindowLongW(h, -16) & 0xFFFFFFFF, "ex": u.GetWindowLongW(h, -20) & 0xFFFFFFFF,
                    "cw": cr.right - cr.left, "ch": cr.bottom - cr.top, "cx": pt.x, "cy": pt.y,
                    "rect": (wr.left, wr.top, wr.right, wr.bottom), "owner": u.GetWindow(h, 4),
                    "dpi": u.GetDpiForWindow(h) if hasattr(u, "GetDpiForWindow") else 96})
        return True

    u.EnumWindows(proc(cb), 0)
    return out


def windows_of(pid):
    return [w for w in windows_now() if w["pid"] == pid]


def wait_for(fn, timeout=20.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


def close_window(w):
    user32().PostMessageW(w["hwnd"], 0x0010, 0, 0)     # WM_CLOSE


def png_stats(path):
    """Decode an 8 bit RGB or RGBA PNG: (width, height, distinct colors, share of the most common color)."""
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, ihdr = 8, b"", None
    while pos + 8 <= len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif typ == b"IDAT":
            idat += body
    w, h, depth, ctype, _, _, interlace = ihdr
    if depth != 8 or ctype not in (2, 6) or interlace:
        return w, h, None, None
    bpp = 3 if ctype == 2 else 4
    raw, stride = zlib.decompress(idat), w * bpp
    prev, colors, p = bytearray(stride), Counter(), 0
    for _ in range(h):
        ft = raw[p]
        row = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if ft == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 255
        elif ft == 2:
            row = bytearray((a + b) & 255 for a, b in zip(row, prev))
        elif ft == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 255
        colors.update(bytes(row[i:i + bpp]) for i in range(0, stride, bpp))
        prev = row
    return w, h, len(colors), colors.most_common(1)[0][1] / float(w * h)


def stage_dir(name, webview=True, fake=True, kc_exe=None):
    """A folder with claw.exe, app.html, the WebView2 files (when webview) and a fake program (when fake)."""
    d = WORK / name
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    shutil.copy2(CLAW, d / "claw.exe")
    shutil.copy2(ROOT / "app.html", d / "app.html")
    if webview:
        for f in CLAW.parent.iterdir():
            n = f.name.lower()
            if f.is_file() and f.suffix.lower() == ".dll" and (n.startswith("microsoft.web.webview2") or n == "webview2loader.dll"):
                shutil.copy2(f, d / f.name)
    if fake:
        (d / "keycondom.py").write_text(FAKE_KC % {"status": repr(FAKE_STATUS), "update": repr(FAKE_UPDATE)})
    if kc_exe:
        shutil.copy2(kc_exe, d / "keycondom.exe")
    return d


def app_env(name, real_profile=False, **extra):
    home = WORK / ("home-" + name)
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    env = dict(os.environ, KEYCONDOM_HOME=str(home / ".keycondom"), PUBLIK_ORIGIN="http://127.0.0.1:9")
    if not real_profile:
        env["USERPROFILE"] = str(home)
    for k in ("PUBLIK_APP_TOKEN", "KEYCONDOM_AUTODEMO", "KEYCONDOM_APP_QUERY", "KEYCONDOM_APP_SHOT",
              "KEYCONDOM_TEST_PRESS", "KC_FAKE_LOGIN"):
        env.pop(k, None)
    env["KEYCONDOM_WEBVIEW_TRACE"] = "1"          # claw trace: lines on standard error (None in `extra` turns it off)
    env.update(extra)
    for k in [k for k, v in env.items() if v is None]:
        del env[k]
    return env


_procs = []
EXIT_NAMES = {69: "69 = start-up failed", 70: "70 = the web view was not ready within 20 seconds"}


def _drain(stream, sink):
    try:
        for chunk in iter(lambda: stream.read(4096), b""):
            sink.append(chunk)
    except (OSError, ValueError):
        pass


def popen(exe, args, env, cwd=None):
    p = subprocess.Popen([str(exe), *args], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, **QUIET)
    p.kc_name = " ".join([Path(str(exe)).name] + [str(a)[:60] for a in args])
    p.kc_out, p.kc_err = [], []
    p.kc_threads = [threading.Thread(target=_drain, args=(p.stdout, p.kc_out), daemon=True),
                    threading.Thread(target=_drain, args=(p.stderr, p.kc_err), daemon=True)]
    for t in p.kc_threads:
        t.start()
    _procs.append(p)
    return p


def finish(p, timeout=20):
    timed_out = False
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        p.kill()
        p.wait()
    for t in p.kc_threads:
        t.join(3)
    out = b"".join(p.kc_out).decode("utf-8", "replace")
    err = b"".join(p.kc_err).decode("utf-8", "replace")
    return (None if timed_out else p.returncode), out, err


def _show_trace():
    if not _procs:
        return
    p = _procs[-1]
    code = p.poll()
    err = b"".join(p.kc_err).decode("utf-8", "replace")
    state = "still running" if code is None else "exit code %s" % EXIT_NAMES.get(code, code)
    lines = err.splitlines()[-40:]
    print("    standard error of '%s' (%s), last %d lines:" % (p.kc_name, state, len(lines)), flush=True)
    for x in lines:
        print("    | " + x[:300], flush=True)


fail_hook = _show_trace


def calls(stage):
    f = stage / "calls.log"
    if not f.exists():
        return []
    return [json.loads(x) for x in f.read_text().splitlines() if x.strip()]


def scale_of(w):
    return w["dpi"] / 96.0


def temp_dirs():
    t = Path(tempfile.gettempdir())
    try:
        return {p for p in t.iterdir() if p.is_dir()}
    except OSError:
        return set()


def webview_data_dirs(before):
    """Folders that appeared in %TEMP% since `before` and hold a WebView2 user data folder (EBWebView)."""
    return {p for p in temp_dirs() - before if (p / "EBWebView").exists() or any(p.glob("*/EBWebView"))}


def webview_temp_dirs():
    """All keycondom-webview-* folders currently under %TEMP%."""
    t = Path(os.environ.get("TEMP") or tempfile.gettempdir())
    try:
        return {p for p in t.iterdir()
                if p.is_dir() and not p.is_symlink() and p.name.lower().startswith("keycondom-webview-")}
    except OSError:
        return set()


def cleanup_webview_dirs(before):
    """Remove keycondom-webview-* folders under %TEMP% that appeared during this mode and are not held open."""
    removed = 0
    pending = [(p, False) for p in sorted(webview_temp_dirs() - before)]
    for attempt in range(4):
        if not pending:
            break
        if attempt > 0:
            time.sleep(0.5)
        still = []
        for p, claimed in pending:
            if not p.exists():
                if claimed:
                    removed += 1
                continue
            target = p
            if not claimed:
                # On Windows, renaming a folder fails if any process holds an open handle inside it,
                # so we never partially delete a folder that a running process still uses.
                probe = p.with_name("%s.kc-del-%d" % (p.name, os.getpid()))
                try:
                    os.rename(p, probe)
                except OSError:
                    still.append((p, False))
                    continue
                target = probe
            shutil.rmtree(target, ignore_errors=True)
            if not target.exists():
                removed += 1
            else:
                still.append((target, True))
        pending = still
    print("cleanup: removed %d keycondom-webview-* folder(s) under %%TEMP%%" % removed, flush=True)
    return removed


# ---- a minimal DevTools client (WebView2 honors WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS), only for the bridge and
# ---- navigation checks that a page parameter cannot reach

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cdp_targets(port):
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=2) as r:
            return json.loads(r.read().decode())
    except (OSError, ValueError):
        return None


class WS:
    def __init__(self, url):
        m = re.match(r"ws://([^:/]+):(\d+)(/.*)", url)
        self.s = socket.create_connection((m.group(1), int(m.group(2))), timeout=10)
        key = "dGhlIHNhbXBsZSBub25jZQ=="
        self.s.sendall(("GET %s HTTP/1.1\r\nHost: %s:%s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (m.group(3), m.group(1), m.group(2), key)).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        if b" 101 " not in buf.split(b"\r\n")[0]:
            raise OSError("websocket refused: " + buf[:80].decode(errors="replace"))
        self.n = 0

    def _read(self, n):
        b = b""
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c:
                raise OSError("closed")
            b += c
        return b

    def send(self, text):
        d = text.encode()
        mask = os.urandom(4)
        head = b"\x81"
        if len(d) < 126:
            head += bytes([0x80 | len(d)])
        elif len(d) < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", len(d))
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", len(d))
        self.s.sendall(head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(d)))

    def recv(self):
        msg = b""
        while True:
            b1, b2 = self._read(2)
            ln = b2 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read(8))[0]
            body = self._read(ln)
            op = b1 & 0x0F
            if op in (1, 0):
                msg += body
                if b1 & 0x80:
                    return msg.decode("utf-8", "replace")
            elif op == 8:
                raise OSError("closed")

    def call(self, method, **params):
        self.n += 1
        self.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self.recv())
            if m.get("id") == self.n:
                return m

    def eval(self, expr):
        m = self.call("Runtime.evaluate", expression=expr, returnByValue=True)
        return ((m.get("result") or {}).get("result") or {}).get("value")

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def open_cdp(port, timeout=20, url_part="app.html"):
    seen_urls = []

    def page():
        t = cdp_targets(port)
        for x in t or []:
            u = x.get("url")
            if u is not None and u not in seen_urls:
                seen_urls.append(u)
            if (x.get("type") == "page" and x.get("webSocketDebuggerUrl")
                    and (not url_part or (u and url_part in u))):
                return x
        return None

    t = wait_for(page, timeout)
    return (WS(t["webSocketDebuggerUrl"]), t, seen_urls) if t else (None, None, seen_urls)


class Origin:
    """A fake publik origin on 127.0.0.1 for the sign-in window. Records each request."""

    def __init__(self):
        self.hits = []
        self.recs = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path, _, query = self.path.partition("?")
                outer.hits.append({"t": time.time(), "path": path, "query": query, "cookie": self.headers.get("Cookie", "")})
                if path == "/rec":
                    outer.recs.append(query)
                    return self.out("ok", "text/plain")
                self.out(outer.page(path, query))

            def out(self, body, ctype="text/html; charset=utf-8"):
                b = body.encode()
                self.send_response(200)
                self.send_header("content-type", ctype)
                self.send_header("set-cookie", "kcsess=fake1; Path=/")
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        self.origin = "http://127.0.0.1:%d" % self.port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def page(self, path, query):
        head = "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Fake publik</title></head><body>"
        if path == "/embed/gotodone":
            d = re.search(r"delay=(\d+)", query)
            return head + "<p>going</p><script>setTimeout(function(){location.href='/embed/done'},%s)</script></body></html>" % (d.group(1) if d else "1500")
        if path == "/embed/done":
            return head + "<p>done</p></body></html>"
        if path in ("/embed/auto", "/embed/stay"):
            target = "/embed/pop-auto" if path.endswith("auto") else "/embed/pop-stay"
            return head + "<p>Fake sign-in</p><button onclick=\"window.open('%s','_blank')\">Open popup</button></body></html>" % target
        if path == "/embed/pop-auto":
            return head + "<p>popup</p><script>setTimeout(function(){window.close()},1500)</script></body></html>"
        if path == "/embed/pop-stay":
            return head + "<p>popup that stays</p></body></html>"
        if path == "/embed/paste":
            return head + ("<input aria-label='Code' autofocus style='width:300px;height:40px'>"
                           "<script>var i=document.querySelector('input');i.focus();"
                           "i.addEventListener('input',function(){fetch('/rec?len='+i.value.length)});</script></body></html>")
        return head + "<p>Fake sign-in</p></body></html>"

    def seen(self, path):
        return [h for h in self.hits if h["path"] == path]

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# ---------------------------------------------------------------- Windows parity change: tests

def need_claw():
    if not CLAW.exists():
        check(False, "claw.exe exists next to keycondom.py")
        return False
    return True


def webview():
    """claw.exe webview: JSON and exit code, fast, no window."""
    if not need_claw():
        return
    t0 = time.time()
    p = popen(CLAW, ["webview"], dict(os.environ))
    seen = []
    while p.poll() is None and time.time() - t0 < 10:
        seen += windows_of(p.pid)
        time.sleep(0.05)
    code, out, err = finish(p, 10)
    el = time.time() - t0
    print("webview:", code, out.strip(), err.strip(), "%.2f s" % el)
    check(code == 0 and out.strip() != "" and json.loads(out) == {"webview": True},
          "claw webview with the WebView2 files and a runtime: {\"webview\": true}, exit 0")
    check(el < 2.0, "claw webview answers within 2 seconds (%.2f s)" % el)
    check(not seen, "claw webview opens no window")
    # the files are missing: false and exit 1
    st = stage_dir("webview-nofiles", webview=False, fake=False)
    t0 = time.time()
    r = subprocess.run([str(st / "claw.exe"), "webview"], capture_output=True, timeout=20, **QUIET)
    check(r.returncode == 1 and json.loads(r.stdout.decode() or "null") == {"webview": False},
          "claw webview without the WebView2 files: {\"webview\": false}, exit 1 (exit %s)" % r.returncode)
    check(time.time() - t0 < 2.0, "claw webview without the files answers within 2 seconds")
    # the runtime is missing (a fixed runtime folder that is empty): false and exit 1
    empty = WORK / "empty-runtime"
    empty.mkdir(parents=True, exist_ok=True)
    st2 = stage_dir("webview-noruntime", webview=True, fake=False)
    r = subprocess.run([str(st2 / "claw.exe"), "webview"], capture_output=True, timeout=20,
                       env=dict(os.environ, WEBVIEW2_BROWSER_EXECUTABLE_FOLDER=str(empty)), **QUIET)
    check(r.returncode == 1 and json.loads(r.stdout.decode() or "null") == {"webview": False},
          "claw webview with no runtime (empty WEBVIEW2_BROWSER_EXECUTABLE_FOLDER): {\"webview\": false}, exit 1 (exit %s)" % r.returncode)


APP_SCREENS = ["page=signin", "page=os", "page=agent&os=windows", "page=steps&agent=claude",
               "page=steps&agent=both&added=1"]


def work_area():
    r = wt.RECT()
    ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)     # SPI_GETWORKAREA
    return r


def screen_text():
    work = work_area()
    gm = ctypes.windll.user32.GetSystemMetrics
    return "screen %dx%d, work area %dx%d" % (gm(0), gm(1), work.right - work.left, work.bottom - work.top)


def app_height_expected(w, sc):
    """Addendum 2 item 1: client 600 x 790 when the work area is tall enough (790 logical plus the caption and frame
    of this window, measured as outer rect minus client rect), else 600 wide, shorter than 790, inside the work area.
    Returns (full size expected, caption and frame height in pixels)."""
    work = work_area()
    l, t, r, b = w["rect"]
    chrome = (b - t) - w["ch"]
    return (work.bottom - work.top) >= 790 * sc + chrome, chrome


def size_check(w, lw, lh, label):
    """Addendum 2 item 1 for any window of the program: the exact client size (lw x lh logical pixels) when the work
    area allows it (height plus caption and frame, measured as outer rect minus client rect); otherwise the width is
    kept, the client is shorter, and the whole window is inside the work area."""
    sc = scale_of(w)
    work = work_area()
    l, t, r, b = w["rect"]
    chrome = (b - t) - w["ch"]
    full = (work.bottom - work.top) >= lh * sc + chrome
    info = "client %d x %d at DPI factor %.2f, caption and frame %d px, %s" % (w["cw"], w["ch"], sc, chrome, screen_text())
    if full:
        check(abs(w["cw"] - lw * sc) <= 2 and abs(w["ch"] - lh * sc) <= 2,
              "%s: the work area is tall enough, so the client size is %d x %d logical pixels (%s)" % (label, lw, lh, info))
    else:
        check(abs(w["cw"] - lw * sc) <= 2 and 0 < w["ch"] < lh * sc,
              "%s: small screen: the client keeps the width %d and is shorter than %d logical pixels (%s)" % (label, lw, lh, info))
        check(l >= work.left - 8 and t >= work.top - 8 and r <= work.right + 8 and b <= work.bottom + 8,
              "%s: small screen: the whole window is inside the work area (window %d,%d,%d,%d; %s)" % (label, l, t, r, b, screen_text()))
    return full


def click_at(x, y):
    """One real left click of the mouse at a screen position."""
    u = ctypes.windll.user32
    u.SetCursorPos(int(x), int(y))
    time.sleep(0.15)
    u.mouse_event(0x0002, 0, 0, 0, 0)       # MOUSEEVENTF_LEFTDOWN
    time.sleep(0.05)
    u.mouse_event(0x0004, 0, 0, 0, 0)       # MOUSEEVENTF_LEFTUP
    time.sleep(0.3)


def app():
    """claw.exe app: window geometry, picture of every screen, closing, no runtime, user data folder."""
    if not need_claw():
        return
    st = stage_dir("app")
    sc = 1.0
    exp_ch = 790.0
    # 1. the window itself
    before = temp_dirs()
    p = popen(st / "claw.exe", ["app"], app_env("app", KEYCONDOM_APP_QUERY="page=os"))
    w = wait_for(lambda: next((x for x in windows_of(p.pid) if x["title"] == "Key Condom"), None), 30)
    check(w is not None, "claw app: a window titled 'Key Condom' opens")
    if w:
        sc = scale_of(w)
        print("window: client %dx%d at %d,%d dpi %d style %08x ex %08x" % (w["cw"], w["ch"], w["cx"], w["cy"], w["dpi"], w["style"], w["ex"]))
        full, chrome = app_height_expected(w, sc)
        work = work_area()
        l, t, r, b = w["rect"]
        info = "client %d x %d at DPI factor %.2f, caption and frame %d px, %s" % (w["cw"], w["ch"], sc, chrome, screen_text())
        if full:
            check(abs(w["cw"] - 600 * sc) <= 2 and abs(w["ch"] - 790 * sc) <= 2,
                  "the work area is tall enough, so the client size is 600 x 790 logical pixels (%s)" % info)
        else:
            check(abs(w["cw"] - 600 * sc) <= 2 and w["ch"] < 790 * sc and w["ch"] > 0,
                  "small screen: the client is 600 wide and shorter than 790 logical pixels (%s)" % info)
            check(l >= work.left - 8 and t >= work.top - 8 and r <= work.right + 8 and b <= work.bottom + 8,
                  "small screen: the whole window is inside the work area (window %d,%d,%d,%d; %s)" % (l, t, r, b, screen_text()))
        exp_ch = w["ch"] if not full else 790 * sc
        check(not (w["style"] & 0x00040000), "the window has no sizing border (not resizable)")
        check(not (w["style"] & 0x00010000), "the window has no maximize button")
        check(bool(w["style"] & 0x00020000) and bool(w["style"] & 0x00080000), "the window has a minimize button and a system menu (close)")
        check(not (w["ex"] & 0x00000080) and not w["owner"], "the window has a taskbar button (no tool window, no owner)")
        u = user32()
        work = wt.RECT()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0)     # SPI_GETWORKAREA
        l, t, r, b = w["rect"]
        mx, my = (l + r) / 2.0, (t + b) / 2.0
        wx, wy = (work.left + work.right) / 2.0, (work.top + work.bottom) / 2.0
        check(abs(mx - wx) <= 40 and abs(my - wy) <= 40, "the window is centered on the main screen (center %d,%d, screen %d,%d)" % (mx, my, wx, wy))
        data = webview_data_dirs(before)
        check(len(data) >= 1, "a new WebView2 user data folder exists under %%TEMP%% while the window is open (%d)" % len(data))
        close_window(w)
    code, out, err = finish(p, 20)
    check(code == 0, "closing the window ends the process with exit code 0 (exit %s) %s" % (code, err.strip()[-200:]))
    if w:
        left = [d for d in webview_data_dirs(before)]
        check(not left, "the user data folder is deleted when the window closes (%s left)" % len(left))
    # 2. a picture of every screen
    OUT.mkdir(exist_ok=True)
    hashes = {}
    for i, q in enumerate(APP_SCREENS):
        shot_path = OUT / ("app-%d.png" % i)
        shot_path.unlink(missing_ok=True)
        t0 = time.time()
        p = popen(st / "claw.exe", ["app"], app_env("app", KEYCONDOM_APP_QUERY=q, KEYCONDOM_APP_SHOT=str(shot_path)))
        code, out, err = finish(p, 60)
        el = time.time() - t0
        ok = shot_path.exists()
        check(code == 0 and ok, "app [%s] with KEYCONDOM_APP_SHOT: exit 0 and a picture (exit %s, %.1f s) %s" % (q, code, el, err.strip()[-200:]))
        check(el >= 2.5, "app [%s]: the picture is taken about 3 seconds after the page has loaded (%.1f s)" % (q, el))
        if not ok:
            continue
        stats = png_stats(shot_path)
        print("  picture:", stats)
        check(stats is not None, "app [%s]: the file is a PNG" % q)
        if stats:
            w_, h_, colors, top = stats
            check(abs(w_ - 600 * sc) <= 0.03 * 600 * sc and abs(h_ - exp_ch) <= 0.03 * exp_ch,
                  "app [%s]: the picture is the client area, %d x %d expected, got %d x %d (%s)" % (q, 600 * sc, exp_ch, w_, h_, screen_text()))
            check(colors is None or (colors >= 8 and top < 0.97),
                  "app [%s]: the picture is not blank (%s colors, most common %.0f%%)" % (q, colors, (top or 0) * 100))
        hashes[q] = hashlib.sha256(shot_path.read_bytes()).hexdigest()
    check(len(set(hashes.values())) == len(hashes), "every screen gives its own picture (%d pictures, %d different)" % (len(hashes), len(set(hashes.values()))))
    # the demo hook adds ?autodemo=1
    shot_path = OUT / "app-demo.png"
    shot_path.unlink(missing_ok=True)
    p = popen(st / "claw.exe", ["app"], app_env("app", KEYCONDOM_APP_QUERY="page=os", KEYCONDOM_AUTODEMO="1", KEYCONDOM_APP_SHOT=str(shot_path)))
    code, out, err = finish(p, 60)
    same = shot_path.exists() and hashlib.sha256(shot_path.read_bytes()).hexdigest() == hashes.get("page=os")
    check(code == 0 and shot_path.exists() and not same, "KEYCONDOM_AUTODEMO=1 opens the demo view (exit %s, picture differs from the os screen)" % code)
    # 3. no runtime / no files: exit 69, one line, no window
    for what, st2, extra in (("the WebView2 files are missing", stage_dir("app-nofiles", webview=False), {}),
                             ("the runtime is missing", stage_dir("app-noruntime"), {"WEBVIEW2_BROWSER_EXECUTABLE_FOLDER": str(WORK / "empty-runtime")})):
        extra = dict(extra, KEYCONDOM_WEBVIEW_TRACE=None)
        (WORK / "empty-runtime").mkdir(parents=True, exist_ok=True)
        p = popen(st2 / "claw.exe", ["app"], app_env("app", **extra))
        seen, end = [], time.time() + 20
        while p.poll() is None and time.time() < end:
            seen += windows_of(p.pid)
            time.sleep(0.05)
        code, out, err = finish(p, 5)
        lines = [x for x in err.splitlines() if x.strip()]
        check(code == 69, "app when %s: exit code 69 (exit %s)" % (what, code))
        check(len(lines) == 1, "app when %s: one line on standard error (%d)" % (what, len(lines)))
        check(not seen, "app when %s: no window" % what)


def bridge():
    """The bridge: the title hook, the fake program, argument filtering, DPI scaling, responsiveness, navigation."""
    if not need_claw():
        return
    # 1. the page parameter: the window title carries the reply
    for op, want, called in (("status", FAKE_STATUS, ["status"]), ("update", FAKE_UPDATE, ["update", "--check"]),
                             ("refresh", {"ok": True, "refreshed": ["fake"]}, ["refresh"])):
        st = stage_dir("bridge-" + op)
        p = popen(st / "claw.exe", ["app"], app_env("bridge-" + op, KEYCONDOM_APP_QUERY="bridge=" + op))
        pre = "bridge %s " % op
        w = wait_for(lambda: next((x for x in windows_of(p.pid) if x["title"].startswith(pre)), None), 40)
        check(w is not None, "bridge=%s: the window title starts with '%s'" % (op, pre))
        if w:
            try:
                got = json.loads(w["title"][len(pre):])
            except ValueError:
                got = None
            check(got == want, "bridge=%s: the title carries the JSON of the reply" % op)
            check(called in calls(st), "bridge=%s: native ran %s (%s)" % (op, called, calls(st)))
            close_window(w)
        code, out, err = finish(p, 20)
        check(code == 0, "bridge=%s: the window closes with exit 0 (exit %s)" % (op, code))
    st = stage_dir("bridge-plain")
    p = popen(st / "claw.exe", ["app"], app_env("bridge-plain", KEYCONDOM_APP_QUERY="page=os"))
    w = wait_for(lambda: next((x for x in windows_of(p.pid) if x["title"] == "Key Condom"), None), 30)
    time.sleep(3)
    ws_ = windows_of(p.pid)
    check(w is not None and all(x["title"] == "Key Condom" for x in ws_), "without the bridge parameter the window title stays 'Key Condom'")
    wait_for(lambda: ["refresh"] in calls(st), 10)
    c = calls(st)
    check(["refresh"] in c, "the app window calls refresh at start (%s)" % c)
    check(["update", "--check"] in c, "the app window calls update --check at start (%s)" % c)
    check(["status"] in c, "the app window calls status at start")
    if w:
        close_window(w)
    finish(p, 20)

    # 2. the program cannot start
    st = stage_dir("bridge-nostart", fake=False)
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    p = popen(st / "claw.exe", ["app"], app_env("bridge-nostart", KEYCONDOM_APP_QUERY="bridge=status", PATH=sysroot + r"\System32"))
    w = wait_for(lambda: next((x for x in windows_of(p.pid) if x["title"].startswith("bridge status ")), None), 40)
    check(w is not None, "no program: the page still gets an answer")
    if w:
        try:
            got = json.loads(w["title"][len("bridge status "):])
        except ValueError:
            got = None
        check(got == {"error": CLOSE_FAIL}, "no program: the reply is the 'could not start its program' error (%s)" % w["title"][:120])
        close_window(w)
    finish(p, 20)

    # 3. keycondom.exe in the folder wins over python keycondom.py
    csc = next((q for q in (Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / sub / "v4.0.30319" / "csc.exe"
                            for sub in ("Framework64", "Framework")) if q.exists()), None)
    if csc:
        src = WORK / "fakekc.cs"
        src.write_text('class P{static int Main(string[] a){System.Console.WriteLine("{\\"fake\\":\\"exe\\",\\"n\\":" + a.Length + "}");return 0;}}')
        exe = WORK / "fakekc.exe"
        r = subprocess.run([str(csc), "/nologo", "/out:" + str(exe), str(src)], capture_output=True, **QUIET)
        if exe.exists():
            st = stage_dir("bridge-exe", kc_exe=exe)
            p = popen(st / "claw.exe", ["app"], app_env("bridge-exe", KEYCONDOM_APP_QUERY="bridge=status"))
            w = wait_for(lambda: next((x for x in windows_of(p.pid) if x["title"].startswith("bridge status ")), None), 40)
            check(w is not None and '"exe"' in w["title"], "keycondom.exe next to claw.exe is run in place of python keycondom.py")
            if w:
                close_window(w)
            finish(p, 20)
        else:
            print("skip: could not compile the fake keycondom.exe:", r.stderr.decode(errors="replace")[:200])
    else:
        print("skip: no csc.exe, the keycondom.exe preference is not tested")

    # 4. ops sent from the page (through DevTools), while a fake login blocks
    # Keep the real USERPROFILE here because WebView2 on some Windows 11 machines ignores
    # --remote-debugging-port when USERPROFILE points to a fake folder. This is safe because
    # KEYCONDOM_HOME stays a temp folder, PUBLIK_ORIGIN is fake, st contains only claw.exe and
    # the staged fake keycondom.py (no keycondom.exe), and every op sent here (status, integrate,
    # refresh, update, demo_grab, demo_put, demo, login) is answered by that staged fake program,
    # which only appends to calls.log and prints fixed JSON (never writing skill files, PATH, or
    # anything under USERPROFILE). We also verify that status came from the staged fake program
    # before sending integrate or any other op.
    port = free_port()
    st = stage_dir("bridge-ops")
    env = app_env("bridge-ops", real_profile=True, KEYCONDOM_APP_QUERY="page=os", KC_FAKE_LOGIN_SECONDS="6",
                  WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS="--remote-debugging-port=%d" % port)
    print("bridge ops: USERPROFILE mode = real (not overridden; KEYCONDOM_HOME=%s)" % env["KEYCONDOM_HOME"], flush=True)
    p = popen(st / "claw.exe", ["app"], env)
    w = wait_for(lambda: next((x for x in windows_of(p.pid) if x["title"] == "Key Condom"), None), 40)
    if w is None:
        check(False, "bridge ops: the 'Key Condom' window did not open within 40 seconds (process %s)"
              % ("still running" if p.poll() is None else "ended with exit %s" % p.poll()))
        if p.poll() is None:
            p.kill()
            p.wait()
        return
    ws, target, seen_urls = open_cdp(port, 20, url_part="app.html")
    if ws is None:
        check(False, "bridge ops: DevTools still did not open with the real USERPROFILE: "
              "no page target with 'app.html' appeared on port %d within 20 seconds "
              "after the window appeared (the test sets WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=%d; "
              "target URLs seen: %s)" % (port, port, seen_urls or "none"))
        if p.poll() is None:
            p.kill()
            p.wait()
        return
    check(True, "DevTools reached the page")
    try:
        check("app.html" in target["url"] and target["url"].startswith(("file:", "http")),
              "the window shows the local app.html (%s)" % target["url"].split("?")[0][-60:])
        ready = wait_for(lambda: ws.eval("document.readyState === 'complete' && typeof call === 'function'"), 10, 0.1)
        if not ready:
            check(False, "bridge ops: app.html was not ready within 10 seconds (readyState=%r, typeof call=%r)"
                  % (ws.eval("document.readyState"), ws.eval("typeof call")))
            if p.poll() is None:
                p.kill()
                p.wait()
            return
        check(True, "app.html is ready before sending ops")
        ws.eval("(function(){if(window.__kct)return;window.__kct={};var o=window.__reply;"
                "window.__reply=function(id,t){if(id>=90000){window.__kct[id]=t}else if(o){o(id,t)}}})()")
        known = {x["hwnd"] for x in windows_now()}

        def post(i, op, args=(), rect=None):
            m = {"id": i, "op": op, "args": list(args)}
            if rect:
                m["rect"] = rect
            ws.eval("window.chrome.webview.postMessage(%s)" % json.dumps(m))

        def reply(i, timeout=15):
            v = wait_for(lambda: ws.eval("window.__kct && window.__kct[%d]" % i), timeout, 0.1)
            try:
                return json.loads(v) if isinstance(v, str) else None
            except ValueError:
                return None

        post(90001, "status")
        r1 = reply(90001)
        check(r1 == FAKE_STATUS, "op status: the reply is the JSON that status prints")
        if r1 != FAKE_STATUS or ["status"] not in calls(st):
            check(False, "bridge ops: status was not answered by the staged fake program "
                  "(stopping before other ops to protect the real USERPROFILE)")
            if p.poll() is None:
                p.kill()
                p.wait()
            return
        post(90002, "no_such_op")
        check(reply(90002) == {}, "an unknown op gets {}")
        post(90003, "integrate", ["--claude", "--evil", "; calc", "--codex"])
        r = reply(90003)
        c = [x for x in calls(st) if x[:1] == ["integrate"]][-1:]
        check(bool(c) and "--json" in c[0] and set(c[0][1:]) == {"--json", "--claude", "--codex"},
              "op integrate: only --claude and --codex pass from args (%s)" % c)
        check(isinstance(r, dict) and r.get("ok") is True, "op integrate: the reply is the JSON it prints")
        post(90004, "integrate", ["--claude --codex", "--json", "x"])
        reply(90004)
        c = [x for x in calls(st) if x[:1] == ["integrate"]][-1:]
        check(bool(c) and set(c[0][1:]) == {"--json"}, "op integrate: nothing else passes (%s)" % c)
        post(90005, "refresh")
        check((reply(90005) or {}).get("refreshed") == ["fake"], "op refresh: the JSON it prints")
        post(90006, "update")
        check(reply(90006) == FAKE_UPDATE, "op update: the JSON of update --check")
        # the demo ops: the page rectangle becomes screen pixels
        w = next((x for x in windows_of(p.pid) if x["title"] == "Key Condom"), w)
        sc = scale_of(w)
        post(90007, "demo_grab", rect=[10, 20, 300, 40])
        r7 = reply(90007)
        post(90008, "demo_put", rect=[11.5, 200, 250, 36])
        r8 = reply(90008)
        check(r7 == {"ok": True} and r8 == {"ok": True}, "ops demo_grab and demo_put: {\"ok\":true} when they end")
        dc = [x for x in calls(st) if x[:1] == ["demo"]]
        check(len(dc) >= 2 and dc[-2][:3] == ["demo", "--phase", "grab"] and dc[-1][:3] == ["demo", "--phase", "put"] and dc[-2][3] == "--at",
              "demo ops run 'demo --phase grab|put --at x,y,w,h' (%s)" % dc[-2:])
        if len(dc) >= 2:
            def want(rc):
                return [w["cx"] + rc[0] * sc, w["cy"] + rc[1] * sc, rc[2] * sc, rc[3] * sc]
            for got, rc in ((dc[-2][4], [10, 20, 300, 40]), (dc[-1][4], [11.5, 200, 250, 36])):
                nums = [float(v) for v in got.split(",")]
                ok = len(nums) == 4 and all(abs(a - b) <= 2.5 for a, b in zip(nums, want(rc)))
                check(ok, "demo --at is the page rectangle in screen pixels: got %s, expected about %s at DPI factor %.2f"
                      % (got, ",".join("%.0f" % v for v in want(rc)), sc))
        post(90009, "demo")
        check(reply(90009) == {"ok": True} and ["demo"] in calls(st), "op demo: runs 'demo', reply {\"ok\":true}")
        # login blocks; the window and other ops stay responsive
        t0 = time.time()
        post(90010, "login")
        time.sleep(0.8)
        post(90011, "status")
        r11 = reply(90011, 4)
        still = ws.eval("window.__kct && window.__kct[90010]")
        check(r11 == FAKE_STATUS and not still, "login blocks, and status still answers while it waits (%.1f s)" % (time.time() - t0))
        check(wait_for(lambda: u_responds(w), 3), "the window answers messages while login blocks")
        check(reply(90010, 20) == {"ok": True}, "op login: {\"ok\":true} on exit 0")
        # no console window flashes while ops run
        base = {x["hwnd"] for x in windows_now()}
        flashed = set()
        for i in range(12):
            post(90020 + i, "status")
            for _ in range(10):
                for x in windows_now():
                    if x["hwnd"] not in base and x["pid"] != p.pid and x["cls"] in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
                        flashed.add(x["hwnd"])
                time.sleep(0.01)
        check(not flashed, "no console window shows while native starts the program")
        # navigation away from the local page is refused
        origin = Origin()
        try:
            ws.eval("location.href = %s" % json.dumps(origin.origin + "/away-js"))
            ws.call("Page.navigate", url=origin.origin + "/away-cdp")
            time.sleep(2.5)
            check(not origin.hits, "navigation to another address is cancelled (the server got %d requests: %s)"
                  % (len(origin.hits), ", ".join("GET %s%s" % (h["path"], "?" + h["query"] if h["query"] else "") for h in origin.hits) or "none"))
            t = next((x for x in (cdp_targets(port) or []) if x.get("type") == "page"), {})
            check("app.html" in t.get("url", "") and "127.0.0.1:%d" % origin.port not in t.get("url", ""),
                  "the page is still the local app.html after the attempts (%s)" % t.get("url", "")[:80])
            check(ws.eval("document.title") is not None, "the page still answers after the attempts")
        finally:
            origin.close()
        # quit closes the window
        post(90100, "quit")
    finally:
        ws.close()
    code, out, err = finish(p, 20)
    check(code == 0, "op quit: closes the window, exit 0 (exit %s)" % code)


def u_responds(w):
    """A message sent to the window is answered (the UI thread is not blocked)."""
    r = ctypes.c_size_t()
    ok = ctypes.windll.user32.SendMessageTimeoutW(wt.HWND(w["hwnd"]), 0, 0, 0, 2, 1500, ctypes.byref(r))   # SMTO_ABORTIFHUNG
    return bool(ok)


def run_signin(origin, url, extra=None, stage=None):
    st = stage or stage_dir("signin", fake=False)
    env = app_env("signin", PUBLIK_ORIGIN=origin.origin, **(extra or {}))
    return popen(st / "claw.exe", ["signin", url], env), st


def signin_windows(p):
    return [x for x in windows_of(p.pid) if x["title"] == "Sign in with publik"]


def signin():
    """claw.exe signin against a fake origin: refusal, query, done, closed, popups, session, paste, no runtime."""
    if not need_claw():
        return
    org = Origin()
    try:
        # 1. wrong addresses
        for bad in ("https://evil.example/embed/x", org.origin + "/other", org.origin + "/embedded/x", org.origin + "x/embed/y",
                    "file:///C:/Windows/win.ini", org.origin):
            p, _ = run_signin(org, bad)
            seen = []
            while p.poll() is None:
                seen += windows_of(p.pid)
                time.sleep(0.05)
                if len(seen) > 0:
                    break
            code, out, err = finish(p, 15)
            check(code == 64 and "claw signin: only a publik sign-in page is allowed" in err and not seen and out.strip() == "",
                  "signin refuses %s: exit 64, the message, no window (exit %s)" % (bad, code))
        check(not org.hits, "a refused address never reaches the server")
        # 2. query, window, done
        before = temp_dirs()
        p, _ = run_signin(org, org.origin + "/embed/gotodone?ref=1&delay=5000")
        w = wait_for(lambda: next(iter(signin_windows(p)), None), 40)
        check(w is not None, "signin: a window titled 'Sign in with publik' opens")
        if w:
            sc = scale_of(w)
            size_check(w, 480, 720, "signin")
            check(bool(w["style"] & 0x00040000), "signin: the window is resizable")
            work = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(work), 0)
            l, t, r, b = w["rect"]
            check(abs((l + r) / 2 - (work.left + work.right) / 2) <= 40 and abs((t + b) / 2 - (work.top + work.bottom) / 2) <= 40, "signin: the window is centered")
            check(len(webview_data_dirs(before)) >= 1, "signin: a new WebView2 user data folder exists under %TEMP% while it runs")
        t_done = None
        wait_for(lambda: org.seen("/embed/done"), 30)
        if org.seen("/embed/done"):
            t_done = org.seen("/embed/done")[0]["t"]
        code, out, err = finish(p, 30)
        t_end = time.time()
        q = org.seen("/embed/gotodone")
        check(bool(q) and "signin=popup" in q[0]["query"].split("&") and "ref=1" in q[0]["query"].split("&"),
              "signin: signin=popup is added to the query and the rest stays (%s)" % (q[0]["query"] if q else "no request"))
        check(code == 0 and out.strip() == "done", "signin: a page that goes to /embed/done gives 'done' and exit 0 (exit %s, %r)" % (code, out.strip()))
        if t_done:
            check(t_end - t_done >= 0.5, "signin: it waits about 0.6 seconds after the navigation (%.2f s)" % (t_end - t_done))
        check(not webview_data_dirs(before), "signin: the user data folder is deleted at exit")
        # 3. closing the window
        p, _ = run_signin(org, org.origin + "/embed/plain")
        w = wait_for(lambda: next(iter(signin_windows(p)), None), 40)
        check(w is not None, "signin plain page: the window opens")
        if w:
            check(len(signin_windows(p)) == 1, "signin: one window at the start")
            close_window(w)
        code, out, err = finish(p, 20)
        check(code == 1 and out.strip() == "closed", "signin: closing the window gives 'closed' and exit 1 (exit %s, %r)" % (code, out.strip()))
        # 4. a popup that closes itself
        for kind, path, selfclose in (("closes itself", "/embed/auto", True), ("is closed by the person", "/embed/stay", False)):
            p, _ = run_signin(org, org.origin + path, {"KEYCONDOM_TEST_PRESS": "Open popup"})
            main = wait_for(lambda: next(iter(signin_windows(p)), None), 40)
            check(main is not None, "signin popup (%s): the main window opens" % kind)
            if not main:
                p.kill()
                continue
            pop = wait_for(lambda: next((x for x in signin_windows(p) if x["hwnd"] != main["hwnd"]), None), 30)
            check(pop is not None, "signin popup (%s): KEYCONDOM_TEST_PRESS opens a second window titled 'Sign in with publik'" % kind)
            if pop:
                sc = scale_of(pop)
                size_check(pop, 500, 680, "signin popup (%s)" % kind)
                hit = wait_for(lambda: org.seen("/embed/pop-auto" if selfclose else "/embed/pop-stay"), 10)
                check(bool(hit) and "kcsess=fake1" in hit[-1]["cookie"], "signin popup (%s): it shares the session of the main window (cookie sent)" % kind)
                if selfclose:
                    gone = wait_for(lambda: not any(x["hwnd"] == pop["hwnd"] for x in windows_now()), 15)
                    check(gone, "signin popup: the page closes its own window")
                else:
                    close_window(pop)
                    time.sleep(0.5)
                time.sleep(2.0)
                check(p.poll() is None, "signin popup (%s): the sign-in does not end when the second window closes" % kind)
                still = [x for x in signin_windows(p) if x["hwnd"] == main["hwnd"]]
                check(bool(still), "signin popup (%s): the main window is still there" % kind)
            if p.poll() is None:
                close_window(main)
            code, out, err = finish(p, 20)
            check(code == 1 and out.strip() == "closed", "signin popup (%s): closing the main window gives 'closed', exit 1 (exit %s)" % (kind, code))
        # 5. copy and paste work in the page (the emailed code)
        p, st = run_signin(org, org.origin + "/embed/paste")
        w = wait_for(lambda: next(iter(signin_windows(p)), None), 40)
        if w:
            time.sleep(2.0)
            info = claw_json("rect") or {}
            check((info.get("front") or {}).get("pid") == p.pid, "signin: the window is brought to the front")
            claw("clipset", data=b"482913")
            # as a person does: click once inside the input field of the page (it is at the top left of the page,
            # 300 x 40 logical pixels after the 8 px page margin), then paste
            sc = scale_of(w)
            click_at(w["cx"] + 158 * sc, w["cy"] + 28 * sc)
            info = claw_json("rect") or {}
            check((info.get("front") or {}).get("pid") == p.pid, "signin: the window is in front after the click")
            claw("pastekey")
            got = wait_for(lambda: [x for x in org.recs if "len=6" in x], 8)
            claw("clipclear")
            lens = [x.split("len=")[-1] for x in org.recs]
            check(bool(got), "signin: Ctrl+V pastes the 6 character code '482913' into the page: expected an input event with len=6, "
                  "the page reported lengths %s (an empty list means the page saw no input at all)" % lens)
            close_window(w)
        else:
            check(False, "signin paste page: the window opens")
        finish(p, 20)
        # 6. no web view: exit 69, one line, no window
        st2 = stage_dir("signin-nofiles", webview=False, fake=False)
        p, _ = run_signin(org, org.origin + "/embed/plain", {"KEYCONDOM_WEBVIEW_TRACE": None}, stage=st2)
        seen = []
        while p.poll() is None:
            seen += windows_of(p.pid)
            time.sleep(0.05)
        code, out, err = finish(p, 20)
        check(code == 69 and len([x for x in err.splitlines() if x.strip()]) == 1 and not seen,
              "signin with no WebView2 files: exit 69, one line on standard error, no window (exit %s)" % code)
    finally:
        org.close()


def demo():
    """R6: the daemon takes the demo field of grab; keycondom demo --phase on the test window."""
    home = WORK / "home-demo"
    shutil.rmtree(home, ignore_errors=True)
    spool = home / "claw"
    for d in ("in", "out"):
        (spool / d).mkdir(parents=True)
    env = dict(os.environ, KEYCONDOM_HOME=str(home))
    env.pop("PUBLIK_APP_TOKEN", None)
    kc = kc_cmd()
    form, lenf = start_form()
    try:
        fields = (claw_json("fields") or {}).get("fields", [])
        src, dst = by_label(fields, "Source key"), by_label(fields, "Target key")
        check(src is not None and dst is not None, "demo: both fields found")
        if not (src and dst):
            return
        for label, extra in (("with the demo field", {"demo": "sk-demo-4f9a-x7Q"}), ("with a longer demo string", {"demo": "sk-demo-4f9a-x7Q-extra-text"}),
                             ("without the demo field (random characters)", {})):
            for f in (spool / "daemon.log", spool / "pid"):
                f.unlink(missing_ok=True)
            n = len(extra.get("demo", "")) or 16
            send(spool, "grab", name="t", len=n, **extra, **rect(src))
            t0 = time.time()
            daemon = subprocess.Popen([str(CLAW), "daemon"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, **DETACHED)
            try:
                time.sleep(max(0, 4.4 - (time.time() - t0)))
                shot("demo-%s.png" % ("field" if extra else "random"))
                cid = send(spool, "put", name="t", len=n, **rect(dst))
                seen = wait_for(lambda: (spool / "out" / cid).exists(), 20)
                check(bool(seen), "daemon %s: the contact file appears after a put" % label)
                send(spool, "drop", name="t")
                try:
                    code = daemon.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    code = None
                check(code == 0, "daemon %s: exits with 0 (exit %s)" % (label, code))
                log = spool / "daemon.log"
                if log.exists():
                    print("daemon.log:\n" + log.read_text(errors="replace")[-2000:])
                check(not log.exists(), "daemon %s: no daemon.log" % label)
            finally:
                if daemon.poll() is None:
                    daemon.kill()
        # keycondom demo --phase on the test window
        shutil.rmtree(home / "claw", ignore_errors=True)
        for phase, f in (("grab", src), ("put", dst)):
            at = "%d,%d,%d,%d" % (f["x"], f["y"], f["w"], f["h"])
            t0 = time.time()
            r = subprocess.run(kc + ["demo", "--phase", phase, "--at", at], env=env, capture_output=True, text=True, timeout=90)
            print("keycondom demo --phase %s:" % phase, r.returncode, r.stdout.strip()[-200:], r.stderr.strip()[-200:])
            check(r.returncode == 0 and FAKE not in r.stdout + r.stderr, "keycondom demo --phase %s --at: exit 0 (%.1f s)" % (phase, time.time() - t0))
            if phase == "grab":
                shot("demo-phase-grab.png")
        shot("demo-phase-put.png")
        check(target_len(lenf, 0, 2.0) == 0, "keycondom demo --phase never pastes: the target field is still empty")
        check(claw("clipget").stdout == b"", "keycondom demo --phase leaves the clipboard empty")
        check(not (home / "claw" / "daemon.log").exists(), "keycondom demo --phase: no daemon.log")
        pidf = home / "claw" / "pid"       # the daemon finishes the pour and the bin animation by itself (about 4 s after contact)
        gone = wait_for(lambda: not pidf.exists() or not pidf.read_text().strip(), 12, 0.25)
        check(gone, "keycondom demo --phase: the daemon is gone within 12 seconds after the put phase")
    finally:
        try:
            subprocess.run(kc + ["_stop"], env=env, capture_output=True, text=True, timeout=30, **QUIET)
        except (OSError, subprocess.SubprocessError):
            pass
        form.kill()


# ---- the installed program: PATH, .cmd, refresh, uninstall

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


def norm_dir(p):
    return os.path.normcase(os.path.expandvars(str(p).strip().strip('"'))).rstrip("\\/")


def entries(value):
    return [e for e in (value or "").split(";") if e.strip()]


def count_dir(value, d):
    return sum(1 for e in entries(value) if norm_dir(e) == norm_dir(d))


def fresh_env():
    """The environment of a terminal that is opened now: machine PATH and user PATH from the registry."""
    import winreg

    def val(root, sub):
        try:
            with winreg.OpenKey(root, sub) as k:
                return os.path.expandvars(winreg.QueryValueEx(k, "Path")[0])
        except OSError:
            return ""
    m = val(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")
    env = dict(os.environ, PATH=m + ";" + val(winreg.HKEY_CURRENT_USER, "Environment"))
    env.pop("KEYCONDOM_HOME", None)
    return env


def silent(exe, *args):
    return subprocess.run([str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", *args], timeout=300).returncode


class FakePublik:
    """Minimal claimed publik server on 127.0.0.1 so the installed keycondom.exe can grab and list keys."""

    def __init__(self):
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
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
                req_path = self.path.split("?")[0]
                if req_path == "/api/v1/installs":
                    return self.reply(201, {"key": "pk_fake_0000", "base_url": outer.origin + "/api/v1",
                                            "install_id": body.get("install_id", "x"),
                                            "claim_url": outer.origin + "/claim/ABCD-1234",
                                            "embed_url": outer.origin + "/embed/claim/ABCD-1234"})
                self.reply(200, {})

            def do_GET(self):
                req_path = self.path.split("?")[0]
                if req_path == "/api/v1/wallet":
                    return self.reply(200, {"claim_state": "claimed", "claim_url": outer.origin + "/claim/ABCD-1234",
                                            "embed_url": outer.origin + "/embed/claim/ABCD-1234",
                                            "account": {"handle": "tester"}})
                self.reply(200, {})

            do_PUT = do_POST

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.origin = "http://127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def canon_path(p):
    try:
        return os.path.normcase(os.path.realpath(str(p)))
    except OSError:
        return os.path.normcase(os.path.abspath(str(p)))


def win_processes():
    """Running processes (ProcessId, ExecutablePath, CommandLine) via PowerShell Get-CimInstance Win32_Process."""
    ps = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
          "Get-CimInstance Win32_Process | "
          "Select-Object ProcessId,ExecutablePath,CommandLine | "
          "ConvertTo-Json -Compress")
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, **QUIET
    )
    if r.returncode != 0:
        print("Get-CimInstance Win32_Process failed:", r.returncode, r.stderr.strip()[:300], flush=True)
        return None
    raw = r.stdout.strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        print("Get-CimInstance Win32_Process bad JSON:", raw[:300], flush=True)
        return None
    if isinstance(data, dict):
        return [data]
    return data if isinstance(data, list) else []


def inside_dir(proc_exe, folder_canon):
    if not proc_exe:
        return False
    ap = canon_path(proc_exe)
    ad = folder_canon.rstrip("\\/")
    return ap == ad or ap.startswith(ad + "\\") or ap.startswith(ad + "/")


def kc_cmd():
    return [os.environ["KC_EXE"]] if os.environ.get("KC_EXE") else [sys.executable, str(ROOT / "keycondom.py")]


def kc_workers(kc, kinds=("_reap", "_clipclear")):
    """Return running worker processes (_reap / _clipclear) of kc, or None if the process query failed."""
    procs = win_processes()
    if procs is None:
        return None
    alt = "|".join(re.escape(k) for k in kinds)
    pat = re.compile(r'(?:^|\s)["\']?(?:' + alt + r')["\']?(?:\s|$)')
    is_exe = len(kc) == 1
    exe_canon = canon_path(kc[0]) if is_exe else None
    script_variants = set()
    if not is_exe:
        sp = str(kc[1])
        for v in (sp, os.path.abspath(sp)):
            script_variants.add(os.path.normcase(v.replace("\\", "/")))
        try:
            script_variants.add(os.path.normcase(os.path.realpath(sp).replace("\\", "/")))
            script_variants.add(os.path.normcase(str(Path(sp).resolve()).replace("\\", "/")))
        except OSError:
            pass
    out = []
    my_pid = os.getpid()
    for p in procs:
        if not isinstance(p, dict) or p.get("ProcessId") == my_pid:
            continue
        cmd = p.get("CommandLine") or ""
        if not pat.search(cmd):
            continue
        if is_exe:
            pe = p.get("ExecutablePath")
            if pe and canon_path(pe) == exe_canon:
                out.append(p)
        else:
            cmd_norm = os.path.normcase(cmd.replace("\\", "/"))
            if any(v in cmd_norm for v in script_variants):
                out.append(p)
    return out


def reap_workers(exe_canon):
    """Return running _reap worker processes of exe_canon, or None if the process query failed."""
    procs = win_processes()
    if procs is None:
        return None
    out = []
    for p in procs:
        if not isinstance(p, dict):
            continue
        pe = p.get("ExecutablePath")
        cmd = p.get("CommandLine") or ""
        if pe and canon_path(pe) == exe_canon and re.search(r'(?:^|\s)["\']?_reap["\']?(?:\s|$)', cmd):
            out.append(p)
    return out


def path():
    """After a silent install: the .cmd file, the PATH entry once, a new cmd.exe finds keycondom, a second install keeps
    one entry, refresh of the installed program, R11 _stop and uninstall while an expiry worker runs."""
    if not (os.environ.get("GITHUB_ACTIONS") or os.environ.get("KC_ALLOW_UNINSTALL")):
        sys.exit("path: this mode reinstalls and uninstalls Key Condom and edits the user PATH. Run it on the CI runner, "
                 "or set KC_ALLOW_UNINSTALL=1 on a computer where that is fine.")
    installer = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "dist" / "key-condom-setup.exe"
    prog = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Key Condom"
    exe, unins = prog / "keycondom.exe", prog / "unins000.exe"
    home = Path(os.environ["USERPROFILE"])
    kch = home / ".keycondom"
    bindir = kch / "bin"
    cmd = bindir / "keycondom.cmd"
    index_file = kch / "index.json"
    publik_file = kch / "publik.json"
    publik_existed = publik_file.exists()
    pub = None
    stop_env = dict(os.environ, PUBLIK_ORIGIN="http://127.0.0.1:9", PUBLIK_TELEMETRY="off")
    stop_env.pop("KEYCONDOM_HOME", None)
    stop_env.pop("PUBLIK_APP_TOKEN", None)
    WORK.mkdir(parents=True, exist_ok=True)
    saved = reg_read()
    (WORK / "path-backup.json").write_text(json.dumps({"value": saved[0], "type": saved[1]} if saved else None))
    print("the user PATH is saved in", WORK / "path-backup.json", "and put back at the end")
    sentinel_dirs = [kch, home / ".claude" / "skills" / "key-condom"]
    made = [d for d in sentinel_dirs if not d.exists()]
    try:
        check(installer.exists(), "the installer exists (%s)" % installer)
        check(exe.exists(), "the installed keycondom.exe exists (%s)" % exe)
        check(cmd.exists(), "R7.1: %s exists after the silent install" % cmd)
        if cmd.exists():
            text = cmd.read_text(errors="replace").lower()
            check("keycondom.exe" in text and "%*" in text, "the .cmd file starts keycondom.exe with all arguments")
        cur = reg_read()
        check(cur is not None and count_dir(cur[0], bindir) == 1, "R7.1: the folder is on the user PATH exactly once")
        check(cur is not None and cur[1] in (1, 2), "the value type is REG_SZ or REG_EXPAND_SZ (%s)" % (cur[1] if cur else None))
        # a new terminal finds keycondom
        r = subprocess.run(["cmd", "/d", "/c", "keycondom status"], env=fresh_env(), capture_output=True, text=True, timeout=60)
        print("new cmd.exe: keycondom status ->", r.returncode, r.stdout.strip()[:120], r.stderr.strip()[:120])
        ok = False
        try:
            ok = r.returncode == 0 and "token" in json.loads(r.stdout)
        except ValueError:
            pass
        check(ok, "a new cmd.exe finds 'keycondom' and it runs")
        w = subprocess.run(["cmd", "/d", "/c", "where keycondom"], env=fresh_env(), capture_output=True, text=True, timeout=30)
        check(w.returncode == 0 and "keycondom.cmd" in w.stdout.lower(), "'where keycondom' in a new terminal names keycondom.cmd")
        # sentinels that uninstall must leave alone
        kch.mkdir(parents=True, exist_ok=True)
        (kch / "kc-test-sentinel.txt").write_text("keep")
        (home / ".claude" / "skills" / "key-condom").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "skills" / "key-condom" / "kc-test-sentinel.txt").write_text("keep")

        # install again over crafted PATH values: other entries and the type stay, one entry only
        import winreg
        others = [r"C:\kc-test-a", r"%USERPROFILE%\kc-test-b", r"C:\kc test c\bin"]
        for typ, name in ((winreg.REG_EXPAND_SZ, "REG_EXPAND_SZ"), (winreg.REG_SZ, "REG_SZ")):
            reg_write((";".join(others), typ))
            check(silent(installer) == 0, "install again over a PATH of type %s: exit 0" % name)
            v = reg_read()
            check(v is not None and count_dir(v[0], bindir) == 1, "R7.2 (%s): the entry is there once" % name)
            check(v is not None and v[1] == typ, "R7.1 (%s): the value type is kept" % name)
            check(v is not None and [e for e in entries(v[0]) if norm_dir(e) != norm_dir(bindir)] == others,
                  "R7.1 (%s): the other entries are kept as written, in order" % name)
            again = reg_read()
            check(silent(installer) == 0 and reg_read() == again, "R7.2 (%s): a third install changes nothing" % name)
        check(cmd.exists(), "the .cmd file exists after the repeated installs")

        # refresh of the installed program, in a temp home
        rh = WORK / "home-refresh"
        shutil.rmtree(rh, ignore_errors=True)
        (rh / ".keycondom" / "bin").mkdir(parents=True)
        (rh / ".claude" / "skills" / "key-condom").mkdir(parents=True)
        (rh / ".claude" / "skills" / "key-condom" / "SKILL.md").write_text("STALE", encoding="utf-8")
        (rh / ".keycondom" / "bin" / "keycondom.cmd").write_text("@echo stale\r\n")
        renv = dict(os.environ, USERPROFILE=str(rh), KEYCONDOM_HOME=str(rh / ".keycondom"), PUBLIK_ORIGIN="http://127.0.0.1:9")
        renv.pop("PUBLIK_APP_TOKEN", None)
        r = subprocess.run([str(exe), "refresh"], env=renv, capture_output=True, text=True, timeout=60)
        print("refresh:", r.returncode, r.stdout.strip()[:300], r.stderr.strip()[:200])
        check(r.returncode == 0, "R8.3: refresh of the installed program exits 0")
        skill = (rh / ".claude" / "skills" / "key-condom" / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        check(skill != "STALE" and "Key Condom" in skill and "pbpaste" not in skill, "R8.3: the skill file is rewritten with the Windows text")
        check("claude" in r.stdout.lower() and "codex" not in r.stdout.lower(), "R8.3: refresh reports the agent it rewrote (claude only)")
        check(not (rh / ".codex" / "skills" / "key-condom" / "SKILL.md").exists(), "R8.3: a skill file that did not exist is not created")
        c = (rh / ".keycondom" / "bin" / "keycondom.cmd").read_text(errors="replace").lower()
        check("stale" not in c and "keycondom.exe" in c and str(exe).lower() in c.replace("%localappdata%", os.environ["LOCALAPPDATA"].lower()),
              "R8.3: the .cmd file is rewritten to point at the installed keycondom.exe")

        # R11.1 direct _stop check on a grabbed fake key, then R11.2 grab before uninstall
        prog_canon = canon_path(prog)
        exe_canon = canon_path(exe)
        pub = FakePublik()
        grab_env = dict(os.environ, PUBLIK_ORIGIN=pub.origin, PUBLIK_TELEMETRY="off")
        grab_env.pop("KEYCONDOM_HOME", None)
        grab_env.pop("PUBLIK_APP_TOKEN", None)

        fake_stop = "sk-test-FAKE-0001"
        r = subprocess.run([str(exe), "grab", "--stdin", "--prefix", "sk-", "kc_r11_stop"],
                           input=fake_stop + "\n", env=grab_env, capture_output=True, text=True, timeout=60, **QUIET)
        print("grab kc_r11_stop:", r.returncode, r.stdout.strip()[:200], r.stderr.strip()[:200], flush=True)
        check(r.returncode == 0 and fake_stop not in r.stdout + r.stderr,
              "R11.1: grab --stdin stores a fake key without printing it (exit %s)" % r.returncode)
        workers = wait_for(lambda: reap_workers(exe_canon) or [], 5, 0.3)
        check(bool(workers), "R11.1: a _reap worker of the installed keycondom.exe is running after grab (%d)" % len(workers))
        idx_before = index_file.read_text(encoding="utf-8", errors="replace") if index_file.exists() else ""
        check(index_file.exists() and "kc_r11_stop" in idx_before, "R11.1: index.json lists the grabbed fake key before _stop")

        r = subprocess.run([str(exe), "_stop"], env=stop_env, capture_output=True, text=True, timeout=30, **QUIET)
        print("_stop:", r.returncode, repr(r.stdout[:120]), repr(r.stderr[:120]), flush=True)
        check(r.returncode == 0, "R11.1: keycondom.exe _stop exits 0 (exit %s)" % r.returncode)
        check(r.stdout == "" and r.stderr == "", "R11.1: keycondom.exe _stop prints nothing on success")
        rl = subprocess.run([str(exe), "list"], env=grab_env, capture_output=True, text=True, timeout=60, **QUIET)
        check(rl.returncode == 0 and "kc_r11_stop" not in rl.stdout,
              "R11.1: the fake key is gone from 'keycondom list' after _stop (exit %s)" % rl.returncode)
        idx_after = index_file.read_text(encoding="utf-8", errors="replace") if index_file.exists() else ""
        check("kc_r11_stop" not in idx_after, "R11.1: the fake key is gone from index.json after _stop")

        def no_reap():
            w_ = reap_workers(exe_canon)
            return w_ is not None and len(w_) == 0

        check(wait_for(no_reap, 10, 0.3), "R11.1: no _reap worker of the installed keycondom.exe is left within 10 seconds")
        r2 = subprocess.run([str(exe), "_stop"], env=stop_env, capture_output=True, text=True, timeout=30, **QUIET)
        check(r2.returncode == 0 and r2.stdout == "" and r2.stderr == "",
              "R11.1: a second _stop with nothing to do exits 0 with empty output (exit %s)" % r2.returncode)

        # grab a fake key right before uninstall so an active _reap worker holds keycondom.exe open
        fake_unins = "sk-test-FAKE-0002"
        r = subprocess.run([str(exe), "grab", "--stdin", "--prefix", "sk-", "kc_r11_unins"],
                           input=fake_unins + "\n", env=grab_env, capture_output=True, text=True, timeout=60, **QUIET)
        print("grab kc_r11_unins:", r.returncode, r.stdout.strip()[:200], r.stderr.strip()[:200], flush=True)
        check(r.returncode == 0 and fake_unins not in r.stdout + r.stderr,
              "R11.2: grab --stdin stores a fake key before uninstall without printing it (exit %s)" % r.returncode)
        workers = wait_for(lambda: reap_workers(exe_canon) or [], 5, 0.3)
        check(bool(workers), "R11.2: a _reap worker of the installed keycondom.exe is running before uninstall (%d)" % len(workers))
        if not publik_file.exists():
            publik_file.write_text('{"fake": "publik-sentinel"}\n', encoding="utf-8")
        publik_before = publik_file.read_bytes()

        # uninstall
        before = reg_read()
        check(unins.exists(), "the uninstaller exists (%s)" % unins)
        code = subprocess.run([str(unins), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300).returncode
        check(code == 0, "uninstall: exit 0 (exit %s)" % code)
        after = reg_read()
        check(before is not None and after is not None and count_dir(after[0], bindir) == 0, "R7.3: the PATH entry is gone")
        check(before is not None and after is not None and entries(after[0]) == [e for e in entries(before[0]) if norm_dir(e) != norm_dir(bindir)],
              "R7.3: every other PATH entry is as it was")
        check(before is not None and after is not None and before[1] == after[1], "R7.3: the value type is kept")
        check(not cmd.exists(), "R7.3: keycondom.cmd is removed")
        check((kch / "kc-test-sentinel.txt").exists(), "R7.3: the keys folder is left alone")
        check((home / ".claude" / "skills" / "key-condom" / "kc-test-sentinel.txt").exists(), "R7.3: the skill files are left alone")
        check(not exe.exists(), "the program is gone after the uninstall")
        wait_for(lambda: not prog.exists(), 10, 0.2)
        check(not prog.exists(), "R11.2: the install folder does not exist at all after uninstall (%s)" % prog)
        procs = win_processes()
        stray = [p for p in procs if isinstance(p, dict) and inside_dir(p.get("ExecutablePath"), prog_canon)] if procs is not None else None
        check(stray == [], "R11.2: no process whose executable path is inside the install folder is running (%s)" % stray)
        idx_unins = index_file.read_text(encoding="utf-8", errors="replace") if index_file.exists() else ""
        idx_ok = True
        if index_file.exists():
            try:
                json.loads(idx_unins)
            except ValueError:
                idx_ok = False
        check(idx_ok and "kc_r11_unins" not in idx_unins and "kc_r11_stop" not in idx_unins,
              "R11.2: index.json does not list the fake keys after uninstall")
        check(publik_file.exists() and publik_file.read_bytes() == publik_before,
              "R11.2: publik settings are untouched after uninstall")
    finally:
        if pub is not None:
            pub.close()
        if exe.exists():
            try:
                subprocess.run([str(exe), "_stop"], env=stop_env, capture_output=True, timeout=20, **QUIET)
            except (OSError, subprocess.SubprocessError):
                pass
        if not publik_existed:
            publik_file.unlink(missing_ok=True)
        for f in (kch / "kc-test-sentinel.txt", home / ".claude" / "skills" / "key-condom" / "kc-test-sentinel.txt"):
            f.unlink(missing_ok=True)
        for d in reversed(made):
            try:
                d.rmdir()
            except OSError:
                pass
        if installer.exists() and not exe.exists():
            silent(installer)           # leave the computer as it was: installed
        reg_write(saved)                # the user PATH, exactly as it was (value and type)
        now = reg_read()
        check(now == saved, "the user PATH is back to the exact value and type it had at the start")


if __name__ == "__main__":
    tests = {"frames": frames, "helper": helper, "overlay": overlay, "e2e": e2e, "webview": webview, "app": app,
             "bridge": bridge, "signin": signin, "demo": demo, "path": path}
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in tests:
        sys.exit("usage: test_claw.py " + "|".join(tests))
    before_webview = webview_temp_dirs()
    try:
        tests[name]()
    finally:
        cleanup_webview_dirs(before_webview)
        if name != "path":
            kc = kc_cmd()
            left = kc_workers(kc)
            if left:
                tmp_home = Path(tempfile.mkdtemp(prefix="kc-claw-stop-"))
                try:
                    senv = dict(os.environ, KEYCONDOM_HOME=str(tmp_home / ".keycondom"),
                                PUBLIK_ORIGIN="http://127.0.0.1:9", PUBLIK_TELEMETRY="off")
                    senv.pop("PUBLIK_APP_TOKEN", None)
                    subprocess.run(kc + ["_stop"], env=senv, capture_output=True, text=True, timeout=30, **QUIET)
                except (OSError, subprocess.SubprocessError):
                    pass
                finally:
                    shutil.rmtree(tmp_home, ignore_errors=True)
                wait_for(lambda: kc_workers(kc) == [], 10, 0.3)
                left = kc_workers(kc)
            if left:
                check(False, "final cleanup: leftover keycondom worker(s) after mode %s: %s" % (name, left))
    if failed:
        print(f"{len(failed)} check(s) failed:\n  " + "\n  ".join(failed))
        sys.exit(1)
    print("all checks passed")
