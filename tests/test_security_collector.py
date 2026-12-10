#!/usr/bin/env python3
"""Synthetic offline log/list checks: no firewall commands or network calls."""
import fcntl
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/server/security/security_ips_collect_suspicious/security_ips_collect_suspicious.sh'

def record(address, code=404, request='GET / HTTP/1.1'):
    return f'{address} - - [01/Jan/2026:00:00:00 +0000] "{request}" {code} 123 "-" "fixture"\n'

class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.log=self.root/'access.log';self.output=self.root/'addresses.txt'
        self.log.write_text(record('198.51.100.10')+record('2001:db8::1',500)+record('198.51.100.10')+record('203.0.113.1',200))

    def tearDown(self): self.tmp.cleanup()

    def run_tool(self,*args):
        return subprocess.run(['bash',str(SCRIPT),'--log',str(self.log),'--output',str(self.output),'--json',*map(str,args)],capture_output=True,text=True,timeout=5)

    def test_preview_has_no_filesystem_side_effects_and_normalizes_ips(self):
        before=set(self.root.iterdir());r=self.run_tool();self.assertEqual(r.returncode,0,r.stderr)
        data=json.loads(r.stdout);self.assertEqual(data['addresses'],['198.51.100.10','2001:db8::1'])
        self.assertEqual(data['errorResponses'],3);self.assertFalse(data['firewallChanged'])
        self.assertEqual(set(self.root.iterdir()),before)

    def test_apply_is_atomic_private_and_merges_existing(self):
        self.output.write_text('203.0.113.99\n');r=self.run_tool('--apply');self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(self.output.stat().st_mode&0o777,0o600)
        self.assertEqual(self.output.read_text(),'198.51.100.10\n203.0.113.99\n2001:db8::1\n')
        self.assertFalse(any(p.name.startswith('.addresses.txt-') for p in self.root.iterdir()))

    def test_cidr_exclusions_apply_to_new_and_existing_ipv6(self):
        self.output.write_text('2001:db8:0:1::1\n203.0.113.1\n')
        allow=self.root/'allow';allow.write_text('# trusted\n2001:db8::/32\n')
        blocked=self.root/'blocked';blocked.write_text('198.51.100.0/24 # reviewed block\n')
        r=self.run_tool('--whitelist',allow,'--blocked',blocked)
        self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(json.loads(r.stdout)['addresses'],['203.0.113.1'])

    def test_full_and_compressed_ipv6_and_escaped_request(self):
        self.log.write_text(record('2001:0db8:0000:0000:0000:0000:0000:1',404,r'GET /a\"b HTTP/1.1')+record('2001:db8::1',500))
        r=self.run_tool();self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(json.loads(r.stdout)['count'],1)

    def test_malformed_logs_and_ip_lists_preserve_existing_output(self):
        self.output.write_text('203.0.113.99\n');before=self.output.read_bytes()
        for bad in [record('::::'),record('hostname.example'), 'broken record\n']:
            self.log.write_text(bad);r=self.run_tool('--apply');self.assertEqual(r.returncode,2)
            self.assertEqual(self.output.read_bytes(),before)
        self.log.write_text(record('198.51.100.10'));bad=self.root/'bad-list';bad.write_text('not-an-ip\n')
        self.assertEqual(self.run_tool('--apply','--blocked',bad).returncode,2)
        self.assertEqual(self.output.read_bytes(),before)

    def test_output_cannot_be_an_input_or_symlink(self):
        before=self.log.read_bytes();self.assertEqual(self.run_tool('--apply','--output',self.log).returncode,2)
        self.assertEqual(self.log.read_bytes(),before)
        self.output.symlink_to(self.log)
        self.assertEqual(self.run_tool('--apply').returncode,2);self.assertEqual(self.log.read_bytes(),before)

    def test_lock_excludes_concurrent_writer_and_does_not_follow_symlink(self):
        lock=Path(str(self.output)+'.lock')
        with lock.open('w') as stream:
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.assertEqual(self.run_tool('--apply').returncode,2);self.assertFalse(self.output.exists())
        lock.unlink();lock.symlink_to(self.log);before=self.log.read_bytes()
        self.assertEqual(self.run_tool('--apply').returncode,2);self.assertEqual(self.log.read_bytes(),before)

    def test_limits_fail_without_partial_write(self):
        self.output.write_text('203.0.113.99\n');before=self.output.read_bytes()
        for flags in [('--max-lines','1'),('--max-addresses','1')]:
            self.assertEqual(self.run_tool('--apply',*flags).returncode,2)
            self.assertEqual(self.output.read_bytes(),before)

    def test_missing_explicit_list_or_nonregular_input_is_fatal(self):
        self.assertEqual(self.run_tool('--blocked',self.root/'missing').returncode,2)
        self.assertEqual(self.run_tool('--log',self.root).returncode,2)
        pipe=self.root/'pipe';import os;os.mkfifo(pipe)
        self.assertEqual(self.run_tool('--log',pipe).returncode,2)

    def test_writable_output_directory_refused_for_apply(self):
        self.root.chmod(0o777)
        self.assertEqual(self.run_tool('--apply').returncode,2);self.assertFalse(self.output.exists())

if __name__=='__main__':unittest.main()
