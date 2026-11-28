"""Keeping her running: updating a git install safely, backups, a daily check.

    delilah update [--yes]     pull the new version, test it, restart, roll back if she breaks
    delilah update --check     only say whether there is a new version
    delilah backup [--to DIR] [--with-keys]   a dated .tar.gz of her settings and data
    delilah restore ARCHIVE [--yes]           put one back (keeps a copy of what it replaces)
    delilah selftest           is she running, hearing, thinking? (notifies only on a failure)

Runs from the command line (delilah.py hands these words over before it
imports anything heavy, so `delilah update` still works when a module of
hers is broken). Light imports only: settings, and the standard library.
"""

import datetime
import io
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request

import settings

HERE = os.path.dirname(os.path.abspath(__file__))
UNITS = ("delilah.service", "delilah-hud.service")
EC_UNIT = "delilah-echo-cancel.service"
HEALTH_WAIT = 90                 # seconds she gets to come back after a restart
SETTLE = 5                       # ...and how long she must then stay up


def data_dir():
    """~/.local/share/delilah (read when called: the tests move HOME)."""
    return os.path.expanduser("~/.local/share/delilah")


def unit_dir():
    return os.path.expanduser("~/.config/systemd/user")


def _text(path):
    with open(path) as f:
        return f.read()


def say(*parts):
    print(*parts, flush=True)


def notify(title, body=""):
    """A desktop notification (notify-send), or just the terminal."""
    if shutil.which("notify-send"):
        try:
            subprocess.run(["notify-send", "-a", settings.name(), "-u", "critical",
                            title, body], timeout=10, capture_output=True)
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
    say("%s: %s" % (title, body))


# ---- systemd and her web server -------------------------------------------

def systemctl(*args, timeout=120):
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                              text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 1, "", str(e))


def unit_state(unit="delilah.service"):
    """active / inactive / failed / activating / ... ("" when unknown)."""
    return systemctl("is-active", unit, timeout=15).stdout.strip()


def unit_exists(unit):
    return systemctl("show", "-p", "LoadState", "--value", unit,
                     timeout=15).stdout.strip() == "loaded"


def web_port():
    got = settings.load().get("web")
    port = got.get("port", 8379) if isinstance(got, dict) else 8379
    return port if isinstance(port, int) and 1024 <= port <= 65535 else 8379


def web_answers(timeout=4):
    """(ok, detail): does her web server answer on this PC? It is HTTPS with
    her own certificate; this only asks /api/hello on 127.0.0.1, so the
    certificate isn't checked."""
    port = web_port()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = "https://127.0.0.1:%d/api/hello" % port
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=ctx) as r:
            return r.status == 200, "her web server answers on port %d" % port
    except urllib.error.HTTPError as e:
        return False, "her web server said %d on port %d" % (e.code, port)
    except Exception:
        return False, "her web server doesn't answer on port %d" % port


