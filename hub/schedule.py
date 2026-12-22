"""The pure logic of screen schedules: parsing and checking slots, which slot is it now, seconds to the next boundary, changing page.
No I/O, no global state, no clock reads (the caller gives the time); the run-time part (who draws, keys, redraws) is hub/deployschedule.py.

Slots use local time "hour:minute": start is included, end is not, and a slot may cross midnight (22:00-07:00). All slots together must
cover exactly 24 hours: a gap, an overlap or one minute nobody owns rejects the whole schedule (no trimming, no clamping). A start equal to
the end (07:00-07:00, 00:00-24:00) means the whole day.

Freeze slots: a slot may name no page (command line `01:00-07:00=freeze`, stored as {"freeze": true, "pages": []}). During it no app may
show and the screen stays on its last picture; the next wake of a sleeping device is clamped to the end of the slot (hub/deployschedule.py).
A schedule needs at least one slot with pages.

The sentences of the errors come from the catalog (hub/msg.py), in the language of the current RPC or command.
"""
import time

from hub import msg

DAY = 1440
FREEZE = "freeze"               # written in the pages field of a command-line slot it means a freeze slot (so it cannot be an app name)


class ScheduleError(msg.Worded, ValueError):
    """The slots break a rule; `reasons` are the plain-language reasons, one by one."""

    def __init__(self, reasons):
        self.reasons = [reasons] if isinstance(reasons, str) else list(reasons)
        super().__init__("; ".join(self.reasons))


def parse_clock(text, what=None):
    """'07:00' -> 420 (the minute of the day). '24:00' is only for an end (= 1440)."""
    what = what or msg.M("sched.time")
    if not isinstance(text, str):
        raise ScheduleError(msg.M("sched.clock_format", what=what, text=repr(text)))
    parts = text.strip().split(":")
    if len(parts) != 2 or not all(p.isdigit() and 1 <= len(p) <= 2 for p in parts):
        raise ScheduleError(msg.M("sched.clock_format_example", what=what, text=repr(text)))
    h, m = int(parts[0]), int(parts[1])
    if m > 59 or h > 24 or (h == 24 and m != 0):
        raise ScheduleError(msg.M("sched.clock_invalid", what=what, text=repr(text)))
    return h * 60 + m


