#!/usr/bin/env python3
"""Offline regression tests. No Docker services or real editor are started.

Run: python3 /tmp/restrict-agent-work/test-restrict-agent.py [--script PATH]
The project scanner is exercised with explicit temporary paths; the host HOME
and real VS Code profile are never reassigned or written.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest


parser = argparse.ArgumentParser()
parser.add_argument("--script", type=Path, default=Path(__file__).with_name("restrict-agent.sh"))
args, unittest_args = parser.parse_known_args()
SCRIPT = args.script.resolve()


class RestrictedWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="restrict-agent-test-")
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.source = SCRIPT.read_text()
        self.prefix = re.split(r"^cmd=\$\{1:-menu\}", self.source, maxsplit=1, flags=re.M)[0]
        self.assertNotEqual(self.source, self.prefix, "Could not locate final command dispatch")
        self.test_home = self.root / "test-home"
        self.test_home.mkdir()
        self.project = self.test_home / "projects" / "selected"
        self.project.mkdir(parents=True)
        self.scripts = self.test_home / "manager"
        self.scripts.mkdir()
        self.state = self.test_home / ".state"
        self.profile = self.test_home / ".editor-profile"

    def bash(self, snippet, *, env=None):
        harness = self.root / "harness.sh"
        harness.write_text(self.prefix + "\n" + snippet + "\n")
        return subprocess.run(
            ["bash", str(harness)],
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )

    def scan(self, project=None):
        match = re.search(
            r'python3 - "\$project" "\$HOME" "\$HERE" "\$STATE" "\$PROFILE" <<\'PY\'\n(.*?)\nPY',
            self.source,
            re.S,
        )
        self.assertIsNotNone(match, "Could not find embedded project scanner")
        return subprocess.run(
            [sys.executable, "-", str(project or self.project), str(self.test_home),
             str(self.scripts), str(self.state), str(self.profile)],
            input=match[1], text=True, capture_output=True, timeout=15,
        )

    def prepare_copy(self, project=None):
        match = re.search(r"<<'PYCLEAN'\n(.*?)\nPYCLEAN", self.source, re.S)
        self.assertIsNotNone(match, "Could not find independent working-copy helper")
        return subprocess.run(
            [sys.executable, "-", str(project or self.project), str(self.test_home),
             str(self.scripts), str(self.state), str(self.profile)],
            input=match[1], text=True, capture_output=True, timeout=15,
        )

    def source_snapshot(self):
        """Record source contents and metadata without opening symlinks or pipes."""
        snapshot = {}
        for root, dirs, names in os.walk(self.project, followlinks=False):
            for name in dirs + names:
                candidate = Path(root) / name
                meta = candidate.lstat()
                data = candidate.read_bytes() if stat.S_ISREG(meta.st_mode) else None
                link = os.readlink(candidate) if stat.S_ISLNK(meta.st_mode) else None
                snapshot[str(candidate.relative_to(self.project))] = (
                    meta.st_mode, meta.st_ino, meta.st_nlink, meta.st_mtime_ns, data, link,
                )
        return snapshot

    def node_block(self, delimiter, *, expect_failure=False, **scenario):
        """Evaluate embedded Node using an in-memory filesystem and process."""
        match = re.search(r"<<'" + delimiter + r"'\n(.*?)\n" + delimiter, self.source, re.S)
        self.assertIsNotNone(match, f"Could not find {delimiter} embedded Node")
        runner = r"""
