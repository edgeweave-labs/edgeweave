"""C2：把指定節點的感測值與按鍵送進 Home Assistant（HA）。純標準函式庫。

- 哪些節點由 ha.toml 的 [export] nodes 決定，不寫死任何節點名；節點什麼時候出現、重連都看 Hub 的目錄（會睡覺的節點醒來才連上也行）。
- sense.temperature／humidity／battery 的 value → POST /api/states/sensor.edgeweave_<節點>_<能力>（帶 unit_of_measurement、device_class、state_class、friendly_name）。
  同一個節點有兩個同種能力時，後面加上能力 id 區分。HA 重啟後 REST 寫入的實體會消失，直到節點下次回報（這是 HA 對 REST 狀態的規矩）。
- input.button 的事件 → POST /api/events/edgeweave_button，data：node（節點名）、key（能力 id）、label（板子標的鍵名，沒有就是 key）、event（down／up／click／long）。
  按鍵用「只在線」的訂閱：Hub 不會在訂閱時把最後一次舊事件補送過來，所以重啟匯出不會再放一次舊的按鍵。
- 送不出去（HA 掛了、憑證失效）：感測值每個實體只留最新一筆、之後重試（退避到 60 秒）；按鍵最多留 100 筆、超過 60 秒就丟（太晚的按鍵事件比沒有更糟）。
  訊息只有固定的白話與實體名，不含 HA 回的任何內容、不含憑證。
"""
import asyncio
import collections

from link import message as M
from hostnode import ha as H

SENSORS = {"sense.temperature": ("temperature", "°C", "temperature"),
           "sense.humidity": ("humidity", "%", "humidity"),
           "sense.battery": ("battery", "%", "battery")}
EVENT_MAX_AGE = 60.0
EVENT_QUEUE = 100
RETRY_BASE = 5.0
RETRY_MAX = 60.0


def fmt_value(v):
    return ("%.2f" % v).rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


class Exporter:
    def __init__(self, source, client, nodes, buttons=True, clock=None, log=None, retry_base=RETRY_BASE):
        self.source, self.client = source, client
        self.nodes, self.buttons = set(nodes), buttons
        self.clock = clock or source.clock
        self.log = log or (lambda s: None)
        self.retry_base = retry_base
        self.pending = {}                                    # entity_id -> (state, attributes)
        self.events = collections.deque(maxlen=EVENT_QUEUE)  # (收到的時間, data)
        self.sent_states = 0
        self.sent_events = 0
        self._subscribed = set()
        self._wake = asyncio.Event()
        self._dir = asyncio.Event()
        self._tasks = []

    def start(self):
        self._tasks = [asyncio.ensure_future(self._watch()), asyncio.ensure_future(self._post_loop())]

    def stop(self):
        """取消背景工作（同步）；回傳被取消的工作，要等它們結束的人（aclose）自己 await。"""
        tasks, self._tasks = self._tasks, []
        for t in tasks:
            t.cancel()
        if self.client is not None and getattr(self.client, "on_directory", None) is not None:
            self.client.on_directory = None
        return tasks

    async def aclose(self):
        for t in self.stop():
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    # ---- 目錄 → 訂閱

    async def _watch(self):
        try:
            await self.client.watch_directory()
        except (asyncio.TimeoutError, ConnectionError, OSError):
            self.log("ha-export: 拿不到 Hub 目錄")
            return
        self.client.on_directory = lambda d: self._dir.set()      # 只喚醒：不能在讀取迴圈裡 await 訂閱（ACK 就是它在收）
        while True:
            try:
                await self.sync()
            except asyncio.CancelledError:
                raise
            except (ConnectionError, OSError, asyncio.TimeoutError):
                self.log("ha-export: 訂閱失敗，下次目錄變動再試")
            await self._dir.wait()
            self._dir.clear()

    def plan(self, directory):
        """目錄 → [(node_id, topic, 種類, callback)]（純函式，只看目錄）。"""
        out = []
        for node in (directory or {}).get("nodes", []):
            name = node["name"]
            if name not in self.nodes:
                continue
            kinds = collections.Counter(c["kind"] for c in node["caps"])
            for cap in node["caps"]:
                kind = cap["kind"]
                if kind in SENSORS and "value" in cap["data"]:
                    out.append((node["node_id"], cap["data"]["value"], "sensor",
                                lambda v, n=name, c=cap, many=kinds[kind] > 1: self._on_sensor(n, c, many, v)))
                elif kind == "input.button" and self.buttons and "event" in cap["data"]:
                    out.append((node["node_id"], cap["data"]["event"], "button", lambda v, n=name, c=cap: self._on_button(n, c, v)))
        return out

    async def sync(self):
        for node_id, topic, what, cb in self.plan(self.client.directory):
            key = (node_id, topic)
            if key in self._subscribed:
                continue
            policy = M.QUEUE_LATEST if what == "sensor" else M.QUEUE_ONLINE_ONLY
            st = await self.client.subscribe(node_id, topic, cb, 0, policy)
            if st == M.ACK_ACCEPTED:
                self._subscribed.add(key)
            else:
                self.log("ha-export: Hub 不讓訂閱（%s）" % M.ACK_NAMES.get(st, st))

    # ---- 數據 → 待送

    def entity_id(self, node, cap, many):
        suffix = SENSORS[cap["kind"]][0]
        if many:
            suffix += "_" + H.slug(cap["id"])
        return "%s%s_%s" % (H.EXPORT_PREFIX, H.slug(node), suffix)

    def _on_sensor(self, node, cap, many, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return
        suffix, unit, dclass = SENSORS[cap["kind"]]
        attrs = {"unit_of_measurement": unit, "device_class": dclass, "state_class": "measurement",
                 "friendly_name": "EdgeWeave %s %s" % (node, suffix), "edgeweave_node": node}
        self.pending[self.entity_id(node, cap, many)] = (fmt_value(float(value)), attrs)
        self._wake.set()

    def _on_button(self, node, cap, event):
        if not isinstance(event, str):
            return
        label = (cap.get("spec") or {}).get("label")
        self.events.append((self.clock(), {"node": node, "key": cap["id"], "label": label if isinstance(label, str) and label else cap["id"],
                                          "event": event}))
        self._wake.set()

    # ---- 送出

    async def _post_loop(self):
        backoff = self.retry_base
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self.pending or self.events:
                failed = False
                for eid in list(self.pending):
                    item = self.pending[eid]
                    try:
                        await self.source.post_state(eid, *item)
                    except H.HaError as e:
                        self.log("ha-export: 寫入 %s 失敗（%s）" % (eid, e.code))
                        failed = True
                        break
                    except ValueError:
                        self.pending.pop(eid, None)
                        continue
                    if self.pending.get(eid) == item:
                        del self.pending[eid]
                    self.sent_states += 1
                while not failed and self.events:
                    ts, data = self.events[0]
                    if self.clock() - ts > EVENT_MAX_AGE:
                        self.events.popleft()
                        self.log("ha-export: 按鍵事件太舊，丟掉")
                        continue
                    try:
                        await self.source.post_event(H.EXPORT_EVENT, data)
                    except H.HaError as e:
                        self.log("ha-export: 送按鍵事件失敗（%s）" % e.code)
                        failed = True
                        break
                    self.events.popleft()
                    self.sent_events += 1
                if failed:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, RETRY_MAX)
                else:
                    backoff = self.retry_base
