"""What the program checks after the agent wrote a draft, whatever the prompt said (the rules of docs/reference/board-profile.md,
"AI generation"). The agent is asked to follow them; this module is why the result can be trusted anyway:

1. the draft parses and validates against the schema and the contract (contract/boardprofile.py);
2. `status` is "draft" and the id is the one chosen here (never the agent's);
3. every field that describes the board has a `[sources]` entry (document, where, confidence). A field without one, or with
   confidence "unknown", is put in `todo`: its value stays visible, but it is "to confirm", never silently trusted;
4. a field the documents disagree on (`[[conflicts]]`) is in `todo`;
5. the hardware revision is there, or `revision` is in `todo`; `revision_uncertain` tells the UI to show the yellow mark;
6. the screen draws the test screen (the same renderer the simulated devices use).
Nothing here removes a value or invents one: it only adds to `todo` and reports.
"""
import json
import re

import contract
from cli import testscreen
from contract import boardlib, boardprofile as bp
from scene.binding import lib

TOP_FIELDS = ("chip", "flash_mb", "psram_mb", "revision")
# spec fields the platform itself decides (limits of its renderer and refresh policy): they are not facts from a document
PLATFORM_SPEC = {"font_tiers", "max_elements", "max_mask_bytes", "max_image_bytes", "ghost_low", "ghost_hard", "partial_clean"}


def _leaves(prefix, value):
    """Field paths below a pin group: a scalar is a field; a nested table is walked."""
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            out += _leaves("%s.%s" % (prefix, k), v)
        return out
    return [prefix]


def described_fields(data):
    """The field paths that must carry a source: what the board is made of (chip, sizes, revision, pins, capabilities and their spec)."""
    out = [k for k in TOP_FIELDS if k in data]
    for g, vals in (data.get("pins") or {}).items():
        if isinstance(vals, dict):
            for k, v in vals.items():
                out += _leaves("pins.%s.%s" % (g, k), v)
    for i, e in enumerate(data.get("i2c_scan") or []):
        out.append("i2c_scan[%d]" % i)
    for i, cap in enumerate(data.get("capability") or []):
        if isinstance(cap, dict):
            out.append("capability[%d]" % i)
            for k in (cap.get("spec") or {}):
                if k not in PLATFORM_SPEC:
                    out.append("capability[%d].spec.%s" % (i, k))
    return out


def _covered(path, sources):
    """A source on the exact path, or on a parent table (pins.i2c.addr covers pins.i2c.addr.tca)."""
    if path in sources:
        return True
    parts = path.split(".")
    return any(".".join(parts[:n]) in sources for n in range(3, len(parts)) if parts[0] == "pins")


def _todo_text(items):
    return json.dumps(list(items), ensure_ascii=False)


def _top_level_end(lines):
    return next((i for i, l in enumerate(lines) if boardlib._TABLE.match(l)), len(lines))


def _replace_array(text, key, value_toml):
    """Replace a top-level `key = [ ... ]` that may span several lines (strings may hold brackets, comments may follow): the text of the array
    is scanned, not guessed. Returns the new text, or None when the key is not there as an array."""
    lines = text.split("\n")
    end = _top_level_end(lines)
    head = re.compile(r"^%s\s*=\s*\[" % re.escape(key))
    for i in range(end):
        if not head.match(lines[i]):
            continue
        depth, quote, j, k = 0, None, i, lines[i].index("[")
        while j < len(lines):
            line = lines[j]
            while k < len(line):
                c = line[k]
                if quote:
                    if c == "\\" and quote == '"':
                        k += 1
                    elif c == quote:
                        quote = None
                elif c in "\"'":
                    quote = c
                elif c == "#":
                    break
                elif c == "[":
                    depth += 1
                elif c == "]":
                    depth -= 1
                    if depth == 0:
                        return "\n".join(lines[:i] + ["%s = %s%s" % (key, value_toml, line[k + 1:])] + lines[j + 1:])
                k += 1
            j, k = j + 1, 0
        return None
    return None


