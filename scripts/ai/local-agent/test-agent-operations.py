#!/usr/bin/env python3
"""Configured-image registry comparisons never activate or download anything."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('image_operations',Path(__file__).with_name('agent-operations.py'))
operations=importlib.util.module_from_spec(spec);spec.loader.exec_module(operations)

class ImageOperationsTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.state=Path(temporary.name);self.record=self.state/'images.tsv'
        self.record.write_text('docker.io/ollama/ollama:example\tsha256:'+'1'*64+'\t[]\n')
        self.record.chmod(0o600)

    def test_platform_digest_check_is_read_only_and_honest_about_scope(self):
        remote=[{'Descriptor':{'platform':{'os':'linux','architecture':arch}},'SchemaV2Manifest':{'config':{'digest':'sha256:'+digest*64}}} for arch,digest in [('arm64','2'),('amd64','3')]]
        with patch.object(operations,'command',side_effect=[json.dumps({'os':'linux','architecture':'amd64'}),json.dumps(remote)]) as command:
            report=operations.check('ollama',self.state)
        self.assertTrue(report['updateAvailable']);self.assertFalse(report['activationSupported']);self.assertFalse(report['latestVersionKnown'])
        self.assertEqual(report['availableImageId'],'sha256:'+'3'*64)
        self.assertEqual([call.args[:2] for call in command.call_args_list],[('image','inspect'),('manifest','inspect')])

    def test_ambiguous_platform_or_registry_shape_is_unknown(self):
        with patch.object(operations,'command',side_effect=[json.dumps({'os':'linux','architecture':'amd64'}),'{}']):
            with self.assertRaisesRegex(ValueError,'matching platform'):operations.check('ollama',self.state)

    def test_arbitrary_image_records_and_unsafe_private_files_are_refused(self):
        self.record.write_text('docker.io/ollama/ollama:bad;touch\tsha256:'+'1'*64+'\n')
        with self.assertRaises(ValueError):operations.configured('ollama',self.state)
        self.record.unlink();self.record.symlink_to('elsewhere')
        with self.assertRaises(OSError):operations.configured('ollama',self.state)

class LatestReleaseTests(unittest.TestCase):
    def release(self,tag='v2.3.4',**changes):
        return {'tag_name':tag,'draft':False,'prerelease':False,'published_at':'2026-01-02T03:04:05Z',
                'html_url':'https://github.com/ollama/ollama/releases/tag/'+tag,**changes}

    def test_upstream_stable_comparison_reports_version_source_and_no_activation(self):
        with patch.object(operations,'configured',return_value=('docker.io/ollama/ollama:1.2.3-rocm','id')),patch.object(operations,'fetch_release',return_value=self.release()):
            report=operations.latest_release('ollama',Path('/tmp'))
        self.assertTrue(report['updateAvailable']);self.assertTrue(report['latestVersionKnown']);self.assertFalse(report['activationSupported'])
        self.assertIn('api.github.com/repos/ollama/ollama/releases/latest',report['source'])
        self.assertEqual(report['availableVersion'],'v2.3.4');self.assertIn('checkedAt',report)

    def test_older_release_is_not_a_newer_upgrade_and_unknown_versions_are_unknown(self):
        for current,expected in [('3.0.0',False),('unknown',None)]:
            with patch.object(operations,'configured',return_value=('docker.io/ollama/ollama:'+current,'id')),patch.object(operations,'fetch_release',return_value=self.release()):
                report=operations.latest_release('ollama',Path('/tmp'))
            self.assertIs(report['updateAvailable'],expected)

    def test_invalid_or_prerelease_evidence_fails_closed(self):
        for changes in ({'prerelease':True},{'draft':True},{'published_at':None},{'html_url':'https://unrelated.invalid/release'},{'tag_name':'unsafe tag'}):
            with patch.object(operations,'configured',return_value=('docker.io/ollama/ollama:1.2.3','id')),patch.object(operations,'fetch_release',return_value=self.release(**changes)),self.assertRaises(ValueError):
                operations.latest_release('ollama',Path('/tmp'))

    def test_fetch_is_bounded_and_only_uses_fixed_public_upstream(self):
        from unittest.mock import MagicMock
        response=MagicMock();response.__enter__.return_value.read.return_value=b'{}'
        with patch.object(operations.urllib.request,'urlopen',return_value=response) as urlopen:
            operations.fetch_release('ollama')
        request=urlopen.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.github.com/repos/ollama/ollama/releases/latest')
        self.assertEqual(urlopen.call_args.kwargs['timeout'],10)
        response.__enter__.return_value.read.assert_called_once_with(1024*1024+1)

if __name__=='__main__':unittest.main()
