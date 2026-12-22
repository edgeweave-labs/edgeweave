"""See ../plugin.toml."""
from pathlib import Path

from cli.command import Command
from i18n import cli_lang, t
from plugins.offers import PLAIN
from plugins.tryout import Attached, TryOut
from vibe.trials import Trials
from workbench.httpd import json_response
from workbench.part import Part

NAME = "bench-1"
events = []                         # what the Hub asked, for the test


class OneDevice(Attached):
    def __init__(self, deployer):
        self.methods = {("devices", "sim_add"): self.m_sim_add}

    async def m_sim_add(self, args):
        return {"ok": True, "name": NAME}

    async def start_devices(self):
        events.append("start")

    async def stop_devices(self):
        events.append("stop")

    def has(self, name):
        return name == NAME

    async def check(self, app, sha, folder, targets, caps, plan, settings, again):
        events.append(("check", app, sorted(targets)))
        bad = "BAD" in (Path(folder) / "main.lua").read_text(encoding="utf-8")
        return {"state": "ran", "ok": not bad, "reasons": ["it broke on the bench"] if bad else [], "warnings": [], "errors": [], "rejected": [],
                "boards": [], "shows": 1, "seconds": 0.0}


class BenchTrials(Trials):
    prompt = "try it on " + NAME
    commands = {"bench": {}}


class Bench(TryOut):
    def attach(self, deployer):
        return OneDevice(deployer)

    def trials(self, engine):
        return BenchTrials(engine)

    async def check_app(self, app, app_dir, out_dir, info, restart, timeout):
        return {"ok": True, "app": app}, ["ran on " + NAME]


class BenchCommand(Command):
    command = "bench"

    def add_arguments(self, parser):
        parser.add_argument("--loud", action="store_true")

    def run(self, args):
        words = t("bench.on", cli_lang(), name=NAME)
        print(words.upper() if args.loud else words)
        return 3


class BenchPart(Part):
    static = Path(__file__).parent / "page"
    scripts = ("bench.js",)
    routes = {("GET", "/api/bench"): PLAIN}

    def mount(self, wb, get, post):
        @get("/api/bench")
        async def bench(req):
            return json_response({"name": NAME})


def register_extensions(reg):
    reg.add("try_out", "bench.device", Bench())
    reg.add("cli_command", "bench.bench", BenchCommand())
    reg.add("workbench_part", "bench.page", BenchPart())