def _with_todo(text, todo):
    new = _replace_array(text, "todo", _todo_text(todo)) or boardlib.set_top_level(text, "todo", _todo_text(todo))
    data, problems = bp.parse_toml(new)
    if problems or data.get("todo") != list(todo):
        raise boardlib.LibraryError("edit_failed", key="todo")
    return new


def _set(text, key, value):
    return boardlib._edited(text, key, value, boardlib._quote(value))


def finalize(text, model_id, name=None):
    """(new_text, report) for the text the agent wrote. Raises LibraryError('invalid') only when the TOML cannot even be read or edited;
    validation problems are returned in the report so the caller can ask the agent to fix them."""
    data, problems = bp.parse_toml(text)
    if problems:
        return text, {"problems": problems, "parsed": False}
    if not isinstance(data.get("name"), str) and name:
        text = _set(text, "name", name[:80])
    text = _set(text, "id", model_id)
    text = _set(text, "status", "draft")
    data, problems = bp.parse_toml(text)
    if problems:
        return text, {"problems": problems, "parsed": False}
    todo = [t for t in (data.get("todo") or []) if isinstance(t, str)]
    added = {}

    def need(path, why):
        if path not in todo:
            todo.append(path)
            added[path] = why

    srcs = {k: v for k, v in (data.get("sources") or {}).items() if isinstance(v, dict)}
    fields = described_fields(data)
    missing = [p for p in fields if not _covered(p, srcs)]
    for p in missing:
        need(p, "no_source")
    for p in fields:
        if p not in missing:
            ent = srcs.get(p) or next((srcs[".".join(p.split(".")[:n])] for n in range(len(p.split(".")) - 1, 2, -1) if ".".join(p.split(".")[:n]) in srcs), {})
            if ent.get("confidence", "unknown") == "unknown":
                need(p, "unknown_confidence")
    conflicts = [c for c in (data.get("conflicts") or []) if isinstance(c, dict) and isinstance(c.get("field"), str)]
    for c in conflicts:
        need(c["field"], "conflict")
    revision = data.get("revision") if isinstance(data.get("revision"), str) else ""
    if not revision:
        need("revision", "no_revision")
    if todo != [t for t in (data.get("todo") or []) if isinstance(t, str)]:
        text = _with_todo(text, todo)
        data, _ = bp.parse_toml(text)
    problems = bp.validate(data)
    uncertain = boardlib.revision_uncertain(data)
    return text, {"problems": problems, "parsed": True, "todo": todo, "added_todo": added, "revision": revision,
                  "revision_uncertain": bool(uncertain), "conflicts": len(conflicts), "fields": len(fields),
                  "sourced": len(fields) - len([p for p in fields if p in added and added[p] in ("no_source",)]),
                  "id": data.get("id"), "name": data.get("name")}


def render_check(data):
    """Draw the test screen on the model's first screen with the renderer of the simulated devices.
    {"status": "ok"|"failed"|"skipped", "reason": ..., "width", "height"}. Never raises: a missing renderer library is "skipped"."""
    cap = next((c for c in data.get("capability") or [] if isinstance(c, dict) and c.get("kind") == "display.scene"), None)
    if cap is None:
        return {"status": "skipped", "reason": "no_screen"}
    try:
        cdef = contract.load()["capabilities"]["display.scene"]
        spec = contract.checker().fields(cdef["spec"], cap.get("spec") or {}, "spec")
        scene = testscreen.build(spec, "")
    except (ValueError, TypeError, KeyError) as e:
        return {"status": "failed", "reason": "bad_spec", "detail": str(e)}
    except OSError as e:               # the C library is not built
        return {"status": "skipped", "reason": "no_renderer", "detail": str(e)}
    if scene is None:
        return {"status": "failed", "reason": "does_not_fit", "width": spec["width"], "height": spec["height"]}
    r, _ = lib().render(spec, scene)
    return {"status": "ok" if r.ok else "failed", "reason": None if r.ok else r.code, "width": spec["width"], "height": spec["height"]}
