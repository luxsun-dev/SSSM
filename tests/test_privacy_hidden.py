import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from sssm.backend import ensure_portable_layout
from sssm.operations import SSSMApi
from sssm.progress import RemainingTime


class ProgressTests(unittest.TestCase):
    def test_242_requests_resume_after_real_policy_429_wait(self):
        with tempfile.TemporaryDirectory() as folder:
            api = SSSMApi(ensure_portable_layout(Path(folder)))
            clock = [1.0]
            calls = [0]
            waits = []
            def download(*args, **kwargs):
                calls[0] += 1
                clock[0] += .15
                if calls[0] == 201:
                    raise HTTPError('https://store.steampowered.com/', 429, 'limit', {}, None)
                return b'{}'
            def sleep(seconds):
                waits.append((seconds, api.status.get('phase')))
                clock[0] += seconds
                return False
            try:
                with patch('sssm.network.time.monotonic', side_effect=lambda: clock[0]), patch.object(api.stop, 'wait', side_effect=sleep), patch.object(api, '_download', side_effect=download):
                    api._progress('metadata', 0, 242)
                    for completed in range(1, 243):
                        api.network.request('https://store.steampowered.com/api/appdetails')
                        api._progress('metadata', completed, 242)
                        if completed == 201:
                            self.assertIsNone(api.status['eta'])
                            self.assertGreater(api.network.slowdown, 1)
                    self.assertEqual(api.status['completed'], 242)
                    self.assertEqual(calls[0], 243)
                    self.assertGreaterEqual(sum(seconds for seconds, phase in waits if phase == 'rate_limited'), 120)
            finally:
                api.shutdown()
                for handler in list(api.paths.logger.handlers):
                    handler.close();api.paths.logger.removeHandler(handler)

    def test_total_remaining_242_items(self):
        eta = RemainingTime()
        self.assertIsNone(eta.update(0, 'metadata', 0, 242))
        for count in range(1, 37):
            result = eta.update(count * 1.5, 'metadata', count, 242)
        self.assertEqual(result, 309)

    def test_warmup_smoothing_and_completion(self):
        eta = RemainingTime()
        for count in range(3):
            self.assertIsNone(eta.update(count, 'metadata', count, 200))
        self.assertEqual(eta.update(3, 'metadata', 3, 200), 197)
        self.assertGreater(eta.update(3.1, 'metadata', 4, 200), 160)
        self.assertEqual(eta.update(200, 'metadata', 200, 200), 0)

    def test_retry_reset_excludes_long_wait(self):
        eta = RemainingTime()
        for count in range(20):
            eta.update(count, 'metadata', count, 242)
        eta.reset()
        self.assertIsNone(eta.update(140, 'metadata', 20, 242))
        for count in range(21, 24):
            result = eta.update(140 + count - 20, 'metadata', count, 242)
        self.assertEqual(result, 219)

    def test_cached_prefix_does_not_predict_network_speed(self):
        eta = RemainingTime()
        eta.update(0, 'metadata', 0, 242)
        self.assertIsNone(eta.update(.01, 'metadata', 100, 242, 100))
        for count in range(101, 105):
            result = eta.update((count - 100) * 1.5, 'metadata', count, 242, 100)
        self.assertGreater(result, 200)
