"""Keeping her running: updating a git install safely.

    delilah update [--yes]     pull the new version, test it, restart, roll back if she breaks
    delilah update --check     only say whether there is a new version

Runs from the command line (delilah.py hands these words over before it
imports anything heavy, so `delilah update` still works when a module of
hers is broken). Light imports only: settings, and the standard library.
"""

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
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
    return [update_line()]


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


def cli(args):
    if not args:
        return 2
    cmd, rest = args[0], args[1:]
    if cmd == "update":
        return update(rest)
    say(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
