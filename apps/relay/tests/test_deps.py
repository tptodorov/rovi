import unittest


class DepsTests(unittest.TestCase):
    def test_imports(self):
        import aiohttp, aiortc, rovi_protocol  # noqa: F401


if __name__ == "__main__":
    unittest.main()
