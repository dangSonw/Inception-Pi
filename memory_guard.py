"""Hysteresis for pausing vision when system memory is low."""
class MemoryGuard:
    def __init__(self):
        self.active = False
        self.recovery_since = None

    def update(self, now, available, total):
        if not total:
            return None
        previous = self.active
        if available < max(512 * 1024**2, total * 0.10):
            self.active = True
            self.recovery_since = None
        elif self.active:
            if available >= max(768 * 1024**2, total * 0.15):
                if self.recovery_since is None:
                    self.recovery_since = now
                elif now - self.recovery_since >= 10:
                    self.active = False
                    self.recovery_since = None
            else:
                self.recovery_since = None
        return self.active if self.active != previous else None
