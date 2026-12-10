import json
from pathlib import Path
import unittest
class DashboardCatalogTests(unittest.TestCase):
 def test_groups_are_small_unique_and_registered_to_real_entrypoints(self):
  root=Path(__file__).resolve().parents[1];data=json.loads((root/'scripts/dashboard-actions.json').read_text());self.assertEqual(data['schemaVersion'],1)
  self.assertTrue(5<=len(data['groups'])<=9);ids=[];groups=[]
  for group in data['groups']:
   groups.append(group['label']);self.assertTrue(1<=len(group['sections'])<=9)
   for section in group['sections']:
    self.assertTrue(1<=len(section['operations'])<=9);ids.extend(section['operations'])
  self.assertEqual(len(ids),len(set(ids)));self.assertEqual(len(groups),len(set(groups)))
  self.assertIn('ai.apply-context',ids);self.assertIn('workspace.finish',ids)
