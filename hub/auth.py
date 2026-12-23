"""區網節點的認證：每個節點一把預先配好的金鑰，連線時做 HMAC-SHA256 的挑戰—回應，Hub 與節點互相驗證（docs/reference/auth.md）。

通過之前 Hub 不處理任何訊息：session 建立之後，第一則必須是 auth topic 的 AuthHello，其他一律 RESET: SECURITY_ERROR。
金鑰只存在記憶體，不進 log／trace；secrets 檔（預設 ~/.config/edgeweave/secrets.env，權限 0600；edgeweave.toml 的 secrets 可換）由 load_env 讀。
"""
import asyncio
import hashlib
import hmac
import os
import stat
from pathlib import Path

from contract import cbor
from hub import ids, msg
from link import message as M
from link import session, wire

LABEL_HUB = b"edgeweave-auth-v1:hub"
LABEL_NODE = b"edgeweave-auth-v1:node"
LABEL_ID = b"edgeweave-auth-v1:key-id"
NONCE_LEN = 16


def default_env():
    import plugins
    return plugins.secrets_file("secrets", "secrets.env")


WILDCARD_HOSTS = {"", "0.0.0.0", "::", "0:0:0:0:0:0:0:0", "*"}


class AuthError(msg.Worded, ConnectionError):
    pass


def proof(key, hub_side, node_id, hub_id, nonce_node, nonce_hub):
    """HMAC-SHA256(key, label ‖ node_id ‖ hub_id ‖ nonce_node ‖ nonce_hub)。兩個方向用不同的 label，所以一方的證明不能被拿去當另一方的。"""
    text = (LABEL_HUB if hub_side else LABEL_NODE) + node_id.to_bytes(8, "big") + hub_id.to_bytes(8, "big") \
        + bytes(nonce_node) + bytes(nonce_hub)
    return hmac.new(bytes(key), text, hashlib.sha256).digest()


