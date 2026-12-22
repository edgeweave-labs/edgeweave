"""Adding a device, in the steps the user sees: choose a model, connect, check. One implementation for `weave device add` and for the
workbench's add-a-device guide (workbench/addview.py).

Connect, one of
  existing   the Hub already sees the device (it is "not added yet"): nothing is written to it;
  network    make the device's key (hub.devices.pair) and wait for it to connect over the network;
  usb        write the platform's firmware over a USB cable: build it with the device's key, back up the factory firmware, write.
             The writing is done by the existing `weave device build | backup | flash` (cli/device.py, `CliFlasher`); this module never
             calls esptool, and `run_usb` writes only after a backup was saved AND verified (the same rule `weave device flash` enforces);
  sim        (workbench only) a simulated device that lives in the workbench.
Check: show a test screen on the device and read it back, then wait for a button press. Only then the device is registered, which is
what makes it appear in "my devices".

Every refusal is an AddError with a stable `code` (catalog key dev.add.err.<code>) and parameters: each surface writes the sentence in its
own language, and every sentence says what happened and what to do next.
"""
import asyncio
import hashlib
import io
import json
import os
import subprocess
import tempfile
from pathlib import Path

import contract
import i18n
import plugins
from cli import testscreen
from plugins import offers
from scene.binding import lib

ROOT = Path(__file__).resolve().parent.parent
ENV_FIELDS = ("EDGEWEAVE_WIFI_SSID", "EDGEWEAVE_WIFI_PASSWORD", "EDGEWEAVE_HUB_HOST", "EDGEWEAVE_HUB_PORT", "EDGEWEAVE_NODE_NAME", "EDGEWEAVE_NODE_KEY")
PRESS = ("click", "down", "tap", "long")
USB_STEPS = ("build", "backup", "flash")


class AddError(Exception):
    def __init__(self, code, **params):
        super().__init__(code)
        self.code, self.params = code, params


def sentence(e, lang):
    key = "dev.add.err." + e.code
    return i18n.t(key if key in i18n.catalog("en") else "dev.add.err.other", lang, **e.params)


def _short(text, n=240):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


# ---------------------------------------------------------------- the Hub

class HubCalls:
    """The few Hub calls the steps need, over a hub.client.Client (the workbench's, or a command line tool's)."""

    def __init__(self, client):
        self.c = client

    async def call(self, cap, method, timeout=30.0, **args):
        from hub.client import RpcError
        try:
            return await self.c.rpc(self.c.hub_id, cap, method, args, timeout=timeout)
        except RpcError as e:
            if "no_such_capability" in str(e) or "no_such_method" in str(e):
                raise AddError("not_live") from None
            raise AddError("register_failed", detail=_short(e)) from None
        except (asyncio.TimeoutError, ConnectionError, OSError) as e:
            raise AddError("register_failed", detail=_short(e) or "timeout") from None

    async def listing(self):
        return await self.call("devices", "list")


def find_device(listing, ref):
    want = (ref or "").casefold()
    return next((d for d in listing["devices"] if d["name"].casefold() == want and "refused" not in d["why_not"]), None)      # a device the Hub never accepted cannot be added yet


# ---------------------------------------------------------------- model and board

def model_data(model_id):
    from contract import boardlib
    from plugins import library
    try:
        return library.find_model(model_id)[1]
    except boardlib.LibraryError:
        raise AddError("no_such_model", model=model_id) from None


def usb_support(model_id):
    """{supported, key}: the model has firmware in this platform (an entry of cli/device.py's BOARDS)."""
    from cli import device
    for key, info in device.BOARDS.items() if offers.offered("machine") else ():
        if info["board"] == model_id:
            return {"supported": True, "key": key}
    return {"supported": False, "key": None}


def check_model_matches(device, model_id):
    """A device that declared its board must be added with that model."""
    if device and device.get("board") and device["board"] != model_id:
        raise AddError("model_mismatch", board=device["board"], model=model_id)


# ---------------------------------------------------------------- network pairing

async def pair(hub, name):
    r = await hub.call("devices", "pair", node=name)
    if not r.get("ok"):
        raise AddError(r.get("code") or "register_failed", detail=r.get("message", ""), name=name)
    return r


