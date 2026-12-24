"""A device wakes from deep sleep while the app of its screen is still starting: "is starting" is not "is not there", and the Hub does not send the device back to sleep.

A real Hub, a real weave-rt and a stand-in that sleeps. How fast an app starts is in the hands of the test (support_start.GatedRuntime): main.lua runs when the test opens the gate, and the
test opens it when the platform's patience has run out at least once (`decided`), so nothing here depends on how fast the computer is.
"""
import asyncio
import contextlib
import unittest
from unittest import mock

from hub import starting
from hub.apphost import AppHost
from hub.deployschedule import WAKE_REPLAY_DELAY
from hub.settle import HubSettle
from tests import test_deploy_schedule as S
from tests.fake_device.node import FakeDevice, NodeSleep
from tests.support_deploy import TOKEN, FakeWall, ProdEnv
from tests.support_start import GatedRuntime

GRACE = 0.2                 # the platform's patience after a wake (production: 4 s)
OWN_WINDOW = 0.5            # how long the device waits when nobody says anything (production: 20 s); shorter than any gated start, so only a hold keeps it here
WAKE = 7200                 # what the page asks for with its picture; the device's own interval is 900


def missing(self):
    raise AttributeError("this firmware is older than the method")


class OldSleep(NodeSleep):
    """node.sleep of a firmware from before `hold` and `settled`: it does not declare them."""
    m_hold = property(missing)
    m_settled = property(missing)


class OldDevice(FakeDevice):
    def provider_class(self, kind):
        return OldSleep if kind == "node.sleep" else super().provider_class(kind)


class Base(S.Base):
    @contextlib.asynccontextmanager
    async def env(self, grace=GRACE, **kw):
        self.rt = GatedRuntime()
        try:
            async with ProdEnv(wall=FakeWall(), tz_offset_minutes=0, schedule_kw={"wake_replay_delay": grace}, rt_path=self.rt.path, **kw) as env:
                yield env
        finally:
            self.rt.remove()

    async def scheduled(self, env, day=("pa",), night=("pn",), gated=("pa",), node=None, **words):
        """The screen e1 (asleep) with its schedule; the apps in `gated` start when the test says so."""
        self.pages(env, wake=WAKE, **{"pa": "woke:PA", "pn": "woke:PN", **words})
        if node is None:
            await env.add_node("e1", S.BOARD, deep=True)
        else:
            await node.connect("127.0.0.1", env.hub.port)
            env.nodes["e1"] = node
            await env.settle()
        await env.cycle("e1", "first_boot", wait=0.3)
        for app in gated:
            self.rt.close_gate(app)
        r = await self.set_schedule(env, self.slots(day, night))
        self.assertTrue(r["ok"], r)

    def wake(self, env, wait=OWN_WINDOW):
        self.woke = self.mark(env)
        return asyncio.ensure_future(env.cycle("e1", "timer", wait=wait))

    async def decided(self, env, times=1, since=None):
        """The platform's patience ran out `times` times in this wake: it said that it goes on waiting, or answered in the app's place (then there is nothing more to see)."""
        since = self.woke if since is None else since

        def seen():
            return [e for e in env.hub.trace.events if e["n"] > since and e["ev"] in ("schedule_wake_waiting", "schedule_sleep_hint", "schedule_redraw", "node_down")]
        await env.wait_for(lambda: len(seen()) >= times or any(e["ev"] != "schedule_wake_waiting" for e in seen()))

    @staticmethod
    def mark(env):
        return env.hub.trace.events[-1]["n"]

    def assertDrew(self, env, w, word="PA", app="pa"):
        self.assertTrue(w["answered"], w)
        self.assertEqual([x[:2] for x in S.shows(env)][-1:], [("app:" + app, word)], "the picture of the app that was starting did not reach the device")
        self.assertEqual(w["sleep_seconds"], WAKE, w)
        self.assertEqual(env.events("schedule_sleep_hint"), [], "the platform sent the device to sleep in the app's place")

    def assertLetGo(self, env, w):
        """The platform answered for an app that does not come: the device sleeps, its own count of missed wakes stays at 0."""
        self.assertTrue(w["answered"], w)
        self.assertEqual(w["missed"], 0, w)
        self.assertEqual(S.shows(env), [])
        self.assertEqual(len(env.events("schedule_sleep_hint", app=None)) + len(env.events("schedule_sleep_hint", app="pa")), 1)


