"""Platform adapters: where the actions meet the operating system.

settings "platform" picks the module ("linux", the default and only one so
far; "fake" for tests). The actions ask for an area and call it:

    import adapters
    adapters.media().control("pause")
    adapters.notify().show("Delilah", "Done", timeout_ms=4000)
    adapters.desktop().monitors()

adapters/base.py says what each area has to provide. use() swaps in a
platform object (tests: adapters.fake.Platform()); use(None) goes back to
the one settings name.
"""

import importlib

_now = {"which": None, "platform": None, "forced": None}


def get():
    """The platform in use (made once per settings "platform" value)."""
    if _now["forced"] is not None:
        return _now["forced"]
    import settings
    which = str(settings.load().get("platform") or "linux").strip() or "linux"
    if which != _now["which"]:
        try:
            module = importlib.import_module("adapters." + which)
        except ImportError as e:
            print("platform %r: no such adapter (%s), using linux" % (which, e), flush=True)
            module = importlib.import_module("adapters.linux")
        _now.update(which=which, platform=module.Platform())
    return _now["platform"]


def use(platform):
    """Use this platform object until use(None). Returns it."""
    _now["forced"] = platform
    return platform


def media():
    return get().media


def notify():
    return get().notify


def desktop():
    return get().desktop
