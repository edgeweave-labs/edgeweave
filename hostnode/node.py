"""A service node: a program on this computer that offers capabilities to the Hub (text pictures, Home Assistant, photos, the computer's state and actions, a
plugin's own), as a board description with chip = "host" declares them. It connects over real TCP and BorrowLink, like a device.

    weave service host-services
"""
import asyncio
import os
import time

import contract
from contract import cbor
from hostnode import clock as clock_mod
from hostnode import ha as ha_mod
from hostnode import hostactions as hostactions_mod
from hostnode import hoststatus as hoststatus_mod
from hostnode import photos as photos_mod
from hostnode.logring import LogRing
from hostnode.raster import RasterError, RasterText
from hub.client import Client, RpcError
from plugins import registry
from plugins.library import load_board
from plugins.provider import Provider


class RasterTextProvider(Provider):
    def __init__(self, *a):
        super().__init__(*a)
        self.r = self.node.raster

    def m_render(self, args):
        try:
            return self.r.render(args["text"], args["px"], args["max_width"])
        except RasterError as e:
            raise RpcError(str(e)) from None


class PhotoLibraryProvider(Provider):
    """photo.library：核心在 hostnode/photos.py（本機資料夾隨機不重複，或 web 來源 hostnode/photoweb_source.py；轉成螢幕的 image 元素）。"""

    async def m_next(self, args):       # 轉圖要幾百毫秒：放到執行緒裡，不卡住節點的事件迴圈
        return await asyncio.to_thread(self.node.photo_library().next, args["width"], args["height"], args["palette"],
                                       args.get("panel_rgb"), args.get("fit") or "cover", args.get("dither") or "photo",
                                       args.get("source") or "local", args.get("query") or "")


class HostActions(Provider):
    """host.actions：核心在 hostnode/hostactions.py（設定檔定義的動作目錄、不經 shell 執行、狀態快取）。"""

    @staticmethod
    def spec_defaults(node):
        return {"refresh_seconds": node.host_actions().refresh_seconds}

    async def m_list(self, args):
        cat = self.node.host_actions()
        if cat.error:
            raise RpcError("bad_config: %s" % cat.error)
        return await cat.list()

    async def m_run(self, args):
        return await self.node.host_actions().run(args["id"])


class HaEntity(Provider):
    """ha.entity（唯讀）：核心在 hostnode/ha.py（Home Assistant 的 REST／WebSocket、讀取範圍、不外洩憑證）。get／subscribe／forecast 與變化的發布；
    C2（節點的感測值與按鍵送進 HA）由節點上線時 start_export 起，不是這個能力的方法。"""

    @staticmethod
    def spec_defaults(node):
        return node.ha_source().spec_defaults("ha.entity")

    async def m_get(self, args):
        return await _ha_guard(self.node.ha_source().get(args["entity_ids"]))

    async def m_subscribe(self, args):
        return await _ha_guard(self.node.ha_source().subscribe(args["entity_ids"]))

    async def m_forecast(self, args):
        return await _ha_guard(self.node.ha_source().forecast(args["entity_id"], args.get("type")))


class HaControl(Provider):
    """ha.control（control）：呼叫 HA 服務。白名單、domain 與 data 的檢查都在 hostnode/ha.py，這裡只轉。"""

    @staticmethod
    def spec_defaults(node):
        return node.ha_source().spec_defaults("ha.control")

    async def m_call(self, args):
        return await _ha_guard(self.node.ha_source().call(args["domain"], args["service"], args["entity_id"], args.get("data")))


async def _ha_guard(coro):
    try:
        return await coro
    except ha_mod.HaRpc as e:
        raise RpcError(str(e)) from None


class HostStatus(Provider):
    """host.status：核心在 hostnode/hoststatus.py（讀 /proc 與 hwmon，讀不到的欄位省略）。"""

    async def m_read(self, args):
        out = await self.node.host_status().read()
        if any(k not in out for k in hoststatus_mod.REQUIRED):
            raise RpcError("unavailable: 讀不到主機的 CPU 或記憶體狀態")
        return out


LOG_TAIL_MAX_LINES = 40         # 和韌體（node_core）同一組上限


class SysLog(Provider):
    """sys.log：節點自己的 RAM 環形緩衝（規則同 Molt 的 deps/molt/src/logring.c）。節點事件由 HostNode.log() 寫進去。"""

    def m_tail(self, args):
        n = max(1, min(int(args["lines"]), LOG_TAIL_MAX_LINES))
        r = self.node.logring.read(int(args["after"]), n, epoch=int(args["epoch"]))
        return {"lines": [{"seq": s, "text": t} for s, t in r["lines"]], "epoch": r["epoch"], "next": r["next"], "dropped": r["dropped"],
                "more": r["more"], "reset": r["reset"]}