const realfs=require('fs'),vm=require('vm'),path=require('path');
const input=JSON.parse(realfs.readFileSync(0,'utf8'));
const files={...(input.files||{})},dirs={'/':[],'/home':[],'/home/node':[],...(input.dirs||{})};
const writes={},reads=[],out=[],err=[],stats=input.stats||{};
const descriptors=new Map();let nextFd=10;
const error=(message,code)=>Object.assign(Error(message),{code});
const fs={
 constants:{O_RDONLY:0,O_WRONLY:1,O_CREAT:64,O_NOFOLLOW:131072,O_NONBLOCK:2048},
 existsSync:p=>Object.hasOwn(files,p)||Object.hasOwn(dirs,p),
 lstatSync:p=>{if(!Object.hasOwn(files,p)&&!Object.hasOwn(dirs,p))throw error('Missing '+p,'ENOENT');
  return {isFile:()=>Object.hasOwn(files,p)&&!stats[p]?.symlink&&!stats[p]?.special,
   isSymbolicLink:()=>!!stats[p]?.symlink,isDirectory:()=>Object.hasOwn(dirs,p),
   nlink:stats[p]?.nlink??1,size:Buffer.byteLength(files[p]||'')};},
 statSync:p=>fs.lstatSync(p),
 openSync:(p,flags,mode)=>{if(stats[p]?.symlink)throw error('Unsafe '+p,'ELOOP');
   if(!Object.hasOwn(files,p)){if(flags&fs.constants.O_CREAT)files[p]='';else throw error('Missing '+p,'ENOENT');}
   const fd=nextFd++;descriptors.set(fd,{path:p,mode:mode??0o600});return fd;},
 fstatSync:fd=>fs.lstatSync(descriptors.get(fd).path),
 fchmodSync:(fd,mode)=>{descriptors.get(fd).mode=mode;},
 ftruncateSync:(fd,n)=>{const p=descriptors.get(fd).path;files[p]=files[p].slice(0,n);},
 readSync:(fd,buffer,offset,length,position)=>{const p=descriptors.get(fd).path;reads.push(p);
   return Buffer.from(files[p]).copy(buffer,offset,position,position+length);},
 closeSync:fd=>descriptors.delete(fd),
 readFileSync:(p,encoding)=>{reads.push(p);if(!Object.hasOwn(files,p))throw Error('Missing '+p);return files[p];},
 readdirSync:p=>dirs[p]||[],
 mkdirSync:p=>{dirs[p]??=[];},
 writeFileSync:(target,data,options)=>{const descriptor=typeof target==='number'?descriptors.get(target):null;
   const p=descriptor?descriptor.path:target;files[p]=String(data);
   writes[p]={data:String(data),options:descriptor?{mode:descriptor.mode}:options};}
};
const process={argv:input.argv||['node','-','/host/chosen/project'],env:input.env||{},
 getuid:()=>input.uid??1000,
 kill:pid=>{if(!(input.livePids||[]).includes(pid))throw Error('Missing PID');},
 exitCode:0,exit:code=>{process.exitCode=code;throw {exited:true};}};
let failure;
try{vm.runInNewContext(input.code,{require:n=>n==='fs'?fs:n==='path'?path:n==='net'?{}:null,
 process,Buffer,console:{log:(...v)=>out.push(v.join(' ')),error:(...v)=>err.push(v.join(' '))}}, {timeout:1000});}
