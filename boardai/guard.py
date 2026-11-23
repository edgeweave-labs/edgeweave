"""Permission check of the model-research agent (a Claude Code PreToolUse hook), the third of three layers
(--tools allow-list, permissions in --settings, this hook). A prompt is not a boundary: every tool call passes through here.

What the agent may do (work = its own folder, out = the one file it writes):
- read   files inside `work` only (the reference pages the platform copied there, the uploads of the user, its own output);
         never a file called like a secret, never a symlink that leads out;
- write  exactly `out` (Write / Edit / MultiEdit); nothing else, not even a scratch file next to it;
- web    WebSearch with a query; WebFetch of a public http(s) address (the same check as `weave fetch`: no internal address,
         every time);
- nothing else: Bash, sub-agents, notebooks, MCP tools... are refused.
Any error in the check refuses the call (fail closed). The hook gets its folders from the environment: EW_BOARD_WORK, EW_BOARD_OUT.
It can also be run on its own: `python3 boardai/guard.py` reads the hook's JSON from stdin.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # found when it runs as a hook too

from vibe.guard import Deny, _inside, _real          # noqa: E402  (one path-resolution rule for both agents)

WRITE_TOOLS = {"Write", "Edit", "MultiEdit"}
READ_TOOLS = {"Read", "Glob", "Grep", "LS"}
SECRET_NAMES = {"hub.json", ".env", "id_rsa", "id_ed25519", "secrets.env", "edgeweave.env"}


class ResearchGuard:
    def __init__(self, work, out):
        if not work or not out:
            raise Deny("the work folder or the output file is not set")
        self.work = os.path.realpath(work)
        self.out = _real(out)
        if not _inside(self.out, self.work):
            raise Deny("the output file must be inside the work folder")

    def _resolve(self, p):
        if not isinstance(p, str) or not p or "\x00" in p:
            raise Deny("bad path")
        if p.startswith("~"):
            raise Deny("a path cannot start with ~: %s" % p)
        return _real(p if os.path.isabs(p) else os.path.join(self.work, p))

    def check_write(self, p):
        r = self._resolve(p)
        if r != self.out:
            raise Deny("the only file you may write is %s (not %s)" % (os.path.relpath(self.out, self.work), p))
        return r

    def check_read(self, p):
        r = self._resolve(p or self.work)
        if not _inside(r, self.work):
            raise Deny("you may only read inside your work folder, not %s" % p)
        if os.path.basename(r) in SECRET_NAMES:
            raise Deny("%s may hold secrets and cannot be read" % os.path.basename(r))
        return r

    @staticmethod
    def check_url(url):
        from cli.fetch import FetchError, check_url
        try:
            check_url(url)
        except FetchError as e:
            raise Deny("this address cannot be fetched: %s" % e)
        except Exception as e:  # noqa: BLE001  an error in the check is a refusal
            raise Deny("the address check failed, so it is refused: %s" % e)

    def decide(self, tool, inp):
        inp = inp if isinstance(inp, dict) else {}
        if tool in WRITE_TOOLS:
            self.check_write(inp.get("file_path") or inp.get("path"))
        elif tool in READ_TOOLS:
            self.check_read(inp.get("file_path") or inp.get("path"))
            pat = inp.get("pattern") if tool == "Glob" else inp.get("glob")
            if isinstance(pat, str) and (os.path.isabs(pat) or ".." in pat.split("/")):
                raise Deny("a pattern cannot be absolute or contain ..")
        elif tool == "WebSearch":
            if not isinstance(inp.get("query"), str) or not inp["query"].strip():
                raise Deny("a search needs a query")
        elif tool == "WebFetch":
            self.check_url(inp.get("url"))
        else:
            raise Deny("the tool %s is not allowed here (only reading the web and your work folder, and writing %s)" % (
                tool, os.path.relpath(self.out, self.work)))


def hook_main(stdin=None, env=None, out=None):
    env = env if env is not None else os.environ
    out = out or sys.stdout
    try:
        ev = json.loads((stdin or sys.stdin).read())
        g = ResearchGuard(env.get("EW_BOARD_WORK"), env.get("EW_BOARD_OUT"))
        g.decide(ev.get("tool_name"), ev.get("tool_input"))
        decision, why = "allow", "board research guard: allowed"
    except Deny as e:
        decision, why = "deny", "board research guard: " + str(e)
    except Exception as e:  # noqa: BLE001  fail closed
        decision, why = "deny", "board research guard failed, so the call is refused: %s: %s" % (type(e).__name__, e)
    out.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                                  "permissionDecisionReason": why}}, ensure_ascii=False))
    out.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(hook_main())
