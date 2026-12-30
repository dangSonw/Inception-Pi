import unittest
from memory_guard import MemoryGuard

M = 1024**2
G = 1024**3

class MemoryGuardTests(unittest.TestCase):
    def test_pause_and_recover(self):
        guard = MemoryGuard()
        self.assertIsNone(guard.update(0, 4*G, 6*G))
        self.assertIs(guard.update(2, 400*M, 6*G), True)
        self.assertIsNone(guard.update(4, 2*G, 6*G))
        self.assertIsNone(guard.update(12, 2*G, 6*G))
        self.assertIs(guard.update(14, 2*G, 6*G), False)

    def test_recovery_requires_continuous_headroom(self):
        guard = MemoryGuard()
        guard.update(0, 100*M, 6*G)
        guard.update(2, 2*G, 6*G)
        guard.update(8, 700*M, 6*G)
        guard.update(10, 2*G, 6*G)
        self.assertIsNone(guard.update(18, 2*G, 6*G))
        self.assertTrue(guard.active)
        self.assertIs(guard.update(20, 2*G, 6*G), False)

    def test_unknown_total(self):
        guard = MemoryGuard()
        self.assertIsNone(guard.update(0, 0, 0))
        self.assertFalse(guard.active)

if __name__ == "__main__":
    unittest.main()