catch(e){if(!e.exited){failure=String(e);process.exitCode=1;}}
console.log(JSON.stringify({code:process.exitCode,out,err,writes,reads,failure}));
"""
        result = subprocess.run(
            ["node", "-e", runner], input=json.dumps({"code": match[1], **scenario}),
            text=True, capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        evaluated = json.loads(result.stdout)
        if not expect_failure:
            self.assertIsNone(evaluated.get("failure"), evaluated)
        return evaluated

    def remote_session(self, *, folder="/workspace", provider="ollama", live=True,
                       proc="node\0/home/node/.vscode-server/bin/test/extensionHost\0"):
        root = "/home/node/.cline/data/sessions"
        session = {"status": "running", "pid": 123, "workspace_root": folder,
                   "provider": provider, "model": "fake-test-model"}
        return {"files": {root + "/session/session.json": json.dumps(session),
                          "/proc/123/cmdline": proc},
                "dirs": {root: ["session"]}, "livePids": [123] if live else []}

    def remote_config_on_temporary_filesystem(self):
        """Use actual Node descriptor operations, redirecting its entire home to /tmp."""
        match = re.search(r"<<'PYNODE'\n(.*?)\nPYNODE", self.source, re.S)
        self.assertIsNotNone(match)
        home = self.root / "container-home"
        program = match[1].replace("/home/node", str(home))
        result = subprocess.run(
            ["node", "-", "fake-local-model", "8192"], input=program,
            text=True, capture_output=True, timeout=5,
        )
        return result, home

    def assert_rejected(self, result, reason):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stdout + result.stderr)

    def test_project_scan_accepts_independent_project_and_preserves_files(self):
        source = self.project / "example.py"
        source.write_text("print('test')\n")
        before = source.read_bytes()
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(source.read_bytes(), before)

    def test_project_scan_accepts_internal_relative_symlink(self):
        (self.project / "target").write_text("example")
        (self.project / "link").symlink_to("target")
        result = self.scan()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_project_scan_rejects_whole_home(self):
        self.assert_rejected(self.scan(self.test_home), "one project subdirectory")

    def test_project_scan_rejects_outside_home(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.assert_rejected(self.scan(outside), "one project subdirectory")

    def test_project_scan_rejects_manager_overlap(self):
        self.assert_rejected(self.scan(self.scripts), "overlaps manager")

    def test_project_scan_rejects_hidden_selected_directory(self):
        hidden = self.test_home / ".hidden"
        hidden.mkdir()
        self.assert_rejected(self.scan(hidden), "Hidden/system")

    def test_project_scan_rejects_credentials(self):
        for name in (".env", ".env.production", "credentials.json", "secret.pem"):
            with self.subTest(name=name):
                candidate = self.project / name
                candidate.write_text("fake test data")
                self.assert_rejected(self.scan(), "Potential credential")
                candidate.unlink()

    def test_project_scan_rejects_external_symlink(self):
        (self.project / "outside").symlink_to(self.root)
        self.assert_rejected(self.scan(), "External/absolute symlink")

    def test_project_scan_rejects_absolute_internal_symlink(self):
        (self.project / "target").write_text("example")
        (self.project / "absolute").symlink_to(self.project / "target")
        self.assert_rejected(self.scan(), "External/absolute symlink")

    def test_project_scan_rejects_hardlinks(self):
        target = self.root / "outside-file"
        target.write_text("example")
        os.link(target, self.project / "linked")
        self.assert_rejected(self.scan(), "Hard-linked file")

    def test_project_scan_rejects_pipe(self):
        os.mkfifo(self.project / "pipe")
        self.assert_rejected(self.scan(), "Socket, pipe or device")

    def test_prepare_copy_preserves_current_source_and_excludes_private_material(self):
        source = self.project / "src/main.py"
        source.parent.mkdir()
        source.write_text("print('current worktree edit, including uncommitted content')\n")
        executable = self.project / "run.sh"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o751)
        for template in (".env.example", ".env.sample", ".env.template", "app.template.properties"):
            (self.project / template).write_text("PLACEHOLDER=value\n")
        for directory in (".aws", ".git", "target", "node_modules"):
            private_dir = self.project / directory
            private_dir.mkdir()
            (private_dir / "private-data").write_text("fake excluded data")
        for name in (".env", "private.properties", "secret.pem"):
            (self.project / name).write_text("fake excluded material")
        (self.project / "relative-link").symlink_to("src/main.py")
        (self.project / "external-link").symlink_to(self.root)
        (self.project / "linked-directory").symlink_to("src", target_is_directory=True)
        os.mkfifo(self.project / "pipe")
        # A hard-linked source is copied as independent data rather than retained as a link.
        os.link(source, self.project / "hardlinked-source.py")
        before = self.source_snapshot()

        result = self.prepare_copy()
        self.assertEqual(result.returncode, 0, result.stderr)
        destination = Path(result.stdout.strip())
        expected_base = self.test_home / "Projects/ai-workspaces"
        self.assertEqual(destination.parent, expected_base)
        self.assertNotEqual(destination, self.project)
        self.assertEqual(self.source_snapshot(), before, "Preparing a copy must not write to original source")
        self.assertEqual((destination / "src/main.py").read_bytes(), source.read_bytes())
        self.assertNotEqual((destination / "src/main.py").stat().st_ino, source.stat().st_ino)
        self.assertEqual((destination / "src/main.py").stat().st_nlink, 1)
        self.assertEqual((destination / "hardlinked-source.py").stat().st_nlink, 1)
        self.assertTrue((destination / "run.sh").stat().st_mode & 0o111)
        for template in (".env.example", ".env.sample", ".env.template", "app.template.properties"):
            self.assertEqual((destination / template).read_bytes(), (self.project / template).read_bytes())
        omitted = (".aws", ".git", ".env", "private.properties", "secret.pem", "target", "node_modules",
                   "relative-link", "external-link", "linked-directory", "pipe")
        for name in omitted:
            self.assertFalse(os.path.lexists(destination / name), name)
        manifest = json.loads((destination / "AI-COPY-ORIGIN.json").read_text())
        self.assertEqual(manifest["source"], str(self.project))
        self.assertEqual(manifest["files"], 7)
        for name in omitted:
            self.assertIn(name, [entry.rstrip("/") for entry in manifest["excluded"]])
        self.assertIn("no automatic sync", manifest["synchronization"])
        self.assertIn("review file contents", manifest["coverage"])
        self.assertEqual(self.scan(destination).returncode, 0)
        (destination / "src/main.py").write_text("copy-only edit\n")
        self.assertEqual(self.source_snapshot(), before, "Editing an independent copy must not affect original source")

    def test_prepare_copy_rejects_working_copy_storage_overlap(self):
        base = self.test_home / "Projects/ai-workspaces"
        source = base / "existing"
        source.mkdir(parents=True)
        (source / "example.py").write_text("original")
        for candidate in (base, source, self.test_home / "Projects", self.scripts):
            with self.subTest(candidate=candidate):
                result = self.prepare_copy(candidate)
                self.assert_rejected(result, "overlaps private agent state or working-copy storage")
        self.assertEqual(list(base.iterdir()), [source])
        self.assertEqual((source / "example.py").read_text(), "original")

    def test_prepare_copy_rejects_symlinked_destination_parent(self):
        outside = self.root / "outside-copy-storage"
        outside.mkdir()
        (self.test_home / "Projects").symlink_to(outside, target_is_directory=True)
        result = self.prepare_copy()
        self.assert_rejected(result, "Unsafe working-copy parent")
        self.assertEqual(list(outside.iterdir()), [])

    def prepare_profile(self):
        return self.bash(f"PROFILE={shlex.quote(str(self.profile))}\nprofile_prepare")

    def test_profile_requires_remote_cline_and_disables_forwarding(self):
        result = self.prepare_profile()
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads((self.profile / "user-data/User/settings.json").read_text())
        self.assertEqual(config["remote.extensionKind"]["saoudrizwan.claude-dev"], ["workspace"])
        for setting in ("remote.autoForwardPorts", "remote.restoreForwardedPorts",
                        "dev.containers.copyGitConfig", "dev.containers.dockerCredentialHelper",
                        "dev.containers.githubCLILoginWithToken", "git.enabled",
                        "git.terminalAuthentication", "git.useIntegratedAskPass"):
            self.assertIs(config[setting], False, setting)
        self.assertEqual(config["dev.containers.gitCredentialHelperConfigLocation"], "none")
        self.assertEqual((self.profile / "empty.gitconfig").read_text(), "")

    def test_profile_preserves_unrelated_preferences(self):
        self.assertEqual(self.prepare_profile().returncode, 0)
        config_path = self.profile / "user-data/User/settings.json"
        config = json.loads(config_path.read_text())
        config["editor.fontSize"] = 19
        config_path.write_text(json.dumps(config))
        result = self.prepare_profile()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(config_path.read_text())["editor.fontSize"], 19)

    def test_profile_rejects_settings_symlink(self):
        self.assertEqual(self.prepare_profile().returncode, 0)
        outside = self.root / "outside-settings.json"
        outside.write_text('{"untouched":true}')
        config_path = self.profile / "user-data/User/settings.json"
        config_path.unlink()
        config_path.symlink_to(outside)
        self.assert_rejected(self.prepare_profile(), "settings symlink")
        self.assertEqual(outside.read_text(), '{"untouched":true}')

    def editor_run(self, verify=True):
        bindir = self.root / "bin"
        bindir.mkdir()
        log = self.root / "editor.json"
        trace = self.root / "verified"
        code = bindir / "code"
        code.write_text(
            "#!/usr/bin/python3\nimport json,os,sys\n"
            f"with open({str(log)!r},'w') as f:\n"
            " json.dump({'args':sys.argv[1:],'env':dict(os.environ)},f)\n"
        )
        code.chmod(0o700)
        env = dict(os.environ)
        env["PATH"] = str(bindir) + os.pathsep + env["PATH"]
        # Entirely fabricated secrets detect unintended inheritance.
        env["AWS_SECRET_ACCESS_KEY"] = "fake-test-secret"
        env["SSH_AUTH_SOCK"] = "/fake-test/ssh.sock"
        env["VSCODE_IPC_HOOK_CLI"] = "/fake-test/host-editor.sock"
        snippet = f"""