async def unpair(hub, name):
    try:
        await hub.call("devices", "unpair", node=name)
    except AddError:
        pass


# ---------------------------------------------------------------- USB

class CliFlasher:
    """Writes firmware by running the existing commands `weave device build | backup | flash` and reading their --json answer.
    cli/device.py keeps its own rules (a verified backup first, the right board, plan unless --execute)."""

    def __init__(self, weave=None, runner=None):
        self.weave = str(weave or ROOT / "bin" / "weave")
        self.runner = runner or subprocess.run

    def _run(self, args, timeout):
        try:
            p = self.runner([self.weave, *args, "--json"], capture_output=True, text=True, timeout=timeout, cwd=str(ROOT))
        except (OSError, subprocess.SubprocessError) as e:
            return 2, {}, str(e)
        text = (p.stdout or "").strip()
        try:
            data = json.loads(text) if text.startswith("{") else {}
        except ValueError:
            data = {}
        return p.returncode, data, (p.stderr or text)

    @staticmethod
    def _why(data, raw):
        bits = [str(x) for x in (data.get("blocked_by") or data.get("errors") or [])] or [data.get("error") or ""]
        return _short("; ".join(b for b in bits if b) or raw)

    def plan(self, key, backup="<backup>"):
        """The plan of `weave device flash` (nothing runs): [step title...] and what blocks it right now."""
        rc, d, raw = self._run(["device", "flash", key, "--backup", backup], 120)
        return {"steps": [s["title"] for s in d.get("steps", [])], "blocked_by": d.get("blocked_by", [])}

    def build(self, key, env_path):
        rc, d, raw = self._run(["device", "build", key, "--env", str(env_path)], 2400)
        if rc != 0 or not d.get("ok"):
            raise AddError("build_failed", detail=self._why(d, raw))
        return d

    def backup(self, key, port=None, wait=120):
        args = ["device", "backup", key, "--execute", "--wait", str(wait)] + (["--port", port] if port else [])
        rc, d, raw = self._run(args, wait + 1800)
        path = d.get("backup")
        if rc != 0 or not d.get("ok") or not path or not Path(path).exists():
            raise AddError("backup_failed", detail=self._why(d, raw))
        return {"backup": path, "sha256": d.get("sha256")}

    def flash(self, key, backup, port=None, wait=120):
        args = ["device", "flash", key, "--backup", backup, "--execute", "--wait", str(wait)] + (["--port", port] if port else [])
        rc, d, raw = self._run(args, wait + 1800)
        if rc != 0 or not d.get("ok"):
            raise AddError("flash_failed", detail=self._why(d, raw), backup=backup)
        return d


def run_usb(flasher, key, env_path, port, emit):
    """build -> backup -> flash. The device is written only after the backup of its factory firmware was saved and verified;
    a failing step stops everything after it. Returns {backup}."""
    offers.need("machine")
    emit({"step": "build"})
    flasher.build(key, env_path)
    emit({"step": "backup"})
    b = flasher.backup(key, port)
    if not b.get("backup"):
        raise AddError("backup_failed", detail="no backup file")
    emit({"step": "backup_ok", "path": b["backup"]})
    emit({"step": "flash"})
    flasher.flash(key, b["backup"], port)
    emit({"step": "flash_ok"})
    return {"backup": b["backup"]}


def env_text(name, key_hex, ssid, password, host, port):
    """The secrets file `weave device build` reads (docs/reference/auth.md): Wi-Fi, the Hub's address, the device's id and key."""
    vals = dict(zip(ENV_FIELDS, (ssid, password, host, str(port), name, key_hex)))
    for k, v in vals.items():
        if "\n" in v or "\r" in v or not v:
            raise AddError("bad_request")
    return "# made by weave device add; contains a Wi-Fi password and a key: keep it private\n" + "".join("%s=%s\n" % (k, v) for k, v in vals.items())


