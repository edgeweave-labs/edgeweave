"""Try-out devices: the interface behind "try this app before it is on my device".

The platform has no devices of its own: an app is tried and debugged on a physical one. A plugin can add devices to the live Hub through the `try_out`
extension point (plugins/extensions.py, declared in plugin.toml; docs/guides/write-a-plugin.md). When there is none, everything below is `Attached` itself:
the Hub has no such devices, the check before an install does not run the app, and the methods in `methods` do not exist.
"""

__all__ = ["Attached", "TryOut", "attach", "check_app", "trials"]


class Attached:
    """What a live Hub asks about try-out devices. A device has a name in the Hub like any other; one with an owner (an app) runs that app's working folder and
    nothing else, one without is installed on like a physical device."""

    methods = {}                             # {("deploy" | "devices", method of that Hub capability): async fn(args) -> the reply}

    async def start_devices(self):
        """The Hub starts, before the installed apps do."""

    async def start_apps(self):
        """The installed apps are running."""

    async def stop_apps(self):
        """The Hub ends."""

    async def stop_devices(self):
        """The apps are stopped."""

    def has(self, name):
        return False

    def owner_of(self, name):
        return None

    def source_of(self, name):
        """The device or model it was copied from."""
        return None

    async def check(self, app, sha, folder, targets, caps, plan, settings, again):
        """Run this version of the app somewhere harmless before it is installed on `targets`. None: not done here; otherwise {"state", "ok", "reasons",
        "warnings", "errors", "rejected", ...} in the caller's language. `again`: do not answer from an earlier run."""
        return None


class TryOut:
    """A plugin's object subclasses this; `kind`, `label` and `origin` are filled in by the platform from plugin.toml."""

    kind = ""
    label = ""
    origin = ""

    def attach(self, deployer):
        """The live Hub is being put together (`deployer`: hub.deploy.Deployer). Returns an Attached."""
        raise NotImplementedError

    def trials(self, engine):
        """Where the workbench's vibe rounds try an app out (`engine`: vibe.engine.Engine). Returns a vibe.trials.Trials."""
        raise NotImplementedError

    async def check_app(self, app, app_dir, out_dir, info, restart, timeout):
        """`weave vibe check`: run the app on its trial devices and read the pictures back. info: the connection of this round (cli/hubfile.py).
        Returns (the result, its lines); raises vibe.check.CheckError when it cannot be done."""
        raise NotImplementedError


def _first():
    from plugins import extensions
    extensions.load()
    return next(iter(extensions.get("try_out")), None)


def attach(deployer):
    """The try-out devices of this Hub: the first plugin's that has some, else none."""
    one = _first()
    return one.attach(deployer) if one else Attached()


def trials(engine):
    from vibe.trials import Trials
    one = _first()
    return one.trials(engine) if one else Trials(engine)


async def check_app(app, app_dir, out_dir, hub_file, restart, timeout):
    """`weave vibe check` of the app: on its trial devices when a plugin brings some, else without a device (vibe/check.py). Returns (the result, its lines)."""
    from cli import hubfile
    from vibe import check
    one = _first()
    if one:
        return await one.check_app(app, app_dir, out_dir, hubfile.read(hub_file), restart, timeout)
    res = await check.run(app, app_dir)
    return res, check.lines(res)