PROFILE={shlex.quote(str(self.profile))}
verify_workspace(){{ {'printf checked > ' + shlex.quote(str(trace)) if verify else 'return 1'}; }}
owned(){{ printf '%064d\\n' 0; }}
prepare_extensions(){{ :; }}
prepare_remote_editor(){{ :; }}
project_check(){{ :; }}
check_workspace(){{ :; }}
D(){{ case "$*" in *Running*) printf 'true\\n';; *Name*) printf '/mint-local-ai-test-workspace\\n';; *) printf 'true\\n';; esac; }}
editor
"""
        return self.bash(snippet, env=env), log, trace

    def test_editor_launch_attaches_to_only_workspace(self):
        result, log, trace = self.editor_run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(trace.is_file(), "Editor launch must verify the container first")
        recorded = json.loads(log.read_text())
        argv = recorded["args"]
        self.assertIn("--folder-uri", argv, "Blank host windows leave Cline unrestricted")
        uri = argv[argv.index("--folder-uri") + 1]
        prefix = "vscode-remote://attached-container+"
        self.assertTrue(uri.startswith(prefix), uri)
        authority, folder = uri[len(prefix):].split("/", 1)
        attached = json.loads(bytes.fromhex(authority).decode())
        self.assertIn("containerName", attached)
        self.assertEqual(folder, "workspace")
        self.assertEqual(attached.get("settings", {}).get("host"), "unix:///var/run/docker.sock")
        self.assertIn("--user-data-dir", argv)
        self.assertIn("--extensions-dir", argv)
        for name in ("AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK", "VSCODE_IPC_HOOK_CLI"):
            self.assertNotIn(name, recorded["env"])

    def test_editor_refuses_unverified_workspace(self):
        result, log, _ = self.editor_run(verify=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(log.exists(), "Failed verification must prevent editor launch")

    def test_info_warns_that_current_host_cline_is_unrestricted(self):
        result = self.bash("info")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout.lower(), r"(?:host|normal|current).*?(?:unrestricted|unaffected|not restricted|untouched)")
        self.assertRegex(result.stdout.lower(), r"(?:remote|container).*cline|cline.*(?:remote|container)")

    def test_runtime_without_session_is_not_verified(self):
        result = self.node_block("PYCHECK")
        self.assertEqual(result["code"], 3, result)
        self.assertIn("NOT VERIFIED", "\n".join(result["err"]))
        self.assertNotIn("active Cline", "\n".join(result["out"]))

    def test_runtime_accepts_only_live_container_side_ollama_session(self):
        result = self.node_block("PYCHECK", **self.remote_session())
        self.assertEqual(result["code"], 0, result)
        self.assertIn("active Cline runs inside Docker at /workspace", "\n".join(result["out"]))

    def test_runtime_accepts_workspace_subdirectory(self):
        result = self.node_block("PYCHECK", **self.remote_session(folder="/workspace/src"))
        self.assertEqual(result["code"], 0, result)

    def test_runtime_rejects_host_cwd_and_workspace_prefix_collision(self):
        for folder in ("/host/chosen/project", "/workspace-other"):
            with self.subTest(folder=folder):
                result = self.node_block("PYCHECK", **self.remote_session(folder=folder))
                self.assertEqual(result["code"], 3, result)
                self.assertNotIn("active Cline", "\n".join(result["out"]))

    def test_runtime_rejects_stale_session_pid(self):
        result = self.node_block("PYCHECK", **self.remote_session(live=False))
        self.assertEqual(result["code"], 3, result)

    def test_runtime_rejects_special_symlink_and_oversized_session_files(self):
        session = "/home/node/.cline/data/sessions/session/session.json"
        for stat in ({"special": True}, {"symlink": True}, {"oversized": True}):
            with self.subTest(stat=stat):
                scenario = self.remote_session()
                scenario["stats"] = {session: stat}
                if stat.get("oversized"):
                    scenario["files"][session] += " " * 65537
                result = self.node_block("PYCHECK", **scenario)
                self.assertEqual(result["code"], 3, result)
                self.assertNotIn("active Cline", "\n".join(result["out"]))
                self.assertNotIn(session, result["reads"], "Unsafe session must be rejected before reading")

    def test_runtime_rejects_host_extension_process(self):
        result = self.node_block("PYCHECK", **self.remote_session(proc="node\0/home/user/.vscode/extensions/cline\0"))
        self.assertEqual(result["code"], 3, result)

    def test_runtime_rejects_other_provider(self):
        result = self.node_block("PYCHECK", **self.remote_session(provider="openai"))
        self.assertEqual(result["code"], 3, result)

    def test_runtime_rejects_root(self):
        result = self.node_block("PYCHECK", uid=0)
        self.assertEqual(result["code"], 1, result)
        self.assertIn("run as root", "\n".join(result["err"]))

    def test_runtime_rejects_host_paths_and_docker_socket(self):
        for path in ("/var/run/docker.sock", "/run/docker.sock", "/host/chosen/project"):
            with self.subTest(path=path):
                result = self.node_block("PYCHECK", files={path: "fake test file"})
                self.assertEqual(result["code"], 1, result)
                self.assertIn("Unexpected host access", "\n".join(result["err"]))

    def test_runtime_rejects_credential_forwarding(self):
        for name in ("SSH_AUTH_SOCK", "GIT_ASKPASS", "SSH_ASKPASS"):
            with self.subTest(name=name):
                result = self.node_block("PYCHECK", env={name: "/fake-test/helper"})
                self.assertEqual(result["code"], 1, result)
                self.assertIn("Credential forwarding", "\n".join(result["err"]))

    def test_remote_config_uses_generated_local_defaults(self):
        result = self.node_block("PYNODE", argv=["node", "-", "fake-local-model", "8192"])
        self.assertEqual(result["code"], 0, result)
        writes = result["writes"]
        self.assertTrue(writes)
        for filename, record in writes.items():
            self.assertTrue(filename.startswith("/home/node/"), filename)
            self.assertEqual(record["options"]["mode"], 0o600)
        state = json.loads(writes["/home/node/.cline/data/globalState.json"]["data"])
        self.assertEqual(state["planModeApiProvider"], "ollama")
        self.assertEqual(state["actModeApiProvider"], "ollama")
        self.assertEqual(state["planModeOllamaModelId"], "fake-local-model")
        self.assertEqual(state["actModeOllamaModelId"], "fake-local-model")
        self.assertEqual(state["ollamaBaseUrl"], "http://ai-api:11434")
        self.assertEqual(state["ollamaApiOptionsCtxNum"], "8192")
        self.assertEqual(state["telemetrySetting"], "disabled")
        self.assertFalse(state["autoApprovalSettings"]["enabled"])
        self.assertTrue(all(not allowed for allowed in state["autoApprovalSettings"]["actions"].values()))
        for key in ("hooksEnabled", "multiRootEnabled", "openTelemetryEnabled"):
            self.assertIs(state[key], False, key)
        mcp = json.loads(writes["/home/node/.cline/data/settings/cline_mcp_settings.json"]["data"])
        self.assertEqual(mcp, {"mcpServers": {}})
        self.assertNotIn("secrets.json", "\n".join(writes))
        self.assertEqual(result["reads"], [], "Fresh setup must not read any host state")

    def test_remote_reconnect_preserves_container_approval_preferences(self):
        state_path = "/home/node/.cline/data/globalState.json"
        approvals = {"version": 29, "enabled": True, "maxRequests": 200,
                     "actions": {"readFiles": True, "editFiles": True,
                                 "executeAllCommands": True, "useMcp": False}}
        result = self.node_block("PYNODE", argv=["node", "-", "new-local-model", "65536"],
                                 files={state_path: json.dumps({"autoApprovalSettings": approvals})})
        state = json.loads(result["writes"][state_path]["data"])
        self.assertEqual(state["autoApprovalSettings"], approvals)
        self.assertEqual(state["actModeOllamaModelId"], "new-local-model")
        self.assertEqual(state["ollamaBaseUrl"], "http://ai-api:11434")
        self.assertFalse(state["hooksEnabled"])
        mcp_path = "/home/node/.cline/data/settings/cline_mcp_settings.json"
        self.assertEqual(json.loads(result["writes"][mcp_path]["data"]), {"mcpServers": {}})

    def test_reopening_preserves_only_validated_local_reasoning_preferences(self):
        provider_path = "/home/node/.cline/data/settings/providers.json"
        for reasoning in ({"enabled": False}, {"enabled": True, "effort": "low", "budgetTokens": 2048}):
            with self.subTest(reasoning=reasoning):
                prior = {"providers": {"ollama": {"settings": {
                    "reasoning": {**reasoning, "unknown": "discard"},
                    "apiKey": "synthetic-secret", "headers": {"Authorization": "synthetic"},
                    "baseUrl": "http://untrusted.invalid"}}}}
                result = self.node_block("PYNODE", argv=["node", "-", "local", "65536"],
                                         files={provider_path: json.dumps(prior)})
                settings = json.loads(result["writes"][provider_path]["data"])["providers"]["ollama"]["settings"]
                self.assertEqual(settings["reasoning"], reasoning)
                self.assertEqual(settings["baseUrl"], "http://ai-api:11434")
                self.assertNotIn("apiKey", settings)
                self.assertNotIn("headers", settings)

    def test_reopening_discards_malformed_reasoning_fields(self):
        provider_path = "/home/node/.cline/data/settings/providers.json"
        for reasoning in ([], "invalid", {"enabled": "true", "effort": "arbitrary", "budgetTokens": -1},
                          {"budgetTokens": 65537}, {"budgetTokens": 1.5}):
            with self.subTest(reasoning=reasoning):
                prior = {"providers": {"ollama": {"settings": {"reasoning": reasoning}}}}
                result = self.node_block("PYNODE", argv=["node", "-", "local", "65536"],
                                         files={provider_path: json.dumps(prior)})
                settings = json.loads(result["writes"][provider_path]["data"])["providers"]["ollama"]["settings"]
                self.assertNotIn("reasoning", settings)

    def test_invalid_prior_approval_preferences_fall_back_to_off(self):
        state_path = "/home/node/.cline/data/globalState.json"
        result = self.node_block("PYNODE", argv=["node", "-", "local", "65536"],
                                 files={state_path: json.dumps({"autoApprovalSettings": "invalid"})})
        state = json.loads(result["writes"][state_path]["data"])
        self.assertFalse(state["autoApprovalSettings"]["enabled"])

    def test_remote_config_refuses_symlink_state_file(self):
        state = "/home/node/.cline/data/globalState.json"
        result = self.node_block("PYNODE", expect_failure=True, argv=["node", "-", "fake-local-model", "8192"],
                                 files={state: "{}"}, stats={state: {"symlink": True}})
        self.assertEqual(result["code"], 1, result)
        self.assertIn("Unsafe editor state file", result["failure"])
        self.assertEqual(result["writes"], {})
        self.assertNotIn(state, result["reads"], "Unsafe existing state must be rejected before reading")

    def test_remote_config_actual_descriptor_writes_are_private(self):
        result, home = self.remote_config_on_temporary_filesystem()
        self.assertEqual(result.returncode, 0, result.stderr)
        state = home / ".cline/data/globalState.json"
        self.assertEqual(state.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(state.read_text())["ollamaBaseUrl"], "http://ai-api:11434")
        self.assertEqual(json.loads((home / ".cline/data/settings/cline_mcp_settings.json").read_text()),
                         {"mcpServers": {}})

    def test_remote_config_actual_fifo_is_rejected_without_blocking(self):
        state = self.root / "container-home/.cline/data/globalState.json"
        state.parent.mkdir(parents=True)
        os.mkfifo(state)
        result, _ = self.remote_config_on_temporary_filesystem()
        self.assert_rejected(result, "Unsafe editor state file")

    def test_remote_config_actual_ancestor_symlink_is_rejected(self):
        home = self.root / "container-home"
        home.mkdir()
        outside = self.root / "outside-state"
        outside.mkdir()
        (home / ".cline").symlink_to(outside, target_is_directory=True)
        result, _ = self.remote_config_on_temporary_filesystem()
        self.assert_rejected(result, "Unsafe editor state directory")
        self.assertEqual(list(outside.iterdir()), [])

    def test_remote_config_actual_hardlink_preserves_linked_file(self):
        outside = self.root / "outside-state.json"
        outside.write_text('{"preserved":true}')
        state = self.root / "container-home/.cline/data/globalState.json"
        state.parent.mkdir(parents=True)
        os.link(outside, state)
        result, _ = self.remote_config_on_temporary_filesystem()
        self.assert_rejected(result, "Unsafe editor state file")
        self.assertEqual(outside.read_text(), '{"preserved":true}')

    def test_remote_config_actual_oversized_state_is_rejected(self):
        state = self.root / "container-home/.cline/data/globalState.json"
        state.parent.mkdir(parents=True)
        state.write_text(" " * (1024 * 1024 + 1))
        result, _ = self.remote_config_on_temporary_filesystem()
        self.assert_rejected(result, "Editor state file is too large")


    def wizard_storage(self, storage_choice, capacity=""):
        trace = self.root / "launch-arguments"
        launcher = self.root / "capture-launch.sh"
        launcher.write_text("#!/bin/bash\nprintf '%s\\n' \"$@\" > " + shlex.quote(str(trace)) + "\n")
        helper = SCRIPT.with_name("agent-workspace.py")
        answers = ["1", str(self.project), "2", storage_choice]
        if storage_choice == "1":
            answers.append(capacity)
        answers.append("y")
        snippet = f'''SELF={shlex.quote(str(launcher))}
STATE={shlex.quote(str(self.state))}
saved_workspace(){{ return 1; }}
project_check(){{ return 0; }}
workspace_tool(){{ if [[ $1 == preference ]]; then printf '2\\n'; else python3 {shlex.quote(str(helper))} "$@"; fi; }}
configure_wizard <<'WIZARDANSWERS'
{chr(10).join(answers)}
WIZARDANSWERS'''
        result = self.bash(snippet)
        return result, trace.read_text().splitlines() if trace.exists() else []

    def test_ram_wizard_defaults_to_two_gib_and_defers_real_writes(self):
        result, arguments = self.wizard_storage("1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments, ["open", str(self.project), "--write", "--ram", "2"])
        self.assertIn("Finish and sync only", result.stdout)
        self.assertFalse(any(self.project.iterdir()))

    def test_ram_wizard_accepts_custom_capacity(self):
        result, arguments = self.wizard_storage("1", "4")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments[-2:], ["--ram", "4"])

    def test_ram_wizard_rejects_invalid_capacity_before_launch(self):
        result, arguments = self.wizard_storage("1", "NaN")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(arguments, [])

    def test_direct_project_storage_is_still_available(self):
        result, arguments = self.wizard_storage("2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments, ["open", str(self.project), "--write"])


    def test_finish_leaves_an_unrelated_direct_editor_running(self):
        trace = self.root / "finish-trace"
        result = self.bash(f'''workspace_tool(){{ printf 'synced\\n' > {shlex.quote(str(trace))}; }}
exists(){{ return 0; }}
D(){{ printf 'another-volume\\n'; }}
stop_workspace(){{ printf 'stopped\\n' >> {shlex.quote(str(trace))}; }}
finish_project finish''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(trace.read_text(), "synced\n")

    def test_finish_stops_only_its_ram_editor_after_sync(self):
        trace = self.root / "finish-trace"
        result = self.bash(f'''workspace_tool(){{ printf 'synced\\n' > {shlex.quote(str(trace))}; }}
exists(){{ return 0; }}
D(){{ printf '%s\\n' "$BASE-project-ram"; }}
stop_workspace(){{ printf 'stopped\\n' >> {shlex.quote(str(trace))}; }}
finish_project finish''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(trace.read_text(), "synced\nstopped\n")

    def test_failed_finish_does_not_stop_another_editor(self):
        trace = self.root / "finish-trace"
        result = self.bash(f'''workspace_tool(){{ return 1; }}
stop_workspace(){{ touch {shlex.quote(str(trace))}; }}
finish_project finish''')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(trace.exists())


class ProjectMountBoundaryTests(unittest.TestCase):
    def run_boundary(self, kind='bind', name='verified-ram', allowed='verified-ram', extra=False, recursive=False, ram_access='rw', mount_rw=True):
        source = SCRIPT.read_text()
        start = source.index('import sys,json\nw,r=json.load(sys.stdin)')
        end = source.index("\n' \"$NET\"", start)
        program = source[start:end]
        def container(networks):
            return {'Config': {'User': '1000:1000'}, 'HostConfig': {
                'Privileged': False, 'CapDrop': ['ALL'], 'SecurityOpt': ['no-new-privileges'],
                'RestartPolicy': {'Name': 'no'}, 'Memory': 1024, 'MemorySwap': 1024,
                'NanoCpus': 1000000000, 'Sysctls': {'net.ipv4.ip_forward': '0'},
            }, 'NetworkSettings': {'Networks': {x: {} for x in networks}}, 'Mounts': []}
        workspace, relay = container(['workspace-net']), container(['workspace-net', 'private-net'])
        workspace['Mounts'] = [{'Type': kind, 'Source': '/selected/project', 'Name': name,
                               'Destination': '/workspace', 'RW': mount_rw}]
        workspace['HostConfig']['Mounts'] = [{'BindOptions': {'NonRecursive': not recursive},
                                               'VolumeOptions': {'NoCopy': True}}]
        if extra:
            workspace['Mounts'].append({'Type': 'bind', 'Source': '/home', 'Destination': '/extra', 'RW': True})
        relay['HostConfig']['ReadonlyRootfs'] = True
        return subprocess.run([sys.executable, '-c', program, 'workspace-net', 'private-net',
                               '1000', '1000', allowed, ram_access], input=json.dumps([workspace, relay]),
                              capture_output=True, text=True, timeout=5)

    def test_selected_nonrecursive_bind_remains_supported(self):
        result = self.run_boundary()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_only_verified_ram_volume_is_accepted(self):
        result = self.run_boundary(kind='volume')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_readonly_ram_mount_is_accepted(self):
        result = self.run_boundary(kind='volume', ram_access='ro', mount_rw=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_ram_cannot_upgrade_readonly_approval_to_write(self):
        self.assertNotEqual(self.run_boundary(kind='volume', ram_access='ro').returncode, 0)

    def test_unknown_ram_volume_cannot_pass_as_project(self):
        result = self.run_boundary(kind='volume', name='different-volume')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unexpected RAM project volume', result.stderr)

    def test_ram_volume_without_host_verification_is_rejected(self):
        self.assertNotEqual(self.run_boundary(kind='volume', allowed='').returncode, 0)

    def test_ram_mode_never_allows_an_extra_host_folder(self):
        self.assertNotEqual(self.run_boundary(kind='volume', extra=True).returncode, 0)

    def test_recursive_host_mount_stays_rejected(self):
        self.assertNotEqual(self.run_boundary(recursive=True).returncode, 0)

    def test_unmanaged_tmpfs_cannot_bypass_ram_lifecycle(self):
        self.assertNotEqual(self.run_boundary(kind='tmpfs').returncode, 0)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]] + unittest_args, verbosity=2)