class SlowStartTests(Base):
    def test_a_process_that_has_not_run_main_lua_yet_is_waited_for(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env)
                w = self.wake(env)
                await self.decided(env, 4)                        # 4 graces: longer than the device waits by itself
                self.rt.open_gate("pa")
                self.assertDrew(env, await w)
                self.assertEqual(env.deployer.sched.view("e1/screen")["wake_health"]["missed"], 0)
        S.run(go())

    def test_a_process_that_is_not_even_there_yet_is_waited_for(self):
        """The same one step earlier: the computer has not got round to making the process."""
        async def go():
            begin, real = asyncio.Event(), AppHost.start

            async def start(host):
                if host.spec["id"] == "pa":
                    await begin.wait()
                await real(host)
            with mock.patch.object(AppHost, "start", start):
                async with self.env() as env:
                    await self.scheduled(env, gated=())
                    w = self.wake(env)
                    await self.decided(env, 4)
                    begin.set()
                    self.assertDrew(env, await w)
        S.run(go())

    def test_a_running_app_costs_the_device_nothing(self):
        """The usual wake: the app answers, and the platform sends neither a hold nor a word about waiting."""
        async def go():
            async with self.env(grace=WAKE_REPLAY_DELAY) as env:
                await self.scheduled(env, night=("pa",), gated=())
                await env.cycle("e1", "timer", wait=6.0)                          # the process starts in this wake and stays
                at = self.mark(env)
                self.assertDrew(env, await env.cycle("e1", "timer", wait=6.0))
                self.assertEqual([e["ev"] for e in env.hub.trace.events if e["n"] > at and (e.get("method") == "hold" or e["ev"] == "schedule_wake_waiting")], [])
        S.run(go())


class NeverStartsTests(Base):
    """What ends the wait is what became of the start, not a clock."""

    def let_go(self, do):
        async def go():
            async with self.env() as env:
                await self.scheduled(env)
                w = self.wake(env)
                await self.decided(env, 2)
                self.assertGreaterEqual(len(env.events("schedule_wake_waiting", app="pa")), 2)      # it was waited for until then
                r = await do(env)
                self.assertLetGo(env, await w)
                self.assertNotIn("pa", env.deployer.starts)
                return r
        S.run(go())

    def test_it_crashes_before_it_ran(self):
        async def do(env):
            self.rt.die("pa")
            await env.wait_for(lambda: env.deployer.data["deployments"]["pa"]["state"] == "faulted")
        self.let_go(do)

    def main_lua(self, lua, state):
        async def go():
            async with self.env() as env:
                await self.scheduled(env)
                env.repo.commit("pa", "broken", toml=S.toml("pa"), lua=lua)
                self.assertTrue((await env.deploy("pa", ["e1"], wait=0))["ok"])
                w = self.wake(env)
                await self.decided(env, 2)
                self.assertGreaterEqual(len(env.events("schedule_wake_waiting", app="pa")), 2)
                self.rt.open_gate("pa")
                self.assertLetGo(env, await w)
                self.assertEqual(env.deployer.data["deployments"]["pa"]["state"], state)
                self.assertNotIn("pa", env.deployer.starts)
        S.run(go())

    def test_main_lua_cannot_be_loaded(self):
        self.main_lua("this is not Lua", "faulted")

    def test_main_lua_fails_at_its_first_line(self):
        self.main_lua("error('no good')", "active")               # one error does not stop an app; it is up and has nothing to say

    def test_the_owner_stops_it(self):
        async def do(env):
            self.assertTrue((await env.call("stop", app="pa"))["ok"])
        self.let_go(do)

    def test_a_start_that_neither_succeeds_nor_fails_holds_the_device_once_and_not_at_every_wake(self):
        async def go():
            async with self.env() as env:
                clock = FakeWall(0.0)
                env.deployer.starts.clock = clock
                await self.scheduled(env)
                w = self.wake(env)
                await self.decided(env, 3)
                self.assertGreaterEqual(len(env.events("schedule_wake_waiting", app="pa")), 3)
                clock.advance(starting.START_LIMIT)               # it hangs, and nobody tells
                self.assertLetGo(env, await w)
                at = self.mark(env)
                w = await self.wake(env)
                self.assertTrue(w["answered"], w)
                self.assertNotIn("pa", env.deployer.starts)
                self.assertEqual([e for e in env.hub.trace.events if e["n"] > at and e["ev"] == "schedule_wake_waiting"], [])
        S.run(go())


    def test_a_silent_app_on_two_devices_does_not_get_a_new_limit_from_each_of_them(self):
        """A device that comes makes the app start again (it has to know the device). That is no reason to wait another START_LIMIT for an app that said nothing the last time."""
        async def go():
            async with self.env() as env:
                clock = FakeWall(0.0)
                env.deployer.starts.clock = clock
                await env.add_node("e2", S.BOARD, deep=True)
                await env.cycle("e2", "first_boot", wait=0.3)
                await self.scheduled(env)
                r = await env.deploy("pa", ["e1", "e2"], wait=0, replace=True)
                self.assertTrue(r["ok"], r)
                w = self.wake(env)
                await env.wait_for(lambda: "pa" in env.deployer.starts)
                clock.advance(starting.START_LIMIT)
                await asyncio.wait_for(w, 15)
                for device in ("e2", "e1", "e2"):
                    at = self.mark(env)
                    await asyncio.wait_for(env.cycle(device, "timer", wait=OWN_WINDOW), 15)          # not held any more
                    self.assertNotIn("pa", env.deployer.starts, device)
                    self.assertEqual([e for e in env.hub.trace.events if e["n"] > at and e["ev"] == "schedule_wake_waiting"], [], device)
        S.run(go())


