"""Every route of the workbench and what kind it is (plugins/offers.py). Only a process that holds something back looks here.

A new route goes into this table: without an entry it works on your own computer, but not in a program that embeds the workbench for other people, and
tests/test_offers.py fails. PLAIN is a route that reads or changes only what belongs to the Hub, the devices and the apps of this workbench. Whatever starts a program
on this computer, uses its hardware or calls an address that somebody types in is one of the KINDS.
"""
from plugins.offers import PLAIN

_APP = r"([a-z][a-z0-9_-]{0,31})"
_VIBE = r"/api/vibe/p/" + _APP

KIND = {
    ("GET", r"/i18n/([A-Za-z-]+)\.json"): PLAIN,
    ("GET", "/api/state"): PLAIN,
    ("GET", "/api/boards"): PLAIN,
    ("GET", "/api/timeline"): PLAIN,
    ("GET", r"/api/event/(\d+)"): PLAIN,
    ("GET", r"/api/node/([^/]+)"): PLAIN,
    ("GET", r"/api/app/([^/]+)"): PLAIN,
    ("GET", r"/api/screen/([^/]+)/([^/]+)\.png"): PLAIN,
    ("GET", r"/api/screen/([^/]+)/([^/]+)/(\d+)\.png"): PLAIN,
    ("GET", r"/api/rejected/(\d+)"): PLAIN,
    ("GET", r"/api/rejected/(\d+)\.png"): PLAIN,
    ("GET", "/api/events"): PLAIN,
    ("POST", "/api/inject"): PLAIN,
    ("POST", "/api/touch"): PLAIN,
    ("POST", "/api/sim/add"): PLAIN,                       # answers from made-up data, never from this computer (SimNode sandbox)
    ("POST", "/api/sim/remove"): PLAIN,
    ("POST", "/api/app"): PLAIN,
    ("POST", "/api/watch"): PLAIN,
    ("POST", "/api/design"): PLAIN,
    # apps on devices (deployview.py)
    ("GET", "/api/deploy/state"): PLAIN,
    ("GET", "/api/deploy/schedules"): PLAIN,
    ("GET", r"/api/deploy/app/([^/]+)"): PLAIN,
    ("GET", r"/api/deploy/evidence/([^/]+)/([^/]+)\.png"): PLAIN,
    ("POST", "/api/deploy/check"): PLAIN,
    ("POST", "/api/deploy/deploy"): PLAIN,
    ("POST", "/api/deploy/rollback"): PLAIN,
    ("POST", "/api/deploy/stop"): PLAIN,
    ("POST", "/api/deploy/retry"): PLAIN,
    ("POST", "/api/deploy/set_settings"): PLAIN,
    ("POST", "/api/deploy/remove"): PLAIN,
    # my devices (devicesview.py)
    ("GET", "/api/devices"): PLAIN,
    ("POST", "/api/device/rename"): PLAIN,
    ("POST", "/api/device/remove"): PLAIN,
    ("POST", "/api/device/restore"): PLAIN,
    ("POST", "/api/device/debug"): PLAIN,
    ("GET", "/api/device/debug-log"): PLAIN,
    # devices with a launcher (launcherview.py): the Hub calls the address in the request
    ("GET", "/api/launcher/apps"): "lan",
    ("POST", "/api/launcher/install"): "lan",
    ("POST", "/api/launcher/switch"): "lan",
    ("POST", "/api/launcher/remove"): "lan",
    # models (boardapi.py)
    ("GET", "/api/models"): PLAIN,
    ("GET", r"/api/models/([^/]+)"): PLAIN,
    ("POST", "/api/models/validate"): PLAIN,
    ("POST", "/api/models/import"): PLAIN,
    ("POST", "/api/models/import-link"): PLAIN,            # public addresses only, every redirect again (cli/modelfetch.py)
    ("POST", "/api/models/generate"): "agent",
    ("GET", r"/api/models/generate/([0-9a-f]+)"): "agent",
    ("POST", r"/api/models/generate/([0-9a-f]+)/stop"): "agent",
    # add a device (addview.py)
    ("GET", "/api/add/options"): PLAIN,
    ("POST", "/api/add/sim"): PLAIN,
    ("POST", "/api/add/pair"): PLAIN,
    ("POST", "/api/add/unpair"): PLAIN,
    ("POST", "/api/add/usb"): "machine",
    ("POST", "/api/add/check"): PLAIN,
    ("GET", r"/api/add/job/([0-9a-f]+)"): PLAIN,
    ("GET", r"/api/add/job/([0-9a-f]+)/screen\.png"): PLAIN,
    ("POST", "/api/add/finish"): PLAIN,
    # crash text (serialview.py): the Hub runs one fixed program (addr2line) with addresses it has parsed
    ("POST", "/api/serial/decode"): PLAIN,
    # say one sentence (vibe/web.py)
    ("GET", "/api/vibe/state"): "agent",
    ("GET", _VIBE): "agent",
    ("GET", _VIBE + "/file/(.+)"): "agent",
    ("GET", "/api/vibe/events"): "agent",
    ("POST", "/api/vibe/new"): "agent",
    ("POST", _VIBE + "/say"): "agent",
    ("POST", _VIBE + "/stop"): "agent",
    ("POST", _VIBE + "/revert"): "agent",
    ("POST", _VIBE + "/open"): "agent",
    ("GET", "/f/" + _APP + "/(.*)"): "agent",              # the workbench inside answers by this table again
    ("POST", "/f/" + _APP + "/(.*)"): "agent",
}


def kind(method, pattern):
    """The kind of a route, or None when it is not in the table."""
    return KIND.get((method, pattern))