def write_env(name, text, folder=None):
    """<secrets folder>/edgeweave-<name>.env, mode 0600, replaced atomically. Returns the path."""
    folder = Path(folder) if folder else plugins.secrets_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("edgeweave-%s.env" % name)
    fd, tmp = tempfile.mkstemp(prefix=".env-", dir=str(folder))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


async def prepare_usb(hub, model_id, name, ssid, password, folder=None):
    """Before anything is written: the model has firmware, the Wi-Fi is given, the device's key is made and put in its secrets file.
    Returns {key (the board key of cli/device.py), env (path), pair (the Hub's answer)}. A failure leaves no key behind."""
    sup = usb_support(model_id)
    if not sup["supported"]:
        raise AddError("usb_unsupported", model=model_id)
    if not ssid or not password:
        raise AddError("no_wifi")
    r = await pair(hub, name)
    try:
        if not r.get("listening"):
            raise AddError("no_lan")
        path = write_env(name, env_text(name, r["key"], ssid, password, r["hub_host"], r["hub_port"]), folder)
    except BaseException:
        await unpair(hub, name)
        raise
    return {"key": sup["key"], "env": str(path), "pair": r}


# ---------------------------------------------------------------- check

async def wait_for_node(client, node, seconds, poll=0.25):
    end = asyncio.get_running_loop().time() + seconds
    while True:
        n = client.find_node(node)
        if n is not None:
            return n
        if asyncio.get_running_loop().time() >= end:
            raise AddError("not_online", seconds=int(seconds))
        await asyncio.sleep(poll)


SETTLE_SECONDS = 0.5


async def wait_press(client, n, caps, seconds, ready=None):
    """Subscribe to the events of the given button (or touch) capabilities of a device and wait for the first NEW press. Returns the capability id.
    `ready()` is called once the program is listening (that is when the person is asked to press). The Hub hands a new subscriber the latest event it kept, which may be a press from long ago: what arrives while subscribing is dropped."""
    loop = asyncio.get_running_loop()
    box = {"fut": loop.create_future()}
    subs = []

    def make(cap_id):
        def cb(ev):
            kind = ev.get("kind") if isinstance(ev, dict) else ev
            if kind in PRESS and not box["fut"].done():
                box["fut"].set_result(cap_id)
        return cb
    try:
        for c in caps:
            topic = (c.get("data") or {}).get("event")
            if topic is not None:
                await client.subscribe(n["node_id"], topic, make(c["id"]))
                subs.append((n["node_id"], topic))
        await asyncio.sleep(SETTLE_SECONDS)
        box["fut"] = loop.create_future()                   # an old press that was replayed to us does not count
        if ready:
            ready()
        return await asyncio.wait_for(box["fut"], seconds)
    except asyncio.TimeoutError:
        raise AddError("no_button", seconds=int(seconds)) from None
    finally:
        for k in subs:
            client._subs.pop(k, None)


def runs_own_apps(caps):
    """The device has a system layer of its own (it declares `sys.install`: it keeps and runs apps itself). Its screen belongs to the app in front of it: a picture
    from the Hub is accepted (`ok`), kept, and drawn when someone opens it on the device; keys and touches reach the Hub only while it is open."""
    return any(c["kind"] == "sys.install" for c in caps)


async def mark_stays(client, n, debug, read, scene):
    """Debug Mode is on and the firmware is older than snapshot's `scene` argument: what was read back as the scene is what the screen shows, mark and all, so no comparison can succeed until Debug Mode is off."""
    from hub.client import RpcError
    try:
        st = await client.rpc(n["node_id"], debug["id"], "status", {}, timeout=10.0)
    except (RpcError, asyncio.TimeoutError, ConnectionError):
        return False
    return bool(st.get("enabled")) and (await read(scene=False))[1] == scene


OPEN_POLL_SECONDS = 2.0                 # how often the screen is read while a person is asked to open the picture (nothing tells the Hub that it was opened)


