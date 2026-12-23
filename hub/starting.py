"""Which installed apps are on their way up right now. The one place that knows, for everybody who has to tell "is starting" from "is not there".

Why it exists: a device that wakes from deep sleep is told by the Hub to go back to sleep when no answer is to be expected (hub/deployschedule.py answers in the app's place, hub/settle.py says
"nothing more is coming"). Both used to look at what is there at that moment, a process or a call under way, and an app that is starting has neither: the picture it was about to draw came
to a device that slept again.

A start begins when the Deployer decides that the app is to run (the Hub comes up, an install, an update, a device it needs appears) and is over with what became of it:

  up        the process has said its first word (it subscribes, calls or logs), so main.lua runs. From here on the app answers for itself.
  not up    it cannot start, its process ended, it was stopped or removed, or there is nothing to start it for (its devices are not there). Nobody is to be waited for.

So the end of the wait is a state, not a time. START_LIMIT is only for a start of which neither comes (a disk that hangs, an app that never says a word): it counts from the start, not from the
wake, so such an app keeps a device awake once and not at every wake.

The Deployer writes it (hub/deploy.py), the others ask (`app in starts`) and may be told when a start is over (`listeners`).
"""
import time

START_LIMIT = 60.0


class Starts:
    def __init__(self, clock=time.monotonic, limit=START_LIMIT):
        self.clock, self.limit = clock, limit
        self._since = {}               # app -> when its start began
        self.listeners = []            # f(app, up): a start is over

    def __contains__(self, app):
        since = self._since.get(app)
        return since is not None and self.clock() - since < self.limit

    def begin(self, app):
        """A new start of this app (the one before it, if there is one, does not count any more)."""
        self._since[app] = self.clock()

    def go_on(self, app):
        """The app is to be started soon, or is being started already."""
        self._since.setdefault(app, self.clock())

    def over(self, app, up):
        if self._since.pop(app, None) is not None:
            for f in list(self.listeners):
                f(app, up)
