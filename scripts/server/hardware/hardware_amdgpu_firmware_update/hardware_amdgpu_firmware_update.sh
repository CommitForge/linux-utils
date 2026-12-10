#!/usr/bin/env bash
# Distribution-managed firmware only. No raw firmware copy or repository checkout.
set -euo pipefail
exec python3 - "$@" <<'PY'
import argparse
import json
import os
import re
import subprocess
import sys

PACKAGES = ('linux-firmware', 'firmware-amd-graphics')
ENV = {**os.environ, 'LC_ALL': 'C', 'LANG': 'C'}


def run(*command):
    result = subprocess.run(command, env=ENV, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError(f'{command[0]} failed (exit {result.returncode}); no update started')
    if len(result.stdout) > 1024 * 1024:
        raise ValueError('Package tool output exceeded the limit')
    return result.stdout


def installed(package):
    result = subprocess.run(('dpkg-query', '-W', '-f=${db:Status-Status}\t${Version}', package),
                            env=ENV, capture_output=True, text=True, timeout=10)
    fields = result.stdout.split('\t')
    return fields[1].strip() if result.returncode == 0 and len(fields) == 2 and fields[0] == 'installed' else None


def version(value):
    if not value or len(value) > 200 or not re.fullmatch(r'[0-9][A-Za-z0-9.+:~\-]*', value):
        raise ValueError('Missing or invalid package version')
    return value


def plan(package=None):
    choices = [(p, installed(p)) for p in (PACKAGES if package is None else (package,))]
    choices = [(p, v) for p, v in choices if v]
    if len(choices) != 1:
        raise ValueError('Select one already installed firmware package with --package; unsupported systems require their distribution updater')
    package, current = choices[0]
    current = version(current)
    policy = run('apt-cache', 'policy', package)
    candidates = re.findall(r'^\s*Candidate:\s*(\S+)\s*$', policy, re.M)
    if len(candidates) != 1:
        raise ValueError('No unambiguous APT candidate; review package sources and refresh indexes separately')
    candidate = version(candidates[0])
    held = package in run('apt-mark', 'showhold').splitlines()
    comparison = subprocess.run(('dpkg', '--compare-versions', candidate, 'gt', current),
                                env=ENV, capture_output=True, timeout=10)
    if comparison.returncode not in (0, 1):
        raise ValueError('Could not compare package versions')
    state = 'held' if held else 'update_available' if comparison.returncode == 0 else 'current_or_newer'
    command = ['apt-get', '--only-upgrade', '--no-remove', '--no-install-recommends',
               '-o', 'APT::Get::Assume-Yes=false', 'install', package + '=' + candidate]
    simulation = run(command[0], '--simulate', *command[1:]) if state == 'update_available' else None
    return {'schemaVersion': 1, 'package': package, 'installed': current, 'candidate': candidate,
            'status': state, 'source': 'local APT indexes', 'indexFreshness': 'unknown',
            'resourceCheck': 'APT checks during installation; no capacity guarantee from this plan',
            'simulation': simulation, 'command': command}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Preview a distribution firmware package update. No direct firmware-file writes.')
    parser.add_argument('--package', choices=PACKAGES)
    parser.add_argument('--json', action='store_true', help='Read-only structured plan')
    parser.add_argument('--apply', action='store_true', help='Run APT interactively as root; requires reviewed candidate version')
    parser.add_argument('--expected-version', help='Candidate from a previous plan; required with --apply')
    args = parser.parse_args(argv)
    if args.apply and (args.json or not args.expected_version or not args.package):
        parser.error('--apply requires --package and --expected-version and cannot be combined with --json')
    if args.expected_version and not args.apply:
        parser.error('--expected-version is only valid with --apply')
    try:
        result = plan(args.package)
        if args.apply:
            if version(args.expected_version) != result['candidate']:
                raise ValueError('Candidate changed since review; obtain a new plan')
            if result['status'] != 'update_available':
                raise ValueError('No eligible update (held/current/newer package); no changes started')
            if os.geteuid() != 0:
                raise ValueError('Apply requires root; preview works without root')
            if not sys.stdout.isatty():
                raise ValueError('Apply requires an interactive terminal for APT confirmation')
            print(f"Updating {result['package']}: {result['installed']} -> {result['candidate']}", flush=True)
            # Never assume yes, force a downgrade, remove packages, or override authentication.
            with open('/dev/tty', 'r') as terminal:
                os.dup2(terminal.fileno(), 0)
            os.execvpe('apt-get', result['command'], ENV)
        if args.json:
            print(json.dumps(result))
        else:
            print(f"{result['package']}: {result['installed']} -> {result['candidate']} [{result['status']}]")
            print('Source: local APT indexes; freshness unknown. Refresh indexes separately before reviewing an update.')
            if result['simulation']:
                print(result['simulation'].rstrip())
                print('After reviewing the simulation, run as root in a terminal:')
                print(f"  bash hardware_amdgpu_firmware_update.sh --apply --package {result['package']} --expected-version {result['candidate']}")
        return 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f'Error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
PY
