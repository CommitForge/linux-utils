"""Include the photo utility's synthetic CLI/security fixtures in the common suite."""
from pathlib import Path
import unittest


def load_tests(loader, tests, pattern):
    directory = (Path(__file__).resolve().parents[1] /
                 'scripts/organize/multimedia/discover_unsynced_photos/tests')
    return unittest.TestLoader().discover(str(directory), pattern='test_*.py')
