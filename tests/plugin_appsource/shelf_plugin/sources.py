"""The test plugin's app source: two apps with versions v1, v2... held in memory. It implements only what an AppSource must have."""
from plugins.appsource import AppLoc, AppSource, SourceError

TOML = 'id = "%s"\nsummary = "%s"\ntags = ["shelf"]\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
LUA = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%s", tier = "small", color = "black" } } })
end
'''


def _version(n, word, app, summary):
    return {"version": "v%d" % n, "at": 1_800_000_000 + n, "subject": "%s: %s" % (app, word),
            "files": {"app.toml": TOML % (app, summary), "main.lua": LUA % word}}


SHELF = {
    "shelf-hello": [_version(1, "one", "shelf-hello", "Says hello"), _version(2, "two", "shelf-hello", "Says hello")],
    "shelf-quiet": [_version(1, "quiet", "shelf-quiet", "Says nothing much")],
}


class ShelfSource(AppSource):
    def list_apps(self):
        return [{"id": app, "summary": vs[-1]["files"]["app.toml"].split('summary = "')[1].split('"')[0], "tags": ["shelf"],
                 "version": vs[-1]["version"]} for app, vs in sorted(SHELF.items())]

    def locate(self, name):
        return AppLoc(self, name) if name in SHELF else None

    def _versions(self, loc):
        if loc.app not in SHELF:
            raise SourceError("The shelf has no app %s" % loc.app)
        return SHELF[loc.app]

    def resolve(self, loc, version=None):
        vs = self._versions(loc)
        if version in (None, ""):
            return vs[-1]["version"]
        if version not in [v["version"] for v in vs]:
            raise SourceError("The shelf has no version %s of %s" % (version, loc.app))
        return version

    def versions(self, loc, limit=20):
        return [{"version": v["version"], "short": v["version"][:8], "at": v["at"], "subject": v["subject"]}
                for v in reversed(self._versions(loc))][:limit]

    def extract(self, loc, version, dest):
        files = next(v["files"] for v in self._versions(loc) if v["version"] == self.resolve(loc, version))
        if (dest / "app.toml").exists():
            return dest                                       # a version never changes: taken out once
        dest.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (dest / name).write_text(text, encoding="utf-8")
        return dest


def register_extensions(reg):
    reg.add("app_source", "shelf.apps", ShelfSource())
