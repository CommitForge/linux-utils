"""Synthetic project identity tests; no Docker, live RAM mount or host writes."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('workspace',Path(__file__).with_name('agent-workspace.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class FinishBindingTest(unittest.TestCase):
 def test_changed_project_is_rejected_before_stopping_or_syncing(self):
  with tempfile.TemporaryDirectory() as root:
   a=Path(root)/'a';b=Path(root)/'b';a.mkdir();b.mkdir();store=object.__new__(m.Store)
   with patch.object(store,'load',return_value={'source':str(a)}),patch.object(store,'verify') as verify,patch.object(store,'docker') as docker:
    with self.assertRaisesRegex(m.WorkspaceError,'changed since review'):store.finish(expected_source=b)
    verify.assert_not_called();docker.assert_not_called()
 def test_same_project_reaches_existing_verification(self):
  with tempfile.TemporaryDirectory() as root:
   store=object.__new__(m.Store)
   with patch.object(store,'load',return_value={'source':root}),patch.object(store,'verify',side_effect=m.WorkspaceError('verification sentinel')) as verify:
    with self.assertRaisesRegex(m.WorkspaceError,'verification sentinel'):store.finish(expected_source=Path(root))
    verify.assert_called_once()
if __name__=='__main__':unittest.main()
