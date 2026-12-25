# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Windows login helper for the already installed private semantic-search service."""
import argparse
from pathlib import Path
from pmsetup.system import Locations, read_json, digest
from pmsetup.engine import Engine, ENDPOINT
from pmsetup.downloads import ollama_request


def main():
    p=argparse.ArgumentParser();p.add_argument('--data',required=True);a=p.parse_args()
    loc=Locations.current(data=Path(a.data));state=read_json(loc.state_file)
    executable=Path(state.get('ollama_managed_executable',''))
    if not executable.is_file() or loc.data/'ollama' not in executable.parents:
        return
    if digest(executable)!=state.get('ollama_executable_sha256'):
        return
    try:ollama_request(ENDPOINT,'version',timeout=2)
    except OSError:Engine(loc).start_ollama(str(executable))


if __name__=='__main__':main()
