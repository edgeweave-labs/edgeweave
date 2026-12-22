"""host.actions test helpers: a fake host (queue tool, wpctl output and mute state) and a catalogue built from the example config."""
import time

from hostnode import hostactions as H
from tests.support import ROOT

EXAMPLE_CONFIG = ROOT / "config" / "host-actions.example.toml"
QUEUE_TOOL = "/usr/bin/some-tool"
WPCTL = "/usr/bin/wpctl"
QUEUE_OUT = ("tool 1.0\n"
             "state: running 2, queued %d (roots 15, children 16)\n")


class FakeHost:
    """Stands in for the real commands: implements the runner interface of hostnode.hostactions, async (argv, timeout, capture) -> (exit code, stdout).
    muted / volume are a fake PipeWire state (set-mute really toggles it); queue is the queue length the tool reports.
    gate: {"mute": asyncio.Event}; when set, the run of that command waits until the event is set (to test the "running" state).
    fail: names of commands that answer a non-zero exit code ("queue-status", "get-volume", "set-mute")."""

    def __init__(self):
        self.muted, self.volume, self.queue = False, 0.45, 31
        self.gate, self.fail, self.calls = {}, set(), []

    def count(self, name):
        return sum(1 for c in self.calls if c == name)

    async def __call__(self, argv, timeout, capture):
        exe = argv[0].rsplit("/", 1)[-1]
        name = "queue-status" if exe == "some-tool" else (argv[1] if exe == "wpctl" else exe)
        self.calls.append(name)
        gate = self.gate.get(name)
        if gate is not None:
            await gate.wait()
        if name in self.fail:
            return 1, ""
        if name == "queue-status":
            return 0, QUEUE_OUT % self.queue
        if name == "get-volume":
            return 0, "Volume: %.2f%s\n" % (self.volume, " [MUTED]" if self.muted else "")
        if name == "set-mute":
            self.muted = not self.muted
            return 0, ""
        return 0, ""


class Env:
    """Minimal environment for example_catalog when there is no test environment: a clock and (optionally) named status sources."""

    def __init__(self, clock=time.time, builtins=None):
        self.clock, self.builtins = clock, builtins or {}


def example_catalog(env, host, without=("hub-restart",), **kw):
    """The catalogue of config/host-actions.example.toml with the fake host; status_builtin sources come from env.builtins (none = unreadable).
    without: action ids to leave out (default: hub-restart; tests that look at it pass without=())."""
    raw = H.load_config_file(EXAMPLE_CONFIG)
    raw = {**raw, "action": [a for a in raw["action"] if a["id"] not in without]}
    return H.Catalog(raw, runner=host, builtins=env.builtins, clock=env.clock, **kw)
