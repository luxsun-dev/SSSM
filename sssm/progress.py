"""Estimate total remaining work from completed-item durations, never UI phases."""
import math


class RemainingTime:
    def __init__(self):
        self.reset()

    def reset(self):
        self.sample = None
        self.average = None
        self.samples = 0
        self.phase = None

    def update(self, now, phase, completed, total, cached=0):
        work = completed - cached
        if self.phase != phase or self.sample is None or work < self.sample[1]:
            self.reset()
            self.phase = phase
            self.sample = (now, work)
            return None
        elapsed, count = now - self.sample[0], work - self.sample[1]
        if count > 0 and elapsed > 0:
            duration = elapsed / count
            self.average = duration if self.average is None else .15 * duration + .85 * self.average
            self.samples += count
            self.sample = (now, work)
        if completed >= total:
            return 0
        if self.samples < 3 or self.average is None:
            return None
        return math.ceil(self.average * (total - completed))