def key_id(key):
    """A name for a key that does not give it away: which device this is, whatever it is called (hub/ownerdevices.py)."""
    return hmac.new(bytes(key), LABEL_ID, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- secrets 檔

def load_env(path=None, require_private=True):
    """讀 KEY=VALUE 的 env 檔（不執行它、不展開變數）。檔案不存在、權限太寬都明確報錯，並說明要放哪些欄位。"""
    p = Path(path) if path else default_env()
    if not p.exists():
        raise AuthError(msg.M("auth.no_file", path=p))
    mode = stat.S_IMODE(p.stat().st_mode)
    if require_private and mode & 0o077:
        raise AuthError(msg.M("auth.file_mode", path=p, mode="%o" % mode))
    env = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        env[k.strip()] = v
    return env


def parse_key(hexstr, what=None):
    what = what or msg.M("auth.key")
    try:
        k = bytes.fromhex(hexstr)
    except ValueError:
        raise AuthError(msg.M("auth.key_hex", what=what)) from None
    if len(k) < 16:
        raise AuthError(msg.M("auth.key_short", what=what))
    return k


def keys_from_env(env):
    """env → {節點名稱: 金鑰 bytes}。EDGEWEAVE_NODE_NAME＋EDGEWEAVE_NODE_KEY 是一個節點；
    EDGEWEAVE_NODE_KEYS＝名稱:金鑰,名稱:金鑰 可再加。"""
    keys = {}
    if env.get("EDGEWEAVE_NODE_KEY"):
        if not env.get("EDGEWEAVE_NODE_NAME"):
            raise AuthError(msg.M("auth.key_without_name"))
        keys[env["EDGEWEAVE_NODE_NAME"]] = parse_key(env["EDGEWEAVE_NODE_KEY"], "EDGEWEAVE_NODE_KEY")
    for item in filter(None, (x.strip() for x in env.get("EDGEWEAVE_NODE_KEYS", "").split(","))):
        if ":" not in item:
            raise AuthError(msg.M("auth.keys_format"))
        name, k = item.split(":", 1)
        keys[name.strip()] = parse_key(k.strip(), msg.M("auth.key_of", name=name))
    return keys


def check_listen(host, keys):
    """區網監聽的檢查：不可以聽在所有介面，而且一定要有金鑰（不能用明文 token）。"""
    if host in WILDCARD_HOSTS:
        raise ValueError(msg.M("auth.listen_all", host=repr(host)))
    if not keys:
        raise ValueError(msg.M("auth.listen_no_keys"))


class KeyTable:
    def __init__(self, keys):
        self.by_name = {n: bytes(k) for n, k in keys.items()}
        self.by_id = {ids.node_id_for(n): (n, bytes(k)) for n, k in keys.items()}
        if len(self.by_id) != len(self.by_name):
            raise ValueError(msg.M("auth.same_id"))


# ---------------------------------------------------------------- Hub 端

def _gave_up(exc, timeout_text):
    """認證途中收不到訊息的原因，照實寫進 trace：逾時才叫逾時。
    2026-11-19 真機：對方在 25 ms 內就 RESET，trace 卻寫「沒有在時限內完成認證」，九千多筆都誤導成逾時，真正的問題（節點一開 session 就被打斷）看不出來。"""
    if isinstance(exc, asyncio.TimeoutError):
        return timeout_text
    if isinstance(exc, session.LinkReset):
        return "認證途中對方送來 RESET：%s" % exc
    if isinstance(exc, session.LinkClosed):
        return "認證途中對方關掉了連線：%s" % exc
    return "認證途中收到格式錯誤的訊息：%s" % exc


async def hub_handshake(hub, sess, timeout):
    """session 剛建立、宣告之前呼叫。通過回傳（節點名稱, 它證明的那把金鑰）；不通過就 RESET: SECURITY_ERROR 並回傳 None。
    在通過之前不處理任何其他訊息（任何不是 AuthHello 的第一則訊息都直接拒絕）。"""
    async def deny(why):
        hub.trace.emit("link_rejected", node_id=sess.peer_node_id, reason=why)
        await sess.reset(wire.RESET_SECURITY_ERROR)
        return None

    T = hub.T

    async def recv():
        return M.decode(await asyncio.wait_for(sess.recv_message(), timeout))

    try:
        cmd = await recv()
    except (session.LinkReset, session.LinkClosed, asyncio.TimeoutError, M.MessageError) as e:
        hub.trace.emit("link_rejected", node_id=sess.peer_node_id, reason=_gave_up(e, "沒有在時限內完成認證"))
        await sess.close()
        return None
    if cmd["cmd"] != "PUBLISH" or cmd["topic"] != T["auth"]:
        return await deny("未認證就送訊息：第一則訊息不是認證")
    try:
        hello = hub.ck.check("AuthHello", cbor.loads(cmd["payload"]))
    except (cbor.CborError, ValueError):
        return await deny("認證訊息不合格式")
    nonce_n = hello["nonce"]
    entry = hub.keys.by_id.get(sess.peer_node_id)
    if entry is None or len(nonce_n) != NONCE_LEN:
        return await deny("沒有這個節點的金鑰，或 nonce 長度不對")
    name, key = entry
    await sess.send_message(M.encode_ack(cmd["message_id"], M.ACK_ACCEPTED))
    nonce_h = os.urandom(NONCE_LEN)
    chal = {"nonce": nonce_h, "proof": proof(key, True, sess.peer_node_id, hub.hub_id, nonce_n, nonce_h)}
    await sess.send_message(M.encode_deliver(1, hub.hub_id, T["auth"], cbor.dumps(chal)))
    while True:
        try:
            cmd = await recv()
        except (session.LinkReset, session.LinkClosed, asyncio.TimeoutError, M.MessageError) as e:
            hub.trace.emit("link_rejected", node_id=sess.peer_node_id, reason=_gave_up(e, "認證沒有完成"))
            await sess.close()
            return None
        if cmd["cmd"] == "ACK":                       # 對我們那則 DELIVER 的確認
            continue
        break
    if cmd["cmd"] != "PUBLISH" or cmd["topic"] != T["auth"]:
        return await deny("未認證就送訊息")
    try:
        resp = hub.ck.check("AuthResponse", cbor.loads(cmd["payload"]))
    except (cbor.CborError, ValueError):
        return await deny("認證回應不合格式")
    want = proof(key, False, sess.peer_node_id, hub.hub_id, nonce_n, nonce_h)
    if not hmac.compare_digest(want, resp["proof"]):
        return await deny("金鑰不符（或回應是重放的舊資料）")
    await sess.send_message(M.encode_ack(cmd["message_id"], M.ACK_ACCEPTED))
    hub.trace.emit("auth_ok", node_id=sess.peer_node_id, name=name)
    return name, key


# ---------------------------------------------------------------- 節點（Python）端

async def client_handshake(client, timeout=5.0):
    """Client.connect 在 session 建立之後、宣告之前呼叫。Hub 先要證明它知道金鑰，我們驗證通過才送自己的證明。"""
    sess, T = client.sess, client.T
    nonce_n = os.urandom(NONCE_LEN)
    mid = client._next()
    await sess.send_message(M.encode_publish(mid, T["auth"], cbor.dumps({"nonce": nonce_n})))
    got_ack, chal = False, None
    try:
        while not (got_ack and chal is not None):
            cmd = M.decode(await asyncio.wait_for(sess.recv_message(), timeout))
            if cmd["cmd"] == "ACK" and cmd["request_id"] == mid:
                if cmd["status"] != M.ACK_ACCEPTED:
                    raise AuthError(msg.M("auth.refused"))
                got_ack = True
            elif cmd["cmd"] == "DELIVER" and cmd["topic"] == T["auth"]:
                await sess.send_message(M.encode_ack(cmd["message_id"], M.ACK_ACCEPTED))
                chal = cbor.loads(cmd["payload"])
            else:
                raise AuthError(msg.M("auth.unexpected"))
    except (session.LinkReset, session.LinkClosed, asyncio.TimeoutError) as e:
        raise AuthError(msg.M("auth.failed", err=type(e).__name__)) from None
    want = proof(client.key, True, client.node_id, client.hub_id, nonce_n, chal["nonce"])
    if not hmac.compare_digest(want, chal["proof"]):
        await sess.reset(wire.RESET_SECURITY_ERROR)
        raise AuthError(msg.M("auth.wrong_hub"))
    mid = client._next()
    mine = proof(client.key, False, client.node_id, client.hub_id, nonce_n, chal["nonce"])
    await sess.send_message(M.encode_publish(mid, T["auth"], cbor.dumps({"proof": mine})))
    try:
        while True:
            cmd = M.decode(await asyncio.wait_for(sess.recv_message(), timeout))
            if cmd["cmd"] == "ACK" and cmd["request_id"] == mid:
                if cmd["status"] != M.ACK_ACCEPTED:
                    raise AuthError(msg.M("auth.proof_refused"))
                return
    except (session.LinkReset, session.LinkClosed, asyncio.TimeoutError) as e:
        raise AuthError(msg.M("auth.not_accepted", err=type(e).__name__)) from None
