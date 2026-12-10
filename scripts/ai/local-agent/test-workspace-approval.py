#!/usr/bin/env python3
"""Offline command-bound approval tests; no Docker, real workspace or host editor."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

SCRIPT=Path(__file__).with_name('restrict-agent.sh')

class ApprovalTests(unittest.TestCase):
    def run_case(self,args,*,scan_ok=True,environment=None):
        source=SCRIPT.read_text();cut=source.index('validate_workspace_approval "$@"\nif ((approved_workspace))')
        prefix,dispatch=source[:cut],source[cut:]
        mocks='''
init(){ printf 'INIT\\n'; }
project_check(){ project=$1; printf 'SCAN:%s\\n' "$project"; SCAN_RESULT; }
workspace_tool(){ [[ $1 == size ]] || exit 99; python3 - "$2" <<'SIZE'
import sys
from decimal import Decimal
x=Decimal(sys.argv[1]);sys.exit(0 if Decimal('.25')<=x<=64 else 2)
SIZE
}
start_workspace(){ printf 'START:approved=%s:access=%s:storage=%s:size=%s\\n' "$approved_workspace" "$access" "$storage" "$ram_size"; }
'''.replace('SCAN_RESULT','return 0' if scan_ok else "die 'project scan refused'")
        with tempfile.TemporaryDirectory(prefix='workspace-approval-') as temp:
            harness=Path(temp)/'harness.sh';harness.write_text(prefix+mocks+dispatch)
            env=dict(os.environ);env.update(environment or {})
            return subprocess.run(['bash',str(harness),*args],input='',capture_output=True,text=True,env=env,timeout=5)
    def test_exact_approved_write_is_bound_to_open_and_path(self):
        result=self.run_case(['--approve','WORKSPACE','open','/tmp/project','--write'])
        self.assertEqual(result.returncode,0,result.stderr);self.assertIn('SCAN:/tmp/project',result.stdout);self.assertIn('approved=1:access=rw:storage=direct',result.stdout)
    def test_readonly_and_ram_size_keep_their_actual_permissions(self):
        result=self.run_case(['--approve','WORKSPACE','open','/tmp/project','--ram','2'])
        self.assertEqual(result.returncode,0,result.stderr);self.assertIn('access=ro:storage=ram:size=2',result.stdout)
    def test_token_cannot_authorize_other_commands_or_tokens(self):
        for args in [['--approve','WRITE','open','/tmp/project'],['--approve','WORKSPACE','remove','/tmp/project'],['--approve','WORKSPACE','finish','/tmp/project'],['--approve','WORKSPACE','code','/tmp/project']]:
            with self.subTest(args=args):
                result=self.run_case(args);self.assertNotEqual(result.returncode,0);self.assertNotIn('INIT',result.stdout);self.assertNotIn('START',result.stdout)
    def test_missing_path_relative_path_and_extra_options_fail_before_init(self):
        cases=[['--approve','WORKSPACE','open'],['--approve','WORKSPACE','open','relative'],['--approve','WORKSPACE','open','--write'],['--approve','WORKSPACE','open','/tmp/project','--privileged'],['--approve','WORKSPACE','open','/tmp/project','/tmp/second'],['--approve','WORKSPACE','open','/tmp/project','--write','--write'],['--approve','WORKSPACE','open','/tmp/project','--ram'],['--approve','WORKSPACE','open','/tmp/project','--ram','2','--ram','2']]
        for args in cases:
            with self.subTest(args=args):
                result=self.run_case(args);self.assertNotEqual(result.returncode,0);self.assertNotIn('INIT',result.stdout)
    def test_approval_never_bypasses_the_project_scan(self):
        result=self.run_case(['--approve','WORKSPACE','open','/tmp/project','--write'],scan_ok=False)
        self.assertNotEqual(result.returncode,0);self.assertIn('project scan refused',result.stderr);self.assertNotIn('START',result.stdout)
    def test_ordinary_write_still_requires_interactive_consent(self):
        result=self.run_case(['open','/tmp/project','--write'])
        self.assertNotEqual(result.returncode,0);self.assertIn('Confirmation required',result.stderr);self.assertNotIn('START',result.stdout)
    def test_environment_cannot_grant_workspace_permission(self):
        result=self.run_case(['open','/tmp/project','--write'],environment={'approved_workspace':'1','APPROVED_WORKSPACE':'1','APPROVED_TOKEN':'WORKSPACE'})
        self.assertNotEqual(result.returncode,0);self.assertNotIn('START',result.stdout)
    def test_invalid_approved_ram_sizes_fail_before_initialization(self):
        for size in ['0','.24','65','1000']:
            with self.subTest(size=size):
                result=self.run_case(['--approve','WORKSPACE','open','/tmp/project','--ram',size])
                self.assertNotEqual(result.returncode,0)
                self.assertNotIn('INIT',result.stdout)
                self.assertIn('between 0.25 and 64',result.stderr)
    def test_interactive_bare_ram_keeps_documented_two_gib_default(self):
        result=self.run_case(['open','/tmp/project','--ram'])
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('access=ro:storage=ram:size=2',result.stdout)
    def test_native_ram_capacity_validation_remains_in_path(self):
        result=self.run_case(['--approve','WORKSPACE','open','/tmp/project','--ram','1000'])
        self.assertNotEqual(result.returncode,0);self.assertNotIn('START',result.stdout)

if __name__=='__main__':unittest.main()
