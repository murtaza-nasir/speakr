"""The fake clock shared by the connector HTTP tests.

The tests replace the time functions of a connector module with a Clock, so
that polling advances a counter without waiting.
"""


class Clock:
    def __init__(self):
        self.t, self.sleeps = 1000.0, []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds
