"""Tests never touch the host's own configuration: every path a provider or the loader would read points at a file that does not exist,
unless a test passes its own source or sets its own environment explicitly."""
import os

# host.actions config (~/.config/edgeweave/host-actions.toml): a test that wants a catalogue passes a Catalog
os.environ.setdefault("EDGEWEAVE_HOST_ACTIONS_CONFIG", "/nonexistent/edgeweave-test-host-actions.toml")
# ha.entity settings and credentials: a test that wants Home Assistant passes an HaSource connected to a fake one
os.environ.setdefault("EDGEWEAVE_HA_CONFIG", "/nonexistent/edgeweave-test-ha.toml")
os.environ.setdefault("EDGEWEAVE_HA_SANDBOX", "/nonexistent/edgeweave-test-ha-sandbox.toml")
os.environ.setdefault("EDGEWEAVE_HA_ENV", "/nonexistent/edgeweave-test-ha.env")
# the user's edgeweave.toml, plugin list and workspace: none (a test that needs them uses plugins.configure(...))
os.environ.setdefault("EDGEWEAVE_CONFIG", "/nonexistent/edgeweave-test.toml")
os.environ.setdefault("EDGEWEAVE_PLUGINS", "")
os.environ.setdefault("EDGEWEAVE_WORKSPACE", "/nonexistent/edgeweave-test-workspace")
os.environ.setdefault("EDGEWEAVE_BOARDS_DIR", "/nonexistent/edgeweave-test-boards")            # my models: none
# the state folder of the Live Hub: a machine of ours always has one running, a contributor's machine has none, and a test that finds it passes on one and fails on the other
os.environ.setdefault("EDGEWEAVE_STATE_DIR", "/nonexistent/edgeweave-test-state")
# commits made by tests (weave app new, vibe): the identity comes from git's own settings, so give it one that is not a real person's
for _k, _v in (("GIT_AUTHOR_NAME", "test"), ("GIT_AUTHOR_EMAIL", "test@example.invalid"),
               ("GIT_COMMITTER_NAME", "test"), ("GIT_COMMITTER_EMAIL", "test@example.invalid")):
    os.environ.setdefault(_k, _v)

# The disk of a busy machine takes up to half a minute for one fsync, and an answer that promises "it is stored" waits for it: tests with a limit of 8 seconds then failed at
# random. What fsync is for (the power goes away) no test can see. Tests about a slow or a broken disk bring their own (tests/test_storage.py, tests/test_slow_disk.py).
os.fsync = lambda fd: None
# The same for the programs that tests start: a Hub that is asked to stop first waits until its files are stored.
os.environ["PYTHONPATH"] = os.pathsep.join(x for x in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "quick_disk"), os.environ.get("PYTHONPATH")) if x)

import sdk_path  # noqa: E402,F401  (the SDK: deps/edgeweave-sdk)
from tests.paths import FIXTURE_BOARDS, TEST_BOARDS  # noqa: E402

# the real boards the tests use as examples come from the fixtures of this repository (tests/fixtures/boards): no other repository is looked at
os.environ.setdefault("EDGEWEAVE_BOARDS", str(FIXTURE_BOARDS))
os.environ.setdefault("EDGEWEAVE_BOARD_DIRS", str(TEST_BOARDS))          # the SDK's firmware/tools/gen_board.py finds boards by id here

import plugins  # noqa: E402,F401  registers the plugins' contract fragments with `contract` (platform entry points do the same)