def journal_cursor(unit="delilah.service"):
    """Where the unit's log ends now, so only newer lines are read later."""
    try:
        out = subprocess.run(["journalctl", "--user", "-u", unit, "-n", "0", "--show-cursor",
                              "-q", "--no-pager"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = re.search(r"-- cursor: (\S+)", out)
    return m.group(1) if m else ""


def journal_after(cursor, unit="delilah.service"):
    """The unit's log lines written after cursor ("" = the last 200)."""
    cmd = ["journalctl", "--user", "-u", unit, "-o", "cat", "-q", "--no-pager"]
    cmd += ["--after-cursor", cursor] if cursor else ["-n", "200"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def healthy(cursor, wait=HEALTH_WAIT):
    """(ok, detail) after a restart: delilah.service active, her web server
    answering, and no Traceback in the log lines since cursor."""
    end = time.monotonic() + wait
    started = time.monotonic()
    while time.monotonic() < end:
        if "Traceback" in journal_after(cursor):
            return False, "a Traceback in her log"
        state = unit_state()
        if state == "failed":
            return False, "delilah.service failed"
        ok, _ = web_answers() if state == "active" else (False, "")
        if ok:
            time.sleep(SETTLE)
            if "Traceback" in journal_after(cursor):
                return False, "a Traceback in her log"
            if unit_state() != "active":
                return False, "delilah.service stopped again"
            return True, "back after %d s, her web server answering on port %d" % (
                time.monotonic() - started, web_port())
        time.sleep(2)
    return False, "she didn't answer within %d s" % wait


# ---- update -----------------------------------------------------------------

def git(repo, *args, timeout=120):
    try:
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, 1, "", str(e))


def venv_python(repo):
    py = os.path.join(repo, ".venv", "bin", "python")
    return py if os.path.exists(py) else sys.executable


def _requirement_names(path):
    names = []
    try:
        for line in _text(path).splitlines():
            line = line.split("#")[0].strip()
            if line and not line.startswith("-"):
                names.append(re.split(r"[<>=!~\[; ]", line)[0])
    except OSError:
        pass
    return names


def _installed(repo, names):
    """Is any of these packages in the repo's .venv?"""
    if not names:
        return False
    code = ("import importlib.metadata as m, sys\n"
            "for n in sys.argv[1:]:\n"
            "    try: m.version(n); print('yes'); break\n"
            "    except m.PackageNotFoundError: pass\n")
    out = subprocess.run([venv_python(repo), "-c", code, *names], capture_output=True,
                         text=True).stdout
    return "yes" in out


def install_requirements(repo, files):
    """uv pip install -r (or pip) each file into the repo's .venv. The GPU
    file only when its packages are there already (install.sh --gpu).
    Returns (ok, output)."""
    out = []
    for name in files:
        path = os.path.join(repo, name)
        if not os.path.exists(path):
            continue
        if name != "requirements.txt" and not _installed(repo, _requirement_names(path)):
            out.append("%s: not installed here, skipped" % name)
            continue
        py = venv_python(repo)
        cmd = (["uv", "pip", "install", "--python", py, "-r", path] if shutil.which("uv")
               else [py, "-m", "pip", "install", "-r", path])
        say("   %s" % " ".join(cmd[:3] + ["-r", name]))
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=repo)
        out.append(r.stdout + r.stderr)
        if r.returncode:
            return False, "\n".join(out)
    return True, "\n".join(out)


def run_tests(repo):
    """The fast unit tests (no mic, no network, no brain). (ok, summary, output)"""
    t = time.monotonic()
    try:
        r = subprocess.run([venv_python(repo), "-m", "unittest", "discover", "-s", "tests",
                            "-p", "test_*.py"], cwd=repo, capture_output=True, text=True,
                           timeout=900)
    except subprocess.TimeoutExpired:
        return False, "the tests took over 15 minutes", ""
    out = r.stdout + r.stderr
    ran = re.search(r"Ran (\d+) tests?", out)
    summary = "%s tests, %.1f s" % (ran.group(1) if ran else "?", time.monotonic() - t)
    return r.returncode == 0, summary, out


def render_unit(repo, name):
    """A unit template from systemd/ with the placeholders filled in (the same
    as scripts/install.sh does)."""
    text = _text(os.path.join(repo, "systemd", name))
    text = text.replace("@DELILAH_HOME@", repo)
    for key in ("backup", "selftest"):
        text = text.replace("@%s_AT@" % key.upper(), calendar_time(key))
    return text


def calendar_time(key):
    """settings "backup"/"selftest" "at" (HH:MM) as an OnCalendar time."""
    at = str((settings.section(key) or {}).get("at") or "")
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", at)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        at = (settings.DEFAULTS.get(key) or {}).get("at") or "03:00"
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", at)
    return "%02d:%02d:00" % (int(m.group(1)), int(m.group(2)))


def _rerender(repo, changed):
    """Installed units whose template changed are rendered again. Returns
    {path: old text} so a rollback can put them back."""
    old = {}
    for f in changed:
        if not f.startswith("systemd/"):
            continue
        name = f[len("systemd/"):]
        dest = os.path.join(unit_dir(), name)
        if "/" in name or not os.path.exists(dest) or not os.path.exists(os.path.join(repo, f)):
            continue
        old[dest] = _text(dest)
        with open(dest, "w") as fh:
            fh.write(render_unit(repo, name))
        say("   %s rendered again" % dest)
    if old:
        systemctl("daemon-reload")
    return old


def _put_back(units):
    for path, text in units.items():
        with open(path, "w") as fh:
            fh.write(text)
    if units:
        systemctl("daemon-reload")


def restart(changed):
    """Restart her services that exist and run: delilah (also when it had
    failed: the update may be the fix), the HUD if it runs, echo cancel only
    when its unit changed. Returns (the units restarted, whether delilah is
    meant to be up)."""
    done = []
    if "systemd/" + EC_UNIT in changed and unit_exists(EC_UNIT) and unit_state(EC_UNIT) == "active":
        systemctl("restart", EC_UNIT)
        done.append(EC_UNIT)
    up = unit_exists("delilah.service") and unit_state() in ("active", "activating", "failed")
    if up:
        systemctl("reset-failed", "delilah.service")
        systemctl("restart", "delilah.service")
        done.append("delilah.service")
    if unit_exists("delilah-hud.service") and unit_state("delilah-hud.service") == "active":
        systemctl("restart", "delilah-hud.service")
        done.append("delilah-hud.service")
    return done, up


def upstream(repo):
    r = git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    return r.stdout.strip() if r.returncode == 0 else ""


def news(repo, fetch=True):
    """(error, upstream name, [new commit lines], ahead count)."""
    if not os.path.exists(os.path.join(repo, ".git")):
        return "not a git install: get the new version the way you got this one", "", [], 0
    up = upstream(repo)
    if not up:
        return "this branch follows no upstream branch (git branch -u origin/main)", "", [], 0
    if fetch:
        r = git(repo, "fetch", "--quiet", timeout=60)
        if r.returncode:
            return "git fetch failed: %s" % (r.stderr.strip() or "no answer"), up, [], 0
    lines = git(repo, "log", "--oneline", "HEAD..@{u}").stdout.splitlines()
    ahead = len(git(repo, "rev-list", "@{u}..HEAD").stdout.split())
    return "", up, lines, ahead


def update_line(repo=HERE, fetch=True):
    """(ok, text) for `delilah check`."""
    err, up, lines, ahead = news(repo, fetch)
    if err:
        return False, "updates: " + err
    if lines:
        return False, "updates: %d new on %s (delilah update)" % (len(lines), up)
    return True, "updates: up to date with %s" % up


def check_lines():
    """[(ok, text)] for `delilah check`."""
    return [update_line(), backup_line(), selftest_line()]


def local_changes(repo):
    return git(repo, "status", "--porcelain", "--untracked-files=no").stdout.rstrip()


def ask(question):
    if not sys.stdin.isatty():
        return False
    try:
        return input(question + " [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def update(args, repo=HERE):
    """`delilah update [--yes] [--check]`. 0 = up to date or updated;
    1 = nothing changed (refused, failed and rolled back...)."""
    yes, check_only = "--yes" in args or "-y" in args, "--check" in args
    if os.geteuid() == 0:
        say("Don't run this as root: run `delilah update` as the user she runs as.")
        return 1
    err, up, lines, ahead = news(repo)
    if err:
        say(err)
        return 1
    if not lines:
        say("Up to date with %s." % up)
        return 0
    say("%d new on %s:" % (len(lines), up))
    for line in lines[:30]:
        say("  " + line)
    if len(lines) > 30:
        say("  ... and %d more" % (len(lines) - 30))
    if check_only:
        say("(delilah update installs them)")
        return 0
    dirty = local_changes(repo)
    if dirty:
        say("\nNot updating: these files have local changes (commit or stash them first):")
        say(dirty)
        return 1
    if ahead:
        say("\nNot updating: this checkout has %d commit(s) that %s doesn't. "
            "Merge or rebase it yourself." % (ahead, up))
        return 1
    if not yes:
        if not sys.stdin.isatty():
            say("No terminal to ask in: run `delilah update --yes`.")
            return 1
        if not ask("\nUpdate now?"):
            say("Not updated.")
            return 1

    old = git(repo, "rev-parse", "HEAD").stdout.strip()
    say("\n== pulling")
    r = git(repo, "pull", "--ff-only", "--quiet", timeout=300)
    if r.returncode:
        say("git pull --ff-only failed, nothing changed:\n" + (r.stderr or r.stdout).strip())
        git(repo, "reset", "--hard", "--quiet", old)
        return 1
    new = git(repo, "rev-parse", "HEAD").stdout.strip()
    changed = git(repo, "diff", "--name-only", old, new).stdout.split()
    reqs = sorted(f for f in changed if re.fullmatch(r"requirements[^/]*\.txt", f))

    def back(why):
        """Back to the old commit (and its packages)."""
        say("\n== rolling back to %s: %s" % (old[:7], why))
        git(repo, "reset", "--hard", "--quiet", old)
        if reqs:
            install_requirements(repo, reqs)

    if reqs:
        say("== %s changed: installing into .venv" % ", ".join(reqs))
        ok, out = install_requirements(repo, reqs)
        if not ok:
            say(out[-3000:])
            back("installing the packages failed")
            say("Not updated: still on %s." % old[:7])
            return 1
    say("== running the tests")
    ok, summary, out = run_tests(repo)
    if not ok:
        say(out[-4000:])
        back("the tests failed (%s)" % summary)
        say("Not updated: still on %s, nothing was restarted." % old[:7])
        return 1
    say("   ok (%s)" % summary)

    units = _rerender(repo, changed)
    cursor = journal_cursor()
    done, meant_up = restart(changed)
    if not done:
        say("== nothing to restart (she isn't running as a service)")
    else:
        say("== restarted %s" % ", ".join(u.replace(".service", "") for u in done))
    if meant_up:
        say("== waiting for her to come back (up to %d s)" % HEALTH_WAIT)
        ok, detail = healthy(cursor)
        if not ok:
            log = journal_after(cursor).splitlines()[-20:]
            back(detail)
            _put_back(units)
            cursor2 = journal_cursor()
            restart(changed)
            ok2, detail2 = healthy(cursor2)
            say("\nThe new version didn't come up healthy (%s), so she is back on %s%s."
                % (detail, old[:7], ": %s" % detail2 if ok2 else
                   ", but she isn't healthy on it either (%s): journalctl --user -u delilah" % detail2))
            if log:
                say("The new version's last log lines:\n  " + "\n  ".join(log))
            return 1
        say("   " + detail)
    say("\nUpdated %s -> %s." % (old[:7], new[:7]))
    return 0

# ---- backup and restore -------------------------------------------------------

# What a backup holds. From ~/.config/delilah (settings.DIR):
CONFIG_FILES = ("settings.json", "USER.md", "notes.json", "text-names.json",
                "notify-apps.json", "planner.json", "voices-others.npz", "web/devices.json")
CONFIG_GLOBS = ("voiceprint*.npz",)
CONFIG_DIRS = ("skills",)
# ...only with "keys": true / --with-keys: the brains' API keys, and her web
# server's private key with its certificate (the phones pin that certificate).
KEY_GLOBS = ("*.key", "web/key.pem", "web/cert.pem", "web/cert-names.json")
# From ~/.local/share/delilah:
DATA_FILES = ("timing.jsonl",)
DATA_DIRS = ("history", "replay")
NAME = re.compile(r"delilah-\d{4}-\d\d-\d\d-\d{4}(?:-\d+)?\.tar\.gz")
MANIFEST = "delilah-backup.json"
REACH_WAIT = 20                  # seconds a network share gets to answer


def backup_conf():
    got = settings.section("backup") or {}
    try:
        keep = max(1, int(got.get("keep", 14)))
    except (TypeError, ValueError):
        keep = 14
    return {"to": str(got.get("to") or "").strip(), "keep": keep,
            "keys": bool(got.get("keys")), "at": got.get("at", "02:30")}


def _state_file():
    return os.path.join(data_dir(), "backup.json")


def _state():
    try:
        with open(_state_file()) as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(**values):
    st = {**_state(), **values}
    os.makedirs(data_dir(), mode=0o700, exist_ok=True)
    tmp = _state_file() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, _state_file())


def backup_files(keys=False):
    """[(path on disk, name in the archive)]: config/... and data/..."""
    import glob
    out = []

    def add(base, prefix, rel):
        path = os.path.join(base, rel)
        if os.path.isfile(path) and not os.path.islink(path):
            out.append((path, prefix + rel))
        elif os.path.isdir(path) and not os.path.islink(path):
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
                for f in sorted(files):
                    full = os.path.join(root, f)
                    if f.endswith((".tmp", ".part")) or os.path.islink(full):
                        continue
                    out.append((full, prefix + os.path.relpath(full, base)))

    conf, data = settings.DIR, data_dir()
    for rel in CONFIG_FILES + CONFIG_DIRS:
        add(conf, "config/", rel)
    for pattern in CONFIG_GLOBS + (KEY_GLOBS if keys else ()):
        for path in sorted(glob.glob(os.path.join(conf, pattern))):
            add(conf, "config/", os.path.relpath(path, conf))
    for rel in DATA_FILES + DATA_DIRS:
        add(data, "data/", rel)
    seen, unique = set(), []
    for item in out:
        if item[1] not in seen:
            seen.add(item[1])
            unique.append(item)
    return unique


def reachable(path, wait=REACH_WAIT):
    """(ok, why not): is the folder there and writable? Asked in a child
    process: a network share that went away can hang whoever looks at it
    (an autofs mount timing out, a hard NFS mount), and only the child is
    left waiting."""
    try:
        p = subprocess.Popen([sys.executable, "-c",
                              "import os, sys; p = sys.argv[1]; "
                              "sys.exit(0 if os.path.isdir(p) and os.access(p, os.W_OK) else 3)",
                              path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    except OSError as e:
        return False, str(e)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        code = p.poll()
        if code is not None:
            return (True, "") if code == 0 else (False, "isn't there (or isn't writable)")
        time.sleep(0.1)
    try:
        p.kill()
    except OSError:
        pass
    return False, "didn't answer in %d s" % wait


def _archive_name(dest, now):
    base = "delilah-%s" % now.strftime("%Y-%m-%d-%H%M")
    name, n = base + ".tar.gz", 2
    while os.path.exists(os.path.join(dest, name)):
        name, n = "%s-%d.tar.gz" % (base, n), n + 1
    return name


def write_archive(path, files, keys):
    """A .tar.gz (mode 600) of files [(disk path, archive name)] plus a manifest."""
    tmp = path + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w:gz") as tar:
            info = json.dumps({"made": datetime.datetime.now().isoformat(timespec="seconds"),
                               "files": len(files), "keys": bool(keys),
                               "name": settings.name()}, indent=1).encode()
            ti = tarfile.TarInfo(MANIFEST)
            ti.size, ti.mtime, ti.mode = len(info), int(time.time()), 0o600
            tar.addfile(ti, io.BytesIO(info))
            for disk, name in files:
                try:
                    tar.add(disk, arcname=name, recursive=False)
                except OSError:
                    pass                    # gone since it was listed (a rotated log)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def prune(dest, keep):
    """Delete all but the newest `keep` of her archives in dest (names only
    she makes; anything else there is left alone). Returns what was removed."""
    mine = sorted(n for n in os.listdir(dest) if NAME.fullmatch(n))
    gone = mine[:-keep] if keep and len(mine) > keep else []
    for n in gone:
        try:
            os.remove(os.path.join(dest, n))
        except OSError:
            pass
    return gone


def _size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "bytes" else "%.1f %s" % (n, unit)
        n /= 1024.0


def backup(args):
    """`delilah backup [--to DIR] [--with-keys]`. Exit 0 also when the
    destination isn't there (skipped, one notification a day)."""
    if os.geteuid() == 0:
        say("Don't run this as root: her files are in your own home.")
        return 1
    conf = backup_conf()
    dest, keys = conf["to"], conf["keys"] or "--with-keys" in args
    if "--to" in args:
        i = args.index("--to")
        if i + 1 >= len(args):
            say("--to needs a folder")
            return 2
        dest = args[i + 1]
    if not dest:
        say('Backups are off: set "backup": {"to": "/a/folder"} in settings.json, '
            "or run delilah backup --to FOLDER.")
        return 0
    dest = os.path.expanduser(dest)
    ok, why = reachable(dest)
    if not ok:
        say("Backup skipped: %s %s (a network share that isn't mounted?)." % (dest, why))
        today = datetime.date.today().isoformat()
        if _state().get("missing_notified") != today:
            notify("%s's backup skipped" % settings.name(),
                   "%s %s. Tried again at the next backup." % (dest, why))
            _save_state(missing_notified=today)
        _save_state(last_try={"at": time.time(), "ok": False, "why": "%s %s" % (dest, why)})
        return 0
    files = backup_files(keys)
    path = os.path.join(dest, _archive_name(dest, datetime.datetime.now()))
    try:
        write_archive(path, files, keys)
    except OSError as e:
        say("Backup failed: %s" % e)
        notify("%s's backup failed" % settings.name(), str(e))
        _save_state(last_try={"at": time.time(), "ok": False, "why": str(e)})
        return 1
    gone = prune(dest, conf["keep"])
    size = os.path.getsize(path)
    say("Backed up %d files to %s (%s; %s)." % (
        len(files), path, _size(size),
        "API keys and the web server's key included" if keys else
        "API keys and the web server's key not included: --with-keys adds them"))
    if gone:
        say("Kept the newest %d; removed %s." % (conf["keep"], ", ".join(gone)))
    _save_state(last={"at": time.time(), "file": path, "files": len(files), "size": size,
                      "keys": keys},
                last_try={"at": time.time(), "ok": True, "why": ""})
    return 0


def backup_line():
    """(ok, text) for `delilah check`."""
    conf, st = backup_conf(), _state()
    last, tried = st.get("last") or {}, st.get("last_try") or {}
    when = (lambda t: datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M"))
    if not conf["to"]:
        if last:
            return True, "backup: off; the last one (by hand) %s, %s" % (when(last["at"]), last["file"])
        return False, 'backup: off (set "backup": {"to": "/a/folder"} in settings.json)'
    if tried and not tried.get("ok"):
        return False, "backup: the last try (%s) was skipped: %s" % (when(tried["at"]), tried.get("why"))
    if not last:
        return False, "backup: to %s at %s every night, none made yet" % (conf["to"], conf["at"])
    old = time.time() - last["at"] > 3 * 86400
    return not old, "backup: %s, %s%s" % (when(last["at"]), last["file"],
                                           " (over 3 days ago: is the timer on?)" if old else "")


def _member_target(name):
    """Where an archive member goes, or None if it isn't one of hers."""
    parts = name.split("/")
    if not name or name.startswith("/") or ".." in parts or "" in parts[1:] or len(parts) < 2:
        return None
    base = {"config": settings.DIR, "data": data_dir()}.get(parts[0])
    return os.path.join(base, *parts[1:]) if base else None


def read_archive(path):
    """(manifest, [(member, target)]) or raises ValueError for anything that
    isn't plainly one of her backups (links, devices, paths outside her folders)."""
    out, manifest = [], {}
    with tarfile.open(path, "r:gz") as tar:
        for m in tar.getmembers():
            if m.name == MANIFEST and m.isfile():
                manifest = json.loads(tar.extractfile(m).read() or b"{}")
                continue
            target = _member_target(m.name)
            if target is None or not (m.isfile() or m.isdir()):
                raise ValueError("%s isn't one of her backups (it has %s)" % (path, m.name))
            if m.isfile():
                out.append((m, target))
    return manifest, out


def restore(args):
    """`delilah restore ARCHIVE [--yes]`: asks, stops the service, keeps a copy
    of every file it replaces, puts the archive's files back, restarts."""
    if os.geteuid() == 0:
        say("Don't run this as root: her files are in your own home.")
        return 1
    paths = [a for a in args if not a.startswith("-")]
    if len(paths) != 1:
        say("delilah restore ARCHIVE   (one of the delilah-*.tar.gz backups)")
        return 2
    path = os.path.expanduser(paths[0])
    try:
        manifest, members = read_archive(path)
    except (OSError, tarfile.TarError, ValueError) as e:
        say("Can't restore %s: %s" % (path, e))
        return 1
    replaced = [t for _, t in members if os.path.exists(t)]
    say("%s: made %s, %d files%s." % (os.path.basename(path), manifest.get("made", "?"),
                                      len(members), ", with keys" if manifest.get("keys") else ""))
    say("It puts back her settings and data in %s and %s; %d of your files are replaced "
        "(a copy of them is kept first). Files not in it are left as they are."
        % (settings.DIR, data_dir(), len(replaced)))
    if "--yes" not in args and "-y" not in args:
        if not sys.stdin.isatty():
            say("No terminal to ask in: run `delilah restore ARCHIVE --yes`.")
            return 1
        if not ask("Restore it?"):
            say("Nothing restored.")
            return 1
    was = unit_state()
    if was in ("active", "activating"):
        say("== stopping delilah")
        systemctl("stop", "delilah.service")
    saved = ""
    if replaced:
        folder = os.path.join(data_dir(), "before-restore")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        keep = []
        for t in replaced:
            if t.startswith(settings.DIR + os.sep):
                keep.append((t, "config/" + os.path.relpath(t, settings.DIR)))
            else:
                keep.append((t, "data/" + os.path.relpath(t, data_dir())))
        saved = write_archive(os.path.join(folder, _archive_name(folder, datetime.datetime.now())),
                              keep, keys=True)
        say("== the files it replaces are saved in %s" % saved)
    with tarfile.open(path, "r:gz") as tar:
        for m, target in members:
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            src = tar.extractfile(m)
            tmp = target + ".restore.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                shutil.copyfileobj(src, f)
            os.chmod(tmp, (m.mode & 0o700) or 0o600)
            os.replace(tmp, target)
    say("== restored %d files" % len(members))
    if was in ("active", "activating"):
        systemctl("start", "delilah.service")
        say("== delilah started again")
    say("Done.%s" % (" Undo: delilah restore %s" % saved if saved else ""))
    return 0

# ---- the daily check ----------------------------------------------------------

SELFTEST_WAIT = 90               # a service still starting (just logged in) gets this long
BRAIN_WAIT = 15                  # seconds the brain gets to answer a tiny prompt
DISK_MIN = 500 * 1024 * 1024     # free bytes her logs and history need


def selftest_file():
    return os.path.join(data_dir(), "selftest.json")


def status_file():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "delilah-status.json")


def _read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def never_started(unit="delilah.service"):
    """True when the unit hasn't been up once since this login (a timer that
    caught up at login can run before she starts)."""
    return systemctl("show", "-p", "ActiveEnterTimestampMonotonic", "--value", unit,
                     timeout=15).stdout.strip() in ("0", "")


def check_service():
    """Active and her web server answering. Waits up to SELFTEST_WAIT while
    she is still starting (loading her models, or not started yet this login);
    a service stopped by hand or failed is reported at once."""
    end = time.monotonic() + SELFTEST_WAIT
    while True:
        state = unit_state()
        ok, detail = web_answers() if state == "active" else (False, "")
        if ok:
            return True, "running; " + detail
        starting = state in ("active", "activating", "reloading") or (
            state in ("inactive", "") and never_started())
        if time.monotonic() >= end or not starting:
            if state != "active":
                return False, "she isn't running (delilah.service is %s)" % (state or "unknown")
            return False, "she runs, but " + detail
        time.sleep(3)


def check_mic(running):
    if not running:
        return None, "skipped: she isn't running"
    if _read_json(status_file(), {}).get("deaf"):
        return False, "the mic is silent (muted or unplugged?)"
    return True, "the mic sends sound"


def _online(url, timeout=3):
    m = re.match(r"(https?)://([^/:]+)(?::(\d+))?", url or "")
    if not m:
        return False
    port = int(m.group(3) or (443 if m.group(1) == "https" else 80))
    try:
        socket.create_connection((m.group(2), port), timeout).close()
        return True
    except OSError:
        return False


def _ask_brain(conf, timeout):
    import llm
    body = {"messages": [{"role": "user", "content": "Reply with one word: ok"}],
            "think": False, "stream": False,
            "options": {"temperature": 0, "num_predict": 10}}
    return llm._chat(conf, body, timeout)       # no fallback: the brain itself must answer


def check_brain():
    """The default brain (the local one while private mode is on, or when the
    default is the live voice brain) answers a tiny prompt in BRAIN_WAIT s."""
    import llm
    conf = llm.target()
    chosen = settings.brain()
    note = ""
    if settings.get("private"):
        if conf.get("kind") != "ollama":
            return None, "skipped: private mode"
        note = " (private mode: her local brain)"
    elif chosen["name"] != conf["name"]:
        note = " (the %s brain isn't tested here)" % chosen["name"]
    if conf.get("kind") == "openai" and not _online(conf.get("url", "")):
        return None, "skipped: no network to reach the %s brain" % conf["name"]
    out, t = {}, time.monotonic()

    def ask_it():
        try:
            out["reply"] = _ask_brain(conf, BRAIN_WAIT)
        except Exception as e:
            out["error"] = e
    th = threading.Thread(target=ask_it, daemon=True)
    th.start()
    th.join(BRAIN_WAIT + 1)
    took = time.monotonic() - t
    label = "%s (%s)" % (conf["name"], conf.get("model", ""))
    if th.is_alive() or took > BRAIN_WAIT:
        return False, "the brain %s didn't answer within %d s" % (label, BRAIN_WAIT)
    if "error" in out:
        return False, "the brain %s didn't answer: %s" % (label, str(out["error"])[:160])
    return True, "the brain %s answered in %.1f s%s" % (label, took, note)


def load_voice():
    import voice
    voice.load()


def load_wake():
    import wake
    wake.Wake(label="selftest")         # its own keywords file: not the one the service uses


def check_voice():
    if not (os.path.exists(os.path.join(HERE, "kokoro", "kokoro-v1.0.onnx"))
            and os.path.exists(os.path.join(HERE, "kokoro", "voices-v1.0.bin"))):
        return False, "her voice (Kokoro) is missing: scripts/fetch-models.sh"
    try:
        load_voice()
    except Exception as e:
        return False, "her voice (Kokoro) doesn't load: %s" % str(e)[:160]
    return True, "her voice (Kokoro) loads"


def check_wake():
    import glob
    if not glob.glob(os.path.join(HERE, "kws", "*", "tokens.txt")):
        return None, "skipped: no wake-word model (Whisper listens for the name)"
    try:
        load_wake()
    except Exception as e:
        return False, "the wake-word model doesn't load: %s" % str(e)[:160]
    return True, "the wake-word model loads"


def _free(path):
    while path and not os.path.exists(path):
        path = os.path.dirname(path)
    return shutil.disk_usage(path or "/").free


def check_disk():
    places = [("her logs", data_dir())]
    if os.path.isdir("/var/log/journal"):
        places.append(("the journal", "/var/log/journal"))
    worst = min((_free(p), what) for what, p in places)
    if worst[0] < DISK_MIN:
        return False, "the disk is nearly full: %s free for %s" % (_size(worst[0]), worst[1])
    return True, "%s free for her logs" % _size(worst[0])


def selftest(args):
    """`delilah selftest`: writes ~/.local/share/delilah/selftest.json, prints
    each check, and sends a notification only when one fails. 0 = all fine."""
    checks = []

    def run(name, fn, *a):
        try:
            ok, detail = fn(*a)
        except Exception as e:
            ok, detail = False, "%s: %s" % (type(e).__name__, str(e)[:160])
        checks.append({"name": name, "ok": ok is not False, "skipped": ok is None,
                       "detail": detail})
        say("  %s %-8s %s" % ("-- " if ok is None else "ok " if ok else "XX ", name, detail))
        return ok

    running = run("service", check_service)
    run("mic", check_mic, bool(running) or unit_state() == "active")
    run("brain", check_brain)
    run("wake", check_wake)
    run("voice", check_voice)
    run("disk", check_disk)
    ok = all(c["ok"] for c in checks)
    result = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "ok": ok,
              "checks": checks}
    os.makedirs(data_dir(), mode=0o700, exist_ok=True)
    tmp = selftest_file() + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(result, f, indent=1)
    os.replace(tmp, selftest_file())
    if ok:
        say("All fine.")
        return 0
    bad = "; ".join(c["detail"] for c in checks if not c["ok"])
    notify("%s's daily check: %s" % (settings.name(), bad), "delilah selftest shows every check")
    return 1


def selftest_line():
    """(ok, text) for `delilah check`."""
    got = _read_json(selftest_file(), None)
    if not isinstance(got, dict):
        return False, "daily check: never run (delilah selftest)"
    when = str(got.get("at", "?")).replace("T", " ")[:16]
    if got.get("ok"):
        return True, "daily check: all fine (%s)" % when
    bad = "; ".join(c.get("detail", "") for c in got.get("checks", []) if not c.get("ok"))
    return False, "daily check failed (%s): %s" % (when, bad)


def cli(args):
    if not args:
        return 2
    cmd, rest = args[0], args[1:]
    if cmd == "update":
        return update(rest)
    if cmd == "backup":
        return backup(rest)
    if cmd == "restore":
        return restore(rest)
    if cmd == "selftest":
        return selftest(rest)
    if cmd == "render-unit" and len(rest) == 1 and re.fullmatch(r"[\w@.-]+", rest[0]):
        sys.stdout.write(render_unit(HERE, rest[0]))   # scripts/install.sh
        return 0
    say(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