class AroundAStartTests(Base):
    def test_the_hub_has_just_been_restarted(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env, gated=())
                await env.cycle("e1", "timer", wait=6.0)
                self.rt.close_gate("pa")
                await env.restart()
                node = env.nodes["e1"] = env.nodes_old.pop("e1")
                node.client = None
                w = self.wake(env)
                await self.decided(env, 3)
                self.rt.open_gate("pa")
                self.assertDrew(env, await w)
        S.run(go())

    def test_the_app_is_being_updated(self):
        """The device wakes when the old version is gone and the new one has not begun: there is neither a process nor a Run, and the app is waited for."""
        async def go():
            left, real = asyncio.Event(), AppHost.stop

            async def stop(host):
                await real(host)
                await left.wait()
            async with self.env() as env:
                await self.scheduled(env, gated=())
                await env.cycle("e1", "timer", wait=6.0)
                self.pages(env, wake=WAKE, pa="woke:PA2")
                self.rt.close_gate("pa")
                with mock.patch.object(AppHost, "stop", stop):
                    update = asyncio.ensure_future(env.deploy("pa", ["e1"], wait=0))
                    await env.wait_for(lambda: env.events("app_exit", app="pa"))
                    w = self.wake(env)
                    await self.decided(env, 2)
                    left.set()
                    self.assertTrue((await update)["ok"])
                at = self.mark(env)
                await self.decided(env, 2, since=at)
                self.rt.open_gate("pa")
                self.assertDrew(env, await w, "PA2")
        S.run(go())

    def test_another_app_of_the_screen_answers_first(self):
        """The night page is up and answers at once (held back): that is no reason to stop waiting for the page of the hour."""
        async def go():
            async with self.env() as env:
                await self.scheduled(env)
                w = self.wake(env)
                await env.wait_for(lambda: env.events("schedule_held", app="pn"))
                await self.decided(env, 3)
                self.rt.open_gate("pa")
                self.assertDrew(env, await w)
        S.run(go())

    def test_the_page_does_not_start_and_the_next_one_takes_its_place(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env, day=("pa", "pn"))
                w = self.wake(env)
                await env.wait_for(lambda: env.events("schedule_held", app="pn"))
                await self.decided(env, 2)
                self.rt.die("pa")
                w = await w
                self.assertTrue(w["answered"], w)
                self.assertEqual(S.shows(env)[-1][1], "PN")
        S.run(go())

    def test_only_the_page_of_the_hour_is_waited_for(self):
        """The page of the night hangs in its start. The day page has answered: the device goes to sleep."""
        async def go():
            async with self.env() as env:
                await self.scheduled(env, gated=("pn",))
                self.assertDrew(env, await self.wake(env, wait=6.0))
                self.assertIn("pn", env.deployer.starts)
                self.assertEqual(env.events("schedule_wake_waiting", app="pn"), [])
        S.run(go())

    def test_the_device_drops_out_while_it_is_waited_for_and_wakes_again(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env)
                w = self.wake(env)
                await self.decided(env, 2)
                await env.nodes["e1"].client.close()                              # the link breaks; nobody has answered
                await env.wait_for(lambda: "e1" not in env.deployer._online())
                w.cancel()
                await asyncio.gather(w, return_exceptions=True)
                w = self.wake(env)
                await self.decided(env, 2)
                self.rt.open_gate("pa")
                self.assertDrew(env, await w)
        S.run(go())

    def test_what_is_left_of_the_grace_of_an_earlier_wake_does_not_count_in_this_one(self):
        """The device slept again before the grace was over. The look that was due then would come early in the next wake, and a slow app would have less than its grace."""
        async def go():
            async with self.env(grace=600.0) as env:                              # it does not run out here: the test looks at what is due
                await self.scheduled(env)
                due = env.deployer.sched._replay_timers
                await self.wake(env)
                boot, first = due["e1/screen"]
                self.assertFalse(first.cancelled())
                w = self.wake(env)
                await env.wait_for(lambda: "e1" in env.deployer._online())
                self.assertNotEqual(due["e1/screen"][0], boot)
                self.assertTrue(first.cancelled())
                self.assertGreater(due["e1/screen"][1].when(), first.when())
                await w
        S.run(go())

    def test_a_firmware_without_hold_gets_the_picture_within_its_own_window(self):
        async def go():
            async with self.env() as env:
                node = OldDevice(S.BOARD, "e1", TOKEN, deep=True)
                await self.scheduled(env, node=node)
                self.assertEqual([c["methods"] for c in env.deployer.data["nodes"]["e1"]["caps"] if c["kind"] == "node.sleep"], [["hint", "status"]])
                w = self.wake(env, wait=8.0)
                await self.decided(env, 3)
                self.rt.open_gate("pa")
                self.assertDrew(env, await w)
                self.assertEqual(env.events("schedule_error"), [])
        S.run(go())


