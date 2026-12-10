"""Include the local AI tools' real offline tests despite historical hyphenated names."""
import importlib.util
from pathlib import Path
import sys
import unittest


def load_tests(loader, tests, pattern):
    root=Path(__file__).resolve().parents[1]/'scripts/ai/local-agent'
    suite=unittest.TestSuite()
    sys.path.insert(0,str(root))
    try:
        for path in sorted([*root.glob('test-*.py'),*root.glob('test_*.py')]):
            spec=importlib.util.spec_from_file_location('offline_'+path.stem.replace('-','_'),path)
            module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module
            spec.loader.exec_module(module)
            suite.addTests(loader.loadTestsFromModule(module))
    finally:sys.path.pop(0)
    return suite
