"""SYS-RES: the read-only system resources an ordinary app can read (docs/reference/app-api.md, "Resources"): memory and reboots in `sys.status.get`, `sys.status.storage`, `sys.status.power`,
the per-app space and Lua memory of `sys.apps.list`, the Lua memory of `sys.app.get`. The device's system layer (firmware/ew_system/resources.c, powerlog.c) on the simulated device.
The app that asks is not a system app: nothing here needs a permission."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.support_apps import make_app, place
from tests.support_sys import SysHost

PROBE = r'''local weave = require "weave"
local screen, st, apps, app, touch = weave.need("screen"), weave.need("status"), weave.need("apps"), weave.need("app"), weave.need("touch")
local function js(v)
  local t = type(v)
  if t == "table" then
    if #v > 0 or next(v) == nil then
      local o = {}
      for i = 1, #v do o[#o + 1] = js(v[i]) end
      return "[" .. table.concat(o, ",") .. "]"
    end
    local keys = {}
    for k in pairs(v) do keys[#keys + 1] = k end
    table.sort(keys)
    local o = {}
    for _, k in ipairs(keys) do o[#o + 1] = js(k) .. ":" .. js(v[k]) end
    return "{" .. table.concat(o, ",") .. "}"
  elseif t == "string" then
    local esc = v:gsub('[\\"]', "\\%0"):gsub("[^\32-\126]", function(c) return string.format("\\u%04x", c:byte()) end)
    return '"' .. esc .. '"'
  else return tostring(v) end
end
local function dump(tag, r)          -- the log line is short: the answer goes out in pieces of 100 characters
  local text = js(r)
  local n = math.ceil(#text / 100)
  for i = 1, n do weave.log(string.format("res %s %d/%d %s", tag, i, n, text:sub((i - 1) * 100 + 1, i * 100))) end
end
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
touch:on("event", function(t)
  if t.kind ~= "tap" then return end
  if t.y < 150 then dump("get", st:get())
  elseif t.y < 300 then dump("storage", st:storage())
  elseif t.y < 450 then dump("power", st:power())
  elseif t.y < 600 then dump("apps", apps:list(true))
  elseif t.y < 700 then dump("plain", apps:list())
  else dump("app", app:get()) end
end)
'''
TOML_EXTRA = '''
[needs.status]
kind  = "sys.status"
count = "one"

[needs.apps]
kind  = "sys.apps"
count = "one"

[needs.touch]
kind  = "input.touch"
count = "one"
'''
Y = {"get": 100, "storage": 200, "power": 400, "apps": 500, "plain": 650, "app": 750}
EPOCH = 1795500300            # 2026-11-24 06:05 UTC (the simulator's boot time)
HOUR = 3600000


class Probe(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ew-res-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def probe_app(self, app_id="probe", **kw):
        return make_app(self.tmp / "src", app_id, lua=PROBE, toml_extra=TOML_EXTRA, **kw)

    def ask(self, h, what):
        """Tap the probe app where it answers `what`; return the table it logged."""
        n = len(h.logs)
        h.touch(240, Y[what])
        pieces = {}
        for line in h.logs[n:]:
            if " res %s " % what in line or line.startswith("res %s " % what):
                idx, text = line.split("res %s " % what, 1)[1].split(" ", 1)
                pieces[int(idx.split("/")[0])] = text
        if not pieces:
            raise AssertionError("no answer for %s: %s" % (what, h.logs[n:]))
        return json.loads("".join(pieces[i] for i in sorted(pieces)))

    def settle(self, h, what, key, tries=60):
        """Ask until the answer has `key` (the measuring is done in the background, one unit per round)."""
        for _ in range(tries):
            r = self.ask(h, what)
            if r.get(key) in (True,) or (key != "ready" and key in r):
                return r
            h.step(20)
        raise AssertionError("never got %s: %s" % (key, r))


class StatusFacts(Probe):
    def test_get_carries_memory_and_the_24_hour_reboots_beside_the_old_fields(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            r = self.ask(h, "get")
            self.assertEqual((r["heap_free_kb"], r["heap_min_kb"], r["psram_free_kb"]), (200, 88, 5632))
            self.assertEqual(r["reboots_24h"], 1)                       # this boot
            self.assertEqual(r["battery"], 55)                         # the old fields are all still there
            self.assertTrue({"name", "version", "boots", "reset", "uptime_s"} <= set(r))
            h.reboot()
            h.cmd("launch probe")
            self.assertEqual(self.ask(h, "get")["reboots_24h"], 2)    # the same ring sys.settings.info reads

    def test_reboots_are_left_out_while_the_clock_is_not_set(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.clock(None)
            h.cmd("launch probe")
            self.assertNotIn("reboots_24h", self.ask(h, "get"))

    def test_lua_memory_of_the_running_app_is_in_sys_app_get(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            r = self.ask(h, "app")
            self.assertGreater(r["lua_kb"], 0)
            self.assertGreaterEqual(r["lua_peak_kb"], r["lua_kb"])
            self.assertEqual(r["lua_limit_kb"], 2048)                  # EW_SYS_DEFAULT_HEAP_LIMIT, the same number the runtime was started with


class Storage(Probe):
    def test_each_storage_has_used_and_total_and_a_missing_card_says_so(self):
        with SysHost(shots=True, sd=True, internal=True) as h:
            place(h.internal_dir, self.probe_app())          # the app that asks lives in the internal storage: it stays when the card is pulled
            place(h.sd_dir, make_app(self.tmp / "src2", "oncard"))
            h.cmd("start")
            h.cmd("launch probe")
            first = self.ask(h, "storage")
            self.assertFalse(first["ready"])                           # nothing is measured inside the call: the first answer only starts the measuring
            self.assertTrue(first["sd"]["present"] and first["internal"]["present"])
            r = self.settle(h, "storage", "ready")
            self.assertEqual(r["sd"]["total_kb"], 31457280)
            self.assertGreaterEqual(r["sd"]["used_kb"], 12)           # the probe app: app.toml, main.lua, util.lua, app.cbor, each in a 4 KB cluster
            self.assertEqual(r["internal"]["total_kb"], 5408)
            self.assertGreaterEqual(r["internal"]["used_kb"], 12)
            h.cmd("sd off")
            h.cmd("storage_changed")
            h.step(20)
            r = self.settle(h, "storage", "ready")
            self.assertEqual(r["sd"], {"present": False})
            self.assertTrue(r["internal"]["present"])

    def test_a_board_without_an_sd_slot_has_no_sd(self):
        with SysHost(shots=True, internal=True) as h:
            place(h.internal_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            r = self.settle(h, "storage", "ready")
            self.assertEqual(r["sd"], {"present": False})
            self.assertTrue(r["internal"]["present"])


class AppSpace(Probe):
    def test_each_app_reports_where_it_lives_and_what_it_takes(self):
        with SysHost(shots=True, sd=True, internal=True, kv=True) as h:
            src = self.probe_app()
            place(h.sd_dir, src)
            place(h.internal_dir, make_app(self.tmp / "src2", "inside", label="IN"))
            h.cmd("start")
            h.cmd("launch probe")
            first = self.ask(h, "apps")
            self.assertEqual({a["id"]: a["store"] for a in first["apps"] if a["id"] in ("probe", "inside", "about")},
                             {"probe": "sd", "inside": "internal", "about": "builtin"})
            self.assertFalse(first["ready"])
            r = self.settle(h, "apps", "ready")
            by_id = {a["id"]: a for a in r["apps"]}
            on_card = sum(f.stat().st_size for f in (h.sd_dir / "apps" / "probe").rglob("*") if f.is_file())
            self.assertEqual(by_id["probe"]["bytes"], on_card)
            self.assertGreater(on_card, 0)
            self.assertEqual(by_id["probe"]["data_bytes"], 0)         # it never wrote anything
            self.assertGreater(by_id["about"]["bytes"], 1000)           # a built-in app: the Lua in the image
            self.assertNotIn("prev_bytes", by_id["probe"])             # no earlier version
            self.assertGreater(by_id["probe"]["lua_peak_kb"], 0)       # it is the one running
            self.assertNotIn("lua_peak_kb", by_id["inside"])           # never ran since boot: not made up

    def test_the_plain_list_is_unchanged(self):
        with SysHost(shots=True, sd=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            r = self.ask(h, "plain")
            self.assertNotIn("ready", r)
            self.assertTrue(all(set(a) <= {"id", "name", "mark", "tag", "current", "icon"} for a in r["apps"]))

    def test_weave_store_and_the_earlier_version_count(self):
        store = '''local weave = require "weave"
local screen = weave.need("screen")
screen:show({ background = "white", elements = { { kind = "rect", x = 10, y = 10, w = 40, h = 40, color = "black", filled = true } } })
weave.store.set("blob", string.rep("x", 1000))
'''
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, make_app(self.tmp / "src", "keeper", "1.0", lua=store))
            h.cmd("start")
            h.cmd("launch keeper")
            place(h.sd_dir, self.probe_app())
            h.cmd("storage_changed")
            h.step(20)
            h.cmd("launch probe")
            r = self.settle(h, "apps", "ready")
            keeper = {a["id"]: a for a in r["apps"]}["keeper"]
            self.assertGreaterEqual(keeper["data_bytes"], 1000)        # the record weave.store keeps (key store.keeper)
            self.assertLess(keeper["data_bytes"], 1100)


class Power(Probe):
    def hours(self, h, n, pct_start, drain, **power):
        """Let n hours go by: each hour adds the given counters, the battery falls by `drain`, and the device's own step takes its sample."""
        pct = pct_start
        for _ in range(n):
            pct -= drain
            h.battery(pct)
            h.power_add(**power)
            h.step(HOUR)
        return pct

    def test_the_curve_the_drain_and_the_time_left_come_from_the_hourly_record(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            h.battery(90)
            h.power_add(t0=0, t2=1000, asleep=1000)                      # the first minutes after boot
            h.step(10 * 60000)
            now = self.hours(h, 6, 90, 2, t0=20000, t1=15000, t2=40000, t3=0, asleep=3525000, wakes=61, wifi=60000)
            r = self.ask(h, "power")
            self.assertEqual(r["battery"], now)
            self.assertEqual(r["curve"][-1], now)                        # the last point is this hour
            self.assertEqual(len(r["curve"]), 24)
            self.assertEqual(r["curve"][:16], [-1] * 16)                 # nothing was recorded before
            seen = [c for c in r["curve"] if c >= 0]
            self.assertEqual(seen, sorted(seen, reverse=True))           # it only falls
            self.assertEqual(r["drain_x10"], 20)                         # 2 % an hour
            self.assertEqual(r["remain_h"], now // 2)
            self.assertEqual(r["awake_s"][0], 6 * 20)
            self.assertEqual(r["awake_s"][1], 6 * 15)
            self.assertGreaterEqual(r["awake_s"][2], 6 * 40)
            self.assertGreaterEqual(r["asleep_pct"], 97)
            self.assertEqual(r["wakes"], 6 * 61)
            self.assertGreaterEqual(r["wifi_s"], 6 * 60)

    def test_refreshes_are_the_panels_own_count(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            h.power_add(t2=1000)
            h.step(5 * 60000)
            r = self.ask(h, "power")
            self.assertEqual(r["refreshes"], h.info()["presents"])      # the node core's counter, not a second one
            self.assertGreater(r["refreshes"], 0)

    def test_no_drain_is_told_while_charging_and_there_are_not_enough_hours(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            h.battery(80)
            h.power_add(t2=1000)
            h.step(6 * 60000)
            r = self.ask(h, "power")
            self.assertNotIn("drain_x10", r)
            self.assertNotIn("remain_h", r)
            self.assertEqual(r["hours"], 1)
            self.hours(h, 4, 80, 1, t2=1000)
            h.vbus(True)
            h.battery(100)
            r = self.ask(h, "power")
            self.assertTrue(r["vbus"])
            self.assertNotIn("remain_h", r)                              # on external power nothing is running down

    def test_the_record_survives_a_reboot_and_a_power_cut_loses_at_most_the_hour_in_progress(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            h.battery(90)
            h.power_add(t2=1000)
            h.step(6 * 60000)
            self.hours(h, 5, 90, 1, t0=1000, wakes=2)
            before = self.ask(h, "power")
            self.assertGreaterEqual(before["hours"], 5)
            h.reboot()
            h.cmd("launch probe")
            after = self.ask(h, "power")
            self.assertEqual(after["curve"][:-2], before["curve"][:-2])   # the hours that were completed and saved are still there
            self.assertGreaterEqual(after["hours"], before["hours"] - 1)

    def test_a_damaged_record_starts_over_instead_of_being_believed(self):
        with SysHost(shots=True, sd=True, kv=True) as h:
            place(h.sd_dir, self.probe_app())
            h.cmd("start")
            h.cmd("launch probe")
            h.battery(70)
            h.power_add(t2=1000)
            h.step(6 * 60000)
            self.hours(h, 3, 70, 1, t0=1000)
            for f in Path(h.kv_dir).iterdir():                          # cut every record in half (the power history is one of them)
                if f.stat().st_size == 820:
                    f.write_bytes(f.read_bytes()[:400])
            h.reboot()
            h.cmd("launch probe")
            r = self.ask(h, "power")
            self.assertLessEqual(r["hours"], 1)                          # only what this boot has seen


if __name__ == "__main__":
    unittest.main()
