"""Tests never touch the host's own configuration: every path a provider or the loader would read points at a file that does not exist,
unless a test passes its own source or sets its own environment explicitly."""
import os

# host.actions config (~/.config/edgeweave/host-actions.toml): a test that wants a catalogue passes a Catalog
os.environ.setdefault("EDGEWEAVE_HOST_ACTIONS_CONFIG", "/nonexistent/edgeweave-test-host-actions.toml")
# ha.entity settings and credentials: a test that wants Home Assistant passes an HaSource connected to a fake one
os.environ.setdefault("EDGEWEAVE_HA_CONFIG", "/nonexistent/edgeweave-test-ha.toml")
os.environ.setdefault("EDGEWEAVE_HA_ENV", "/nonexistent/edgeweave-test-ha.env")
# the user's edgeweave.toml, plugin list and workspace: none (a test that needs them uses plugins.configure(...))
os.environ.setdefault("EDGEWEAVE_CONFIG", "/nonexistent/edgeweave-test.toml")
os.environ.setdefault("EDGEWEAVE_PLUGINS", "")
os.environ.setdefault("EDGEWEAVE_WORKSPACE", "/nonexistent/edgeweave-test-workspace")
os.environ.setdefault("EDGEWEAVE_BOARDS_DIR", "/nonexistent/edgeweave-test-boards")            # my models: none
# commits made by tests (weave app new, vibe): the identity comes from git's own settings, so give it one that is not a real person's
for _k, _v in (("GIT_AUTHOR_NAME", "test"), ("GIT_AUTHOR_EMAIL", "test@example.invalid"),
               ("GIT_COMMITTER_NAME", "test"), ("GIT_COMMITTER_EMAIL", "test@example.invalid")):
    os.environ.setdefault(_k, _v)

import sdk_path  # noqa: E402  (the SDK: deps/edgeweave-sdk; and the repositories next to this one, for the tests that read their sources)
# the board packs next to this repository (edgeweave-board-<id>, edgeweave-metalio) are the boards the tests use; a test that wants none sets its own
os.environ.setdefault("EDGEWEAVE_BOARDS", os.pathsep.join(str(p) for p in sdk_path.DEV.values()))

import plugins  # noqa: E402,F401  registers the plugins' contract fragments with `contract` (platform entry points do the same)