def fmt_clock(minute):
    minute %= DAY
    return "%02d:%02d" % (minute // 60, minute % 60)


def slot_length(start, end):
    """Minutes in [start, end), may cross midnight; start = end is the whole day."""
    return ((end - start) % DAY) or DAY


def parse_slot_spec(text):
    """The command line's '07:00-22:00=dashboard,clock' -> {start, end, pages}; '01:00-07:00=freeze' -> {start, end, pages: [], freeze: True}."""
    if "=" not in text:
        raise ScheduleError(msg.M("sched.slot_format", text=repr(text)))
    rng, _, pages = text.partition("=")
    if rng.count("-") != 1:
        raise ScheduleError(msg.M("sched.range_format", text=repr(rng)))
    a, _, b = rng.partition("-")
    names = [p.strip() for p in pages.split(",") if p.strip()]
    if FREEZE in names:
        if names != [FREEZE]:
            raise ScheduleError(msg.M("sched.freeze_with_pages", word=FREEZE, text=repr(text)))
        return {"start": a.strip(), "end": b.strip(), "pages": [], "freeze": True}
    return {"start": a.strip(), "end": b.strip(), "pages": names}


def normalize(slots):
    """Check and put into standard form: [{start, end, pages, s, e, length}] (sorted by start).
    A broken rule raises ScheduleError (its reasons list every problem, not just the first)."""
    problems, out = [], []
    if not isinstance(slots, (list, tuple)) or not slots:
        raise ScheduleError(msg.M("sched.need_slot"))
    for i, sl in enumerate(slots, 1):
        tag = msg.M("sched.tag", n=i)
        if not isinstance(sl, dict):
            problems.append(msg.M("sched.not_a_slot", tag=tag))
            continue
        try:
            s = parse_clock(sl.get("start"), msg.M("sched.tag_start", tag=tag))
            e = parse_clock(sl.get("end"), msg.M("sched.tag_end", tag=tag))
        except ScheduleError as err:
            problems.extend(err.reasons)
            continue
        if s == DAY:
            problems.append(msg.M("sched.start_24", tag=tag))
            continue
        if sl.get("freeze") is True:
            if sl.get("pages"):
                problems.append(msg.M("sched.freeze_has_pages", tag=tag, span=fmt_clock(s) + "-" + fmt_clock(e)))
                continue
            out.append({"start": fmt_clock(s), "end": "24:00" if e == DAY else fmt_clock(e), "pages": [], "freeze": True,
                        "s": s, "e": e % DAY, "length": slot_length(s, e)})
            continue
        if sl.get("freeze") not in (None, False):
            problems.append(msg.M("sched.freeze_flag", tag=tag, span=fmt_clock(s) + "-" + fmt_clock(e)))
            continue
        pages = sl.get("pages")
        if not isinstance(pages, (list, tuple)) or not pages or not all(isinstance(p, str) and p for p in pages):
            problems.append(msg.M("sched.need_page", tag=tag, span=fmt_clock(s) + "-" + fmt_clock(e)))
            continue
        if len(set(pages)) != len(pages):
            problems.append(msg.M("sched.duplicate_page", tag=tag, span=fmt_clock(s) + "-" + fmt_clock(e)))
            continue
        if FREEZE in pages:
            problems.append(msg.M("sched.freeze_word", tag=tag, span=fmt_clock(s) + "-" + fmt_clock(e), word=FREEZE))
            continue
        out.append({"start": fmt_clock(s), "end": "24:00" if e == DAY else fmt_clock(e), "pages": list(pages), "freeze": False,
                    "s": s, "e": e % DAY, "length": slot_length(s, e)})
    if problems:
        raise ScheduleError(problems)
    cover = [0] * DAY
    for sl in out:
        for k in range(sl["length"]):
            cover[(sl["s"] + k) % DAY] += 1
    over = _ranges([m for m in range(DAY) if cover[m] > 1])
    gap = _ranges([m for m in range(DAY) if cover[m] == 0])
    if over:
        problems.append(msg.M("sched.overlap", list=over))
    if gap:
        problems.append(msg.M("sched.gap", list=gap))
    if not problems and all(sl["freeze"] for sl in out):
        problems.append(msg.M("sched.all_frozen"))
    if problems:
        raise ScheduleError(problems)
    out.sort(key=lambda sl: sl["s"])
    return out


def _ranges(minutes):
    """A list of minutes -> ['HH:MM-HH:MM', ...] (consecutive ones merged, midnight joined)."""
    if not minutes:
        return []
    runs, start, prev = [], minutes[0], minutes[0]
    for m in minutes[1:]:
        if m != prev + 1:
            runs.append((start, prev + 1))
            start = m
        prev = m
    runs.append((start, prev + 1))
    if len(runs) > 1 and runs[0][0] == 0 and runs[-1][1] == DAY:
        runs[0] = (runs[-1][0], runs[0][1])
        runs.pop()
    return ["%s-%s" % (fmt_clock(a), fmt_clock(b)) for a, b in runs]


def public(slots):
    """The form that goes into the state and to clients (only start, end, pages; a freeze slot adds freeze = true, an ordinary slot has no such field, so old state files still load)."""
    return [{"start": s["start"], "end": s["end"], "pages": list(s["pages"]), **({"freeze": True} if s.get("freeze") else {})} for s in slots]


def local_now(epoch, tz_offset_minutes=None):
    """(the minute of the day, seconds already past in this minute). tz_offset_minutes = None uses this machine's local time; tests give a fixed offset."""
    if tz_offset_minutes is None:
        t = time.localtime(epoch)
        return t.tm_hour * 60 + t.tm_min, t.tm_sec
    t = time.gmtime(epoch + tz_offset_minutes * 60)
    return t.tm_hour * 60 + t.tm_min, t.tm_sec


def slot_index_at(slots, minute):
    """Which slot the minute of the day falls in (slots must be the result of normalize)."""
    for i, sl in enumerate(slots):
        if (minute - sl["s"]) % DAY < sl["length"]:
            return i
    raise ScheduleError("no slot covers %s" % fmt_clock(minute))      # cannot happen after normalize


def seconds_to_boundary(slots, minute, second=0):
    """Seconds to the end of the current slot (the next boundary); one slot (the same all day) = None (no boundary)."""
    if len(slots) < 2:
        return None
    sl = slots[slot_index_at(slots, minute)]
    left = sl["length"] - (minute - sl["s"]) % DAY
    return left * 60 - second


def clamp_wake(seconds, to_boundary):
    """Clamp next_wake_seconds to the next slot boundary (at least 1 second); without a boundary or a value it stays as it is."""
    if seconds is None or to_boundary is None:
        return seconds
    return max(1, min(int(seconds), int(to_boundary)))


def step_page(index, count, delta):
    """Change page: previous / next, wrapping around."""
    return (index + delta) % count if count > 0 else 0


def describe(slots, here=None):
    """One plain line per slot. here = the number of the current slot (marked "<- now")."""
    return ["%s-%s  %s%s" % (s["start"], s["end"], msg.M("sched.frozen") if s.get("freeze") else " -> ".join(s["pages"]), "  " + msg.M("sched.now") if i == here else "")
            for i, s in enumerate(slots)]
