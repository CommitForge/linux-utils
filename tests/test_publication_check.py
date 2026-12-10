"""Private fixture values are assembled rather than embedding real local identities."""
import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('publication',Path(__file__).resolve().parents[1]/'scripts/development/publication_check.py')
publication=importlib.util.module_from_spec(spec);spec.loader.exec_module(publication)

class PublicationTests(unittest.TestCase):
    def test_generic_container_and_synthetic_paths_are_allowed(self):
        self.assertEqual(publication.findings(Path('script.py'),b'/home/node/.cline /home/user/example $HOME/Pictures'),[])

    def test_private_paths_and_key_values_are_flagged_without_echoing_values(self):
        private=b'/home/'+b'private-person'+b'/Pictures'
        self.assertEqual(publication.findings(Path('notes.md'),private),['personal-home-path'])
        key=b'-----BEGIN '+b'PRIVATE KEY-----'
        self.assertIn('private-key',publication.findings(Path('notes.md'),key))
        token=b'api_key="'+b'x'*32+b'"'
        self.assertIn('credential-value',publication.findings(Path('config.py'),token))

    def test_archives_and_runtime_state_are_not_publishable(self):
        for path in ('backup.zip','notes.pdf','runtime.json','application-local.properties'):
            self.assertIn('private-or-generated-artifact',publication.findings(Path(path),b'example'))

    def test_history_reference_is_explicit_and_never_treated_as_an_option(self):
        for reference in ('--all','-n1','main..private','bad name'):
            with self.assertRaises(ValueError):publication.scan_history(Path('/tmp'),reference)

if __name__=='__main__':unittest.main()