async def check_device(client, node, emit, online_s=120.0, show_s=90.0, button_s=120.0, expect_board=None):
    """Prove the device answers. Steps (each an event {"step": ...}): online, online_ok, show, show_ok, press, press_ok, done; skip_screen and
    skip_button when the board has neither; open between show and show_ok on a device whose screen belongs to its own apps (runs_own_apps) and has another
    page in front: the person opens the picture there, within button_s. Returns {node, boot_id, screen: {cap, width, height, sha256, png} | None, button: {cap} | None}.
    The screen is checked the way the platform checks a drawing: what the device reports back must match its own sha256, come from this
    device and this boot, and equal what the same renderer draws for the test scene. A screen that draws only images gets the test screen drawn on the host
    and sent as an image element (hub/hostrender.py); a screen without snapshot is not read back (screen.read_back is false): the press proves it."""
    from hub.client import RpcError
    from cli import imaging
    from hub import hostrender
    emit({"step": "online"})
    n = await wait_for_node(client, node, online_s)
    if expect_board and n.get("board") and n["board"] != expect_board:
        raise AddError("model_mismatch", board=n["board"], model=expect_board)
    emit({"step": "online_ok", "name": node})
    out = {"node": node, "boot_id": n["boot_id"], "screen": None, "button": None}
    screens = [c for c in n["caps"] if c["kind"] == "display.scene"]
    presses = [c for c in n["caps"] if c["kind"] in ("input.button", "input.touch")]
    own_screen = runs_own_apps(n["caps"])
    if screens:
        cap = screens[0]
        emit({"step": "show"})
        cdef = contract.load()["capabilities"]["display.scene"]
        try:
            spec = contract.checker().fields(cdef["spec"], cap["spec"], "spec")
        except ValueError as e:
            raise AddError("screen_rejected", detail=_short(e)) from None
        host = hostrender.image_only(spec)                 # a screen that draws only images: the host draws the test screen (hub/hostrender.py)
        scene = testscreen.build(hostrender.render_spec(spec) if host else spec, node, frame=not host)
        if scene is None:
            raise AddError("screen_rejected", detail="the screen is too small for the test screen")
        sent, want = scene, None
        if host:
            try:
                sent, want = hostrender.to_images(spec, scene)
            except hostrender.HostRenderError as e:
                raise AddError("screen_rejected", detail=_short("%s %s" % (e.code, e.params))) from None
        try:
            r = await client.rpc(n["node_id"], cap["id"], "show", {"scene": sent}, timeout=show_s)
        except RpcError as e:
            raise AddError("screen_rejected", detail=_short(e)) from None
        except (asyncio.TimeoutError, ConnectionError):
            raise AddError("screen_unreadable") from None
        if not r.get("ok"):
            raise AddError("screen_rejected", detail=_short(r.get("error")))
        if want is None:
            res, fb = lib().render(spec, scene)
            if not res.ok:
                raise AddError("screen_rejected", detail=_short(res.message))
            want = bytes(fb)
        if "snapshot" not in (cap.get("methods") or []):
            # Nothing to read back (the AI Passport recovery node): the device accepted the screen, and the press below proves a person sees it.
            buf = io.BytesIO()
            imaging.to_image(spec["width"], spec["height"], spec["palette"], want).save(buf, "PNG")
            out["screen"] = {"cap": cap["id"], "width": spec["width"], "height": spec["height"], "sha256": hashlib.sha256(want).hexdigest(),
                             "png": buf.getvalue(), "read_back": False}
            emit({"step": "show_ok", "read_back": False})
        else:
            # A device with Debug Mode puts a mark on every picture while it is on. The scene is read back without it: every pixel is compared, none is left out.
            debug = next((c for c in n["caps"] if c["kind"] == "sys.debug" and "status" in (c.get("methods") or [])), None)

            async def read(scene=debug is not None):
                try:
                    s = await client.rpc(n["node_id"], cap["id"], "snapshot", {"scene": True} if scene else {}, timeout=show_s)
                except (RpcError, asyncio.TimeoutError, ConnectionError):
                    raise AddError("screen_unreadable") from None
                pixels = bytes(s["pixels"])
                if hashlib.sha256(pixels).hexdigest() != s["sha256"] or s["node_id"] != n["node_id"] or s["boot_id"] != n["boot_id"]:
                    raise AddError("screen_unreadable")
                return s, pixels
            s, pixels = await read()
            if want != pixels and debug is not None and await mark_stays(client, n, debug, read, pixels):
                raise AddError("screen_debug_mark")
            if want != pixels and own_screen:
                emit({"step": "open"})
                loop = asyncio.get_running_loop()
                end = loop.time() + button_s
                while want != pixels:
                    if loop.time() >= end:
                        raise AddError("screen_not_opened", seconds=int(button_s))
                    await asyncio.sleep(OPEN_POLL_SECONDS)
                    s, pixels = await read()
            if want != pixels:
                raise AddError("screen_mismatch")
            buf = io.BytesIO()
            imaging.to_image(s["width"], s["height"], s["palette"], pixels).save(buf, "PNG")
            out["screen"] = {"cap": cap["id"], "width": s["width"], "height": s["height"], "sha256": s["sha256"], "png": buf.getvalue(), "read_back": True}
            emit({"step": "show_ok"})
    else:
        emit({"step": "skip_screen"})
    if presses:
        press = {"step": "press"}
        if own_screen and screens and any(c["kind"] == "input.touch" for c in presses):
            press["touch"] = True                          # one of its keys leaves the picture (home) and never reaches the Hub: ask for a tap on it
        out["button"] = {"cap": await wait_press(client, n, presses, button_s, ready=lambda: emit(press))}
        emit({"step": "press_ok"})
    else:
        emit({"step": "skip_button"})
    emit({"step": "done", "name": node})
    return out