class StartsTests(unittest.TestCase):
    def test_a_start_is_over_once_and_only_a_new_one_begins_the_clock_again(self):
        clock, told = FakeWall(0.0), []
        s = starting.Starts(clock, limit=10)
        s.listeners.append(lambda app, up: told.append((app, up)))
        s.over("a", True)
        self.assertEqual((told, "a" in s), ([], False))            # nothing had begun
        s.go_on("a")
        clock.advance(9)
        s.go_on("a")
        self.assertIn("a", s)
        clock.advance(1)
        self.assertNotIn("a", s)                                  # a second reason to start it is not a second start
        s.begin("a")
        self.assertIn("a", s)
        s.over("a", False)
        s.over("a", True)
        self.assertEqual((told, "a" in s), ([("a", False)], False))


class SettledTests(Base):
    """The other word with which the Hub sends a device to sleep: node.sleep.settled, "nothing more is coming". It is not true while an app of the device is still starting."""

    def test_nothing_more_is_coming_is_said_after_the_start_and_not_during_it(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env)
                HubSettle(env.hub, None, quiet_s=0.1, cap_s=30.0, poll_s=0.02, starting=env.deployer.starting_on)
                w = self.wake(env)
                await self.decided(env, 4)                                        # far beyond quiet_s
                self.assertEqual(env.events("settled"), [])
                self.rt.open_gate("pa")
                self.assertDrew(env, await w)
        S.run(go())

    def test_a_page_whose_turn_it_is_not_does_not_hold_it_back(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env, gated=("pn",))                          # by day pn draws nothing
                HubSettle(env.hub, None, quiet_s=0.1, cap_s=30.0, poll_s=0.02, starting=env.deployer.starting_on)
                w = asyncio.ensure_future(env.nodes["e1"].cycle("127.0.0.1", env.hub.port, "timer", 6.0, linger=5.0))
                await env.wait_for(lambda: env.events("settled"))
                self.assertIn("pn", env.deployer.starts)
                w.cancel()
                await asyncio.gather(w, return_exceptions=True)
        S.run(go())

    def test_a_start_that_failed_does_not_hold_it_back(self):
        async def go():
            async with self.env() as env:
                await self.scheduled(env, night=("pa",))
                HubSettle(env.hub, None, quiet_s=0.1, cap_s=30.0, poll_s=0.02, starting=env.deployer.starting_on)
                env.deployer.sched.stop()                                         # nobody answers for the app: what is left is `settled`
                w = self.wake(env, wait=8.0)
                await env.wait_for(lambda: "pa" in env.deployer.starts)
                self.rt.die("pa")
                await env.wait_for(lambda: env.events("settled"))
                self.assertEqual(env.deployer.data["deployments"]["pa"]["state"], "faulted")
                w.cancel()
                await asyncio.gather(w, return_exceptions=True)
        S.run(go())


if __name__ == "__main__":
    unittest.main()
