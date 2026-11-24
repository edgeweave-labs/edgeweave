# RpcRequest and its `app` field

A call goes in two steps, and the two envelopes are not the same.

| Step | Envelope | `app` |
|---|---|---|
| caller → Hub | `RpcRequest`: `id`, `to`, `cap`, `method`, `args`, and optionally `app` | allowed: a device's app names itself here |
| Hub → target node | built again by the Hub: `id` (the Hub's own), `to`, `cap`, `method`, `args` | never present |

`app` (`AppIdentity`: `id`, `version`, `contract_version`) exists for one reader, the Hub. It says which app on a device made the call, so the Hub can check the permission the owner gave
that app (`hub.bind`, `hub/devbind.py`) before it checks the permission of the node. Apps and tools that run on the Hub, and nodes calling nodes, send no `app`.

The Hub never copies `app` into the request it forwards (`_rpc_request` in `hub/hub.py` writes the five fields itself). A target node therefore sees the same five keys as before the field existed: a node
shipped earlier (E1002 firmware v0.1.3, the epd154g and lcd349 boards) needs no change, and the contract version did not change when `app` was added. As a second layer, `node_core` reads the keys of a
request it knows and skips the others, so a stray key would not stop it either. `tests/test_rpc_app_compat.py` holds both facts.

The strict part is the Hub's contract check on the first step: an unknown field there makes the Hub reject the request (the sender gets a rejected acknowledgement, no reply). So the direction that
matters is new device, old Hub: a device that sends `app` to a Hub that predates the field is rejected. Update the Hub before the devices.