# ---------------------------------------------------------------- the end: my devices

async def finish(hub, node, label=None):
    """Register the device (it becomes one of my devices) and give it its name. A simulated device is added already: only the name is set.
    Returns the device as hub.devices lists it."""
    listing = await hub.listing()
    d = find_device(listing, node)
    if d is None:
        raise AddError("no_such_device", name=node)
    if not d["added"]:
        r = await hub.call("deploy", "register_node", node=node, kind="device")
        if not r.get("ok"):
            raise AddError("register_failed", detail=_short(r.get("message")))
    if label and label != node:
        r = await hub.call("devices", "rename", node=node, name=label)
        if not r.get("ok"):
            raise AddError("label_taken", label=label, name=node)
    return find_device(await hub.listing(), node)


# ---------------------------------------------------------------- the command line: weave device add

def _t(key, **kw):
    return i18n.t(key, i18n.cli_lang(), **kw)


def progress_text(ev, lang):
    """One progress event -> a sentence (the same words in the workbench)."""
    step = ev["step"]
    keys = {"pair": "dev.add.progress.pair", "build": "dev.add.progress.build", "backup": "dev.add.progress.backup", "backup_ok": "dev.add.progress.backup_ok",
            "flash": "dev.add.progress.flash", "flash_ok": "dev.add.progress.flash_ok", "online": "dev.add.check.online", "online_ok": "dev.add.check.online_ok",
            "show": "dev.add.check.show", "open": "dev.add.check.open", "show_ok": "dev.add.check.show_ok", "press": "dev.add.check.press", "press_ok": "dev.add.check.press_ok",
            "skip_screen": "dev.add.check.skip_screen", "skip_button": "dev.add.check.skip_button", "done": "dev.add.check.done"}
    if step == "show_ok" and ev.get("read_back") is False:
        return i18n.t("dev.add.check.show_sent", lang)
    if step == "press" and ev.get("touch"):
        return i18n.t("dev.add.check.press_touch", lang)
    return i18n.t(keys[step], lang, **{k: v for k, v in ev.items() if k not in ("step", "read_back")}) if step in keys else step


def plan_lines(lang=None):
    """The three steps of a USB write, in words."""
    return [i18n.t("dev.add.usb.plan." + s, lang or i18n.cli_lang()) for s in USB_STEPS]


