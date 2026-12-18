#!/usr/bin/env python3
"""Fail closed unless the authenticated registry confirms this new tag is absent."""
import subprocess
import sys

EXPECTED = 'repo.cylo.net/teamspeak3:3.13.7-4'
# The released 3.13.7-2 image that this release builds on (see the Dockerfile).
BASE = 'repo.cylo.net/teamspeak3@sha256:890ddb400d21e9aa5b6d01f997194a1d9ce1e39ced865af02c7df5eed5270f92'
# The released 3.13.7-3 image (current default) that customers update from.
CURRENT = 'repo.cylo.net/teamspeak3@sha256:cef5be1685a15ebb5e4a88538446de8149b45093137dbc3b9cc4502e615aeef6'


def require_absent(image):
    if image != EXPECTED:
        raise RuntimeError('Unexpected image reference')
    known = subprocess.run(['docker', 'manifest', 'inspect', CURRENT], capture_output=True, text=True, timeout=90)
    if known.returncode:
        raise RuntimeError('Authenticated registry baseline read failed; state is indeterminate')
    result = subprocess.run(['docker', 'manifest', 'inspect', image], capture_output=True, text=True, timeout=90)
    if result.returncode == 0:
        raise RuntimeError('Release tag exists; refusing replacement')
    if result.stderr.strip() != 'no such manifest: ' + image:
        raise RuntimeError('Registry response is indeterminate; refusing publication')
    print('PASS registry: baseline readable and exact release tag definitively absent', flush=True)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: registry-check.py IMAGE')
    require_absent(sys.argv[1])
