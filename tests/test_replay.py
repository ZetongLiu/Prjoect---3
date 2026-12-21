"""The controlled-clock replay through worker, store and reader.

Intent: the approved plan's controlled-clock replay - polling, store and
reader together, with an outage, a restart, a corrected title, a webcast
that is never shown as material, English and French texts and summaries of
one talk, a webcast-only media availability the same day, and a talk only
the daily catch-up finds. The
replay states and checks each expectation itself (see cbtalks/replay.py);
this test runs it.
"""
import shutil
import tempfile
import unittest

from cbtalks.replay import Replay


class ControlledClockReplay(unittest.TestCase):
    def test_every_replay_expectation_holds(self):
        data = tempfile.mkdtemp()
        lines = []
        try:
            result = Replay(data, log=lines.append).run()
        finally:
            shutil.rmtree(data, ignore_errors=True)
        self.assertEqual(result, 0, "\n".join(lines))
        self.assertEqual(lines[-1], "replay passed", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