async def cli_add(a, rep, connect, flasher=None, out_dir=None):
    """`weave device add`. `connect` is an async function returning a hub.client.Client; the report (cli/report.py) takes the lines."""
    lang = i18n.cli_lang()
    modes = [m for m in ("existing", "pair", "usb") if getattr(a, m, None)]
    if len(modes) != 1:
        rep.fail(_t("dev.cli.add.need_mode"))
        return rep.finish()
    mode = modes[0]
    wait = float(a.wait)
    c = await connect()
    hub = HubCalls(c)
    paired = None
    try:
        rep.say(_t("dev.cli.add.step", n=1, title=i18n.t("dev.add.step1", lang)))
        data = model_data(a.model)
        rep.say(_t("dev.cli.add.model_line", model=data.get("name", a.model)))
        rep.say(_t("dev.cli.add.step", n=2, title=i18n.t("dev.add.step2", lang)))
        node = a.existing if mode == "existing" else a.id
        if not node:
            raise AddError("bad_request")
        if mode == "existing":
            d = find_device(await hub.listing(), node)
            if d is None:
                raise AddError("no_such_device", name=node)
            check_model_matches(d, a.model)
        elif mode == "pair":
            paired = await pair(hub, node)
            rep.say(_t("dev.cli.add.pair_made", name=node))
            hub_addr = "%s:%s" % (paired["hub_host"], paired["hub_port"]) if paired.get("listening") else "-"
            for k, v in (("id", node), ("key", paired["key"]), (i18n.t("dev.add.pair.hub", lang), hub_addr)):
                rep.say(_t("dev.cli.add.pair_line", k=k, v=v))
            rep.say(_t("dev.cli.add.pair_note"))
            if not paired.get("listening"):
                rep.say(i18n.t("dev.add.err.no_lan", lang))
        else:
            sup = usb_support(a.model)
            if not sup["supported"]:
                raise AddError("usb_unsupported", model=a.model)
            if not a.execute:                                  # a plan changes nothing: no key, no file, no cable
                rep.say(_t("dev.cli.add.plan"))
                for i, line in enumerate(plan_lines(), 1):
                    rep.say(_t("dev.cli.add.plan_step", n=i, text=line))
                rep.data.update(mode="usb", executed=False, board=sup["key"])
                return rep.finish()
            password = os.environ.get(a.wifi_password_env or "")
            if not a.wifi_password_env or password is None:
                rep.fail(_t("dev.cli.add.need_wifi_env", var=a.wifi_password_env or "--wifi-password-env"))
                return rep.finish()
            prep = await prepare_usb(hub, a.model, node, a.wifi_ssid, password)
            paired = prep["pair"]
            flasher = flasher or CliFlasher()
            await asyncio.to_thread(run_usb, flasher, prep["key"], prep["env"], a.port, lambda ev: rep.say(_t("dev.cli.add.progress", text=progress_text(ev, lang))))
        if not a.no_check:
            rep.say(_t("dev.cli.add.step", n=3, title=i18n.t("dev.add.step3", lang)))
            rep.say(_t("dev.cli.add.waiting", name=node, seconds=int(wait)))
            res = await check_device(c, node, lambda ev: rep.say(_t("dev.cli.add.progress", text=progress_text(ev, lang))), online_s=wait, button_s=wait,
                                     expect_board=a.model)
            if res["screen"]:
                folder = Path(out_dir) if out_dir else ROOT / "out"
                folder.mkdir(parents=True, exist_ok=True)
                png = folder / ("add-%s-test-screen.png" % node)
                png.write_bytes(res["screen"]["png"])
                rep.say(_t("dev.cli.add.shot" if res["screen"].get("read_back", True) else "dev.cli.add.shot_host", path=png))
                rep.data["screen"] = {k: v for k, v in res["screen"].items() if k != "png"} | {"png": str(png)}
        dev = await finish(hub, node, a.label)
        rep.say(_t("dev.cli.add.added", name=node))
        rep.data.update(mode=mode, device=dev, model=a.model)
    except AddError as e:
        rep.fail(_t("dev.cli.add.error", message=sentence(e, lang)))
        rep.fail(_t("dev.cli.add.not_added", name=a.existing or a.id or ""))
        rep.data["code"] = e.code
        if paired is not None and e.code in ("not_online", "no_button", "screen_rejected", "screen_unreadable", "screen_mismatch", "screen_not_opened", "screen_debug_mark"):
            rep.data["paired"] = True               # the key stays: the user can check again after fixing the cause
    finally:
        await c.close()
    return rep.finish()
