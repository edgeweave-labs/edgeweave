"""「沒有更多東西要送」的標記（node.sleep.settled）：節點醒來連上之後，Hub 把排隊的東西送完，就明白告訴節點可以睡了。

為什麼有它：電池上的節點（Metalio）在待機時每隔一段時間醒來同步一次。以前它只能「醒著等一段固定時間（45 秒）」，
因為它不知道 Hub 還有沒有東西要推（通知、小工具快照、app 的資料、OTA）。有了這個標記，節點在宣告之後只要收到它、
而且沒有在途的工作，就可以馬上睡；固定時間只剩當上限（舊 Hub 不送標記時節點照上限收尾）。

判斷「沒有更多」（只看 Hub 自己知道的事，不猜 app 在想什麼）：
  1. 這個節點沒有 OTA 在推（FirmwareManager.busy）。OTA 推送期間不送、也不設上限：推完（或失敗）再算。
  2. Hub 沒有對它轉送中的呼叫（Hub.pending 裡 target 是它）。
  3. 裝在它上面的 app 沒有一個還在啟動（starting(節點名)，見 hub/starting.py）：啟動中的 app 還沒有任何呼叫，看起來和「沒有東西要送」一樣，其實它的畫面正要來。
     和 OTA 一樣不計上限：啟動一定會有結果（起來了、失敗、停掉），有了結果再從那一刻起算安靜期。
  4. 最近一次對它轉送呼叫、或它回覆完成，距今至少 quiet_s 秒（app 收到 woke 之後通常幾百毫秒內就會送 show；這段安靜期讓它來得及）。
超過 cap_s 秒還沒安靜下來（而且沒有 OTA）就放棄、不送標記：節點會用它自己的時間上限收尾，不會被一個「其實還有東西」的標記騙去睡。
只對宣告了 node.sleep.settled 的節點送（舊韌體的宣告裡沒有它）。送失敗（節點剛睡、逾時）只記 trace，不重試。
"""
import asyncio

QUIET_S = 2.0
CAP_S = 15.0
POLL_S = 0.25
RPC_TIMEOUT = 5.0


class HubSettle:
    def __init__(self, hub, firmware=None, quiet_s=QUIET_S, cap_s=CAP_S, poll_s=POLL_S, starting=None):
        from hub.firmware import _Caller
        self.hub = hub
        self.firmware = firmware                  # FirmwareManager（看 busy）；沒有 OTA 的 Hub 給 None
        self.starting = starting or (lambda name: False)      # Deployer.starting_on; a Hub without installed apps has none
        self.quiet_s, self.cap_s, self.poll_s = quiet_s, cap_s, poll_s
        self._caller = _Caller(hub, "hub-settle")
        hub.register_app(self._caller)
        hub.node_up_hooks.append(self._on_node_up)
        self._tasks = set()

    def _on_node_up(self, ep, manifest):
        decl = next((d for d in manifest.get("caps", []) if d.get("kind") == "node.sleep" and "settled" in d.get("methods", [])), None)
        if decl is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        t = loop.create_task(self._run(ep, decl["id"]))
        self._tasks.add(t)
        self.hub._tasks.add(t)                     # Hub.stop 會一併取消
        t.add_done_callback(self._tasks.discard)
        t.add_done_callback(self.hub._tasks.discard)

    async def idle(self):
        """等進行中的都做完（測試用）。"""
        while going := [t for t in self._tasks if not t.done()]:      # one that ended leaves the set a turn of the loop later
            await asyncio.gather(*going, return_exceptions=True)

    def _busy(self, node_id):
        if self.firmware is not None and node_id in self.firmware.busy:
            return True
        return any(p.target_id == node_id for p in self.hub.pending.values())

    async def _run(self, ep, cap_id):
        hub, nid = self.hub, ep.node_id
        t0 = hub.clock()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.cap_s
        while True:
            await asyncio.sleep(self.poll_s)
            rec = hub.registry.get(nid)
            if rec is None or rec.ep is not ep or not ep.online:
                return                              # 節點已經走了（或重連成新的連線，那一條有自己的任務）
            ota = self.firmware is not None and nid in self.firmware.busy
            if ota:
                deadline = loop.time() + self.cap_s   # OTA 推送期間不計上限
                continue
            if self.starting(ep.name):
                t0, deadline = hub.clock(), loop.time() + self.cap_s
                continue
            if any(p.target_id == nid for p in hub.pending.values()):
                quiet = False
            else:
                quiet = hub.clock() - max(t0, hub.rpc_last.get(nid, t0)) >= self.quiet_s
            if quiet:
                break
            if loop.time() >= deadline:
                hub.trace.emit("settle_gave_up", node_id=nid, name=ep.name, cap_s=self.cap_s)
                return
        try:
            await self._caller.call(nid, cap_id, "settled", {}, timeout=RPC_TIMEOUT)
            hub.trace.emit("settled", node_id=nid, name=ep.name)
        except Exception as e:  # noqa: BLE001 節點剛睡或逾時：只留證據，不重試
            hub.trace.emit("settle_failed", node_id=nid, name=ep.name, error=str(e)[:200])
