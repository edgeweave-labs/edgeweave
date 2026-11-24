"""Message profile 的 broker 語義（PROTOCOL.md §11）：訂閱、lease、queue policy、信箱。

純邏輯、同步、時間由呼叫者給，所以可以決定性地測試。真正送出訊息的是 hub.py。

語義（含我們補的幾個文件沒寫的細節，見 docs/reference/stream-binding.md §6）：
- 訂閱是精確的 (subscriber, source, topic)；重複訂閱會取代舊的。
- lease 0：link 結束就失效；非零：從訂閱當下起最多保留 lease 秒（重訂閱會重新計時）。
- ONLINE_ONLY 不留離線訊息；LATEST 每個訂閱只留最新一筆；FIFO_BOUNDED 最多留 capacity 筆，
  滿了就回 NO_CAPACITY，不丟舊的也不靜默丟新的。
- LATEST／FIFO 的訊息在收到 ACK 之前一直留在信箱，所以連線中斷後重連會重送（至少一次）。
- 另外 broker 對每個 (source, topic) 記住最後一筆發布；新的 LATEST 訂閱立刻收到它。
  （目錄與感測值要這樣，新來的 app 才不用等下一次變動。）
"""
from link import message as M

DEFAULT_FIFO_CAPACITY = 16
MAX_SUBS_PER_SUBSCRIBER = 256


class Item:
    __slots__ = ("seq", "payload")

    def __init__(self, seq, payload):
        self.seq, self.payload = seq, payload


class Sub:
    def __init__(self, subscriber, source, topic, policy, expires):
        self.subscriber, self.source, self.topic = subscriber, source, topic
        self.policy, self.expires = policy, expires
        self.mailbox = []

    @property
    def key(self):
        return (self.subscriber, self.source, self.topic)


class Broker:
    def __init__(self, fifo_capacity=DEFAULT_FIFO_CAPACITY):
        self.fifo_capacity = fifo_capacity
        self.subs = {}            # (subscriber, source, topic) -> Sub
        self.retained = {}        # (source, topic) -> payload
        self._seq = 0

    # ------------------------------------------------------------ 訂閱

    def subscribe(self, subscriber, source, topic, lease_seconds, policy, now):
        """回傳 (ack_status, 要立刻交付的 [Item])。"""
        key = (subscriber, source, topic)
        if key not in self.subs and sum(1 for k in self.subs if k[0] == subscriber) >= MAX_SUBS_PER_SUBSCRIBER:
            return M.ACK_NO_CAPACITY, []
        expires = None if lease_seconds == 0 else now + lease_seconds
        sub = Sub(subscriber, source, topic, policy, expires)
        self.subs[key] = sub
        first = []
        if policy == M.QUEUE_LATEST and (source, topic) in self.retained:
            item = self._item(self.retained[(source, topic)])
            sub.mailbox.append(item)
            first.append(item)
        return M.ACK_ACCEPTED, first

    def unsubscribe(self, subscriber, source, topic):
        return self.subs.pop((subscriber, source, topic), None) is not None

    def expire(self, now):
        dead = [k for k, s in self.subs.items() if s.expires is not None and s.expires <= now]
        for k in dead:
            del self.subs[k]
        return dead

    def link_down(self, subscriber):
        """lease 0 的訂閱隨 link 結束消失；其餘保留（信箱照舊，等重連）。"""
        for k in [k for k, s in self.subs.items() if k[0] == subscriber and s.expires is None]:
            del self.subs[k]

    def pending(self, subscriber, now):
        """重連時要補送的：[(sub, item)]（先清掉過期的）。"""
        self.expire(now)
        return [(s, it) for k, s in sorted(self.subs.items()) if k[0] == subscriber for it in s.mailbox]

    def ack(self, sub_key, seq):
        s = self.subs.get(sub_key)
        if s is not None:
            s.mailbox = [it for it in s.mailbox if it.seq != seq]

    # ------------------------------------------------------------ 發布

    def _item(self, payload):
        self._seq += 1
        return Item(self._seq, payload)

    def publish(self, source, topic, payload, now, is_online):
        """回傳 (ack_status, [(sub, item, 要不要現在送)])。
        is_online(subscriber) -> bool。ONLINE_ONLY 且對方不在線就直接略過。"""
        self.expire(now)
        self.retained[(source, topic)] = payload
        status = M.ACK_ACCEPTED
        out = []
        for key in sorted(k for k in self.subs if k[1] == source and k[2] == topic):
            s = self.subs[key]
            online = is_online(s.subscriber)
            item = self._item(payload)
            if s.policy == M.QUEUE_ONLINE_ONLY:
                if online:
                    out.append((s, item, True))
                continue
            if s.policy == M.QUEUE_LATEST:
                s.mailbox = [item]
            else:  # FIFO_BOUNDED
                if len(s.mailbox) >= self.fifo_capacity:
                    status = M.ACK_NO_CAPACITY
                    continue
                s.mailbox.append(item)
            out.append((s, item, online))
        return status, out
