"""The fake clock shared by the connector HTTP tests.

Each connector file installs the same Clock over its module time functions
so polling advances a counter instead of waiting.
"""


class Clock:
    def __init__(self):
        self.t, self.sleeps = 1000.0, []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds
