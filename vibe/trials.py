"""Where a round of vibe tries the app out, and how the workbench judges it.

The platform has no device to spare for that: `Trials` reads app.toml and compiles the Lua (vibe/check.py), says which physical devices the app is for, and the user
sees the picture once the app is installed on one of them. A plugin that brings devices to try apps on (plugins/tryout.py) returns a subclass from `TryOut.trials`."""
import contextlib

from vibe import check, fitting


class Trials:
    # What the workbench and the agent's prompt say about it. A subclass replaces what it does differently.
    prompt = "這裡沒有可以試跑的裝置：bin/weave vibe check 只檢查 app.toml 和 Lua 的寫法，沒有 mock、shot、press、set。需要使用者選設計時用 vibe choice 說明，不用交圖；結尾要說清楚畫面還沒有在裝置上看過"
    judging = "工作台檢查 app.toml 和程式的寫法"
    refused = "工作台檢查沒通過"
    checking = "檢查這個小專案"                    # what `bin/weave vibe check` does, as a step on the page
    fix = "工作台自己檢查了這個小專案，沒通過："
    done = "完成。畫面還沒有在裝置上看過，裝到你的裝置就看得到。"
    bad_revert = "檢查沒通過"

    # What `bin/weave` subcommands the agent may also run: {name: {"out": it must write to the app's out folder, "file": which argument is a file to read,
    # "values": flags that take a value, "refuse": arguments that are not allowed}} (vibe/guard.py), and the folders it may also read.
    commands = {}
    readable = ()

    def __init__(self, engine):
        self.engine = engine

    async def ensure(self, name, restart=True):
        """Before a round: somewhere to run the app."""

    async def draft(self, name):
        """What runs of this app now, or None."""
        return None

    async def targets(self, name):
        """[(the model, the device's name)] the app is written for: here the registered physical devices it fits."""
        spec = self.engine.spec_of(name)
        if spec is None:
            return []
        by_id, host = {m["id"]: m for m in fitting.models()}, fitting.host_caps()
        return [(by_id[d["board"]], d["name"]) for d in self.engine.physical_devices()
                if d["board"] in by_id and fitting.fit(spec, by_id[d["board"]], host)[0]]

    @contextlib.asynccontextmanager
    async def scoped(self, name):
        """A narrow connection to the Hub for the agent and the judge of one round, or None: the agent gets no connection at all."""
        yield None

    async def judge(self, name, out_dir, info):
        return await check.run(name, self.engine.root / name)

    def lines(self, verdict):
        return check.lines(verdict)