class SysClock(Provider):
    """sys.clock：主機的時間，欄位換算在 hostnode/clock.py；app 的寫法和裝置端的 RTC／SNTP 時鐘一樣。"""

    def m_now(self, args):
        return clock_mod.host_now(self.node.wall)


PROVIDERS = {"raster.text": RasterTextProvider, "photo.library": PhotoLibraryProvider, "host.actions": HostActions, "ha.entity": HaEntity, "ha.control": HaControl,
             "host.status": HostStatus, "sys.log": SysLog, "sys.clock": SysClock}
for _kind, _cls in PROVIDERS.items():          # the platform uses the same registry a plugin does
    registry.register(_kind, _cls)


def system_layer_kinds():
    """The capability kinds only the device's system layer provides (the SDK's firmware/ew_system/CAPGATE.toml): a board profile declares them, the Hub never sees them."""
    import tomllib

    import sdk_path
    path = sdk_path.SDK_ROOT / "firmware" / "ew_system" / "CAPGATE.toml"
    if not path.is_file():
        return set()
    with open(path, "rb") as f:
        return set(tomllib.load(f).get("capability", {}))


class HostNode:
    def __init__(self, board, name=None, token="", raster=None, key=None, host_actions=None, host_status=None, wall=None, photos=None, ha=None, sources=None,
                 sandbox=False, options=None):
        """sources: {capability kind: source object} for the providers (tests put fakes here); a kind that is not given is made by the provider's make_source when needed.
        sandbox: answer from fixtures and never touch this computer.
        options: options of plugin providers (self.node.options.get(...)); the platform does not know the keys.
        host_actions (hostactions.Catalog), host_status, ha (ha.HaSource), photos (photos.PhotoLibrary), raster (raster.RasterText): given by tests; otherwise
        the real ones, made when they are needed. wall: UTC seconds for sys.clock. key: the HMAC key for the LAN listener (default: the token)."""
        registry.load_providers()                # plugins' providers (the platform's are registered at import)
        self.c = contract.load()
        self.ck = contract.checker()
        self.board = board if isinstance(board, dict) else load_board(board)          # a dict: a board description that is not in the library
        self.name = name or self.board["id"]
        self.token = token
        self.wall = wall or time.time
        self.raster = raster or RasterText()
        self._photos = photos
        self._host_actions = host_actions
        self._host_status = host_status
        self._ha = ha
        self.sources = dict(sources or {})
        self._own_sources = {}                  # made by make_source: closed by the node
        self.sandbox = bool(sandbox)
        self.options = dict(options or {})
        self.key = key
        self.providers = {}
        self.logring = LogRing(epoch=int.from_bytes(os.urandom(4), "big"))
        self.client = None
        self._build()

    def log(self, line):
        """寫一行進 sys.log 的緩衝。"""
        self.logring.write(line + "\n")

    def provider_class(self, kind):
        """The class that serves a capability kind on this node, or None. A kind of node with capabilities of its own (a device made from a board profile: its
        screen, its buttons, its sleep) answers for those itself. They belong to that class of node, so they are not in the platform's table, and two such
        classes can be loaded in one process."""
        return registry.get(kind)

    def source(self, kind):
        """The backing source of the provider for `kind` (injected, or built once by the provider class's make_source)."""
        if kind in self.sources:
            return self.sources[kind]
        if kind not in self._own_sources:
            cls = self.provider_class(kind)
            src = cls.make_source(self, self.sandbox) if cls is not None else None
            self._own_sources[kind] = src
        return self._own_sources[kind]

    def photo_library(self):
        if self._photos is None:
            self._photos = photos_mod.sandbox_library() if self.sandbox else photos_mod.PhotoLibrary()
        return self._photos

    def host_actions(self):
        if self._host_actions is None:
            builtins, extra, fixtures = {}, [], {}
            for prov in self.providers.values():     # providers may offer named status sources (and, in the sandbox, demo actions)
                fn = getattr(prov, "status_builtins", None)
                if fn:
                    builtins.update(fn())
                fn = getattr(prov, "sandbox_host_actions", None)
                if fn and self.sandbox:
                    got = fn()
                    extra += got.get("actions", [])
                    fixtures.update(got.get("fixtures", {}))
            if self.sandbox:
                self._host_actions = hostactions_mod.sandbox_catalog(extra_actions=extra, extra_fixtures=fixtures)
                self._host_actions.builtins = builtins
            else:
                self._host_actions = hostactions_mod.from_environment(builtins=builtins)
            self._ha_auto = True                    # made here (not injected): _build rebuilds it once every provider exists
        return self._host_actions

    def host_status(self):
        if self._host_status is None:
            self._host_status = hoststatus_mod.sandbox_source() if self.sandbox else hoststatus_mod.from_environment()
        return self._host_status

    def ha_source(self):
        if self._ha is None:
            self._ha = ha_mod.sandbox_source() if self.sandbox else ha_mod.from_environment(log=self.log)
        return self._ha

    def declarations(self):
        """The capabilities to announce, as the board description writes them."""
        return list(self.board["capability"])

    def prepare_spec(self, decl, spec):
        """What a kind of node changes in the declared spec before it is checked."""
        return spec

    def _build(self):
        topic = self.c["topics"]["data_first"]
        caps = []
        for d in self.declarations():
            kind = d["kind"]
            cdef, cls = self.c["capabilities"].get(kind), self.provider_class(kind)
            if cls is None:
                if kind in system_layer_kinds():
                    continue          # a kind of the device's own system layer (the board declares it for its firmware, SDK capability gating): it is not announced to the Hub
                raise ValueError("no provider for %s (board %s)" % (kind, self.board["id"]))
            if cdef is None:
                raise ValueError("the contract has no %s" % kind)
            if kind == "raster.text" and not self.raster.available():
                continue          # no font with Chinese glyphs: the capability is not announced
            raw_spec = self.prepare_spec(d, dict(d.get("spec", {})))
            hook = getattr(cls, "spec_defaults", None)
            if hook:
                raw_spec = {**hook(self), **raw_spec}
            spec = self.ck.fields(cdef["spec"], raw_spec, "%s.spec" % d["id"])
            prov = cls(self, d["id"], kind, spec)
            data = {}
            for dn in cdef["data"]:
                data[dn] = topic
                prov.topics[dn] = topic
                topic += 1
            self.providers[d["id"]] = prov
            caps.append({"id": d["id"], "kind": kind, "spec": spec, "data": data,
                         "methods": [m for m in cdef["methods"] if hasattr(prov, "m_" + m)]})
        self.caps = caps
        if getattr(self, "_ha_auto", False):        # host.actions' spec_defaults asked for the catalogue while providers were still being built
            self._host_actions = None               # drop it: the next use builds it again, now with every provider's status sources and sandbox actions

    async def connect(self, host, port):
        self.client = Client(self.name, self.board["id"], self.caps, self.token, key=self.key)
        self.client.rpc_handler = self._on_rpc
        await self.client.connect(host, port)
        self.log("connected to hub, boot %s" % self.client.boot_id)
        await self.start_providers()
        return self

    async def start_providers(self):
        for prov in self.providers.values():
            if isinstance(prov, HostActions) and not self.host_actions().error:
                self.host_actions().start()           # 動作的狀態也預熱一次
            elif isinstance(prov, HaEntity):
                src = self.ha_source()
                src.log = self.log
                src.on_change = lambda ent, p=prov: p.publish("changed", ent)      # 訂閱的實體變了就發
                src.start_export(self.client)                                      # ha.toml 有 [export] nodes 才會做事
            else:
                await prov.on_connect()               # 外掛的提供者（背景預熱、輪詢）

    async def close(self):
        for prov in self.providers.values():
            await prov.on_close()
        if self.client:
            await self.client.close()
        if self._host_actions is not None:
            await self._host_actions.close()
        for src in list(self._own_sources.values()):
            closer = getattr(src, "close", None)
            if closer is not None:
                await closer()
        if self._ha is not None:
            await self._ha.close()
        if self._photos is not None and hasattr(self._photos, "close"):
            self._photos.close()

    async def wait_closed(self):
        await self.client.closed.wait()

    # ---- RPC 進來

    def _on_rpc(self, source_id, req):
        prov = self.providers.get(req["cap"])
        fn = getattr(prov, "m_" + req["method"], None) if prov else None
        if fn is None:
            raise RpcError("no_such_method: %s.%s" % (req["cap"], req["method"]))
        return fn(req["args"])

    async def publish_data(self, cap_id, data_name, value):
        prov = self.providers[cap_id]
        topic = prov.topics[data_name]
        st = await self.client.publish(topic, cbor.dumps(value))
        if st != 0:
            raise RpcError("Hub 拒絕了數據：status=%d" % st)
