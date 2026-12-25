# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Use the retained engine's offline adapter tool; optionally export a new plugin.

No settings, import, trust approval or database calls are made by this front door.
Run update/rollback without --apply to inspect first; applying also needs the
engine tool's explicit --quiesced assertion after callers have actually stopped.
"""
import argparse
import json
from pathlib import Path
import sys
import os
# 6.6.6 (F22): agents often start Python with -I, which leaves this script's own folder
# off sys.path; Setup's package sits beside it.
_APP_FOLDER = os.path.dirname(os.path.abspath(__file__))
if _APP_FOLDER not in sys.path:
    sys.path.insert(0, _APP_FOLDER)
from pmsetup import VERSION,ENGINE_VERSION
from pmsetup.system import Locations,SetupError,plain,run,digest


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path)
    parser.add_argument('--export-plugin',type=Path,help='Write a fresh reviewable ZIP; does not import it into Claude.')
    parser.add_argument('engine_args',nargs=argparse.REMAINDER)
    args=parser.parse_args(argv)
    try:
        if ENGINE_VERSION!='8.3.1':raise ValueError('This command requires the installed 8.3.1 runtime.')
        loc=Locations.current(data=args.data_dir)
        if args.export_plugin:
            if args.engine_args:raise ValueError('Export separately after the repair has committed.')
            from pmsetup.cowork_plugin import package
            output=plain(args.export_plugin)
            if not output.is_absolute() or output.exists():raise ValueError('Select a new absolute output file; existing artifacts are preserved.')
            raw=package(loc)
            with output.open('xb') as stream:stream.write(raw);stream.flush()
            print(json.dumps({'ok':True,'path':str(output),'sha256':digest(output),
                'requires_human_plugin_reimport':True,'host_permissions_approved':False,'stores_opened':False}));return 0
        label={'mac':'MAC','linux':'LINUX'}.get(loc.platform_key,'WINDOWS')
        package_root=plain(loc.release/'package'/(label+'_Project_Memory_'+VERSION))
        check=run([loc.interpreter,'-B',package_root/'VERIFY-PACKAGE.py'],timeout=60)
        if check.returncode:raise ValueError('The retained engine package failed its integrity check.')
        arguments=args.engine_args
        if arguments[:1]==['--']:arguments=arguments[1:]
        if not arguments:raise ValueError('Select update, rollback or status and an exact target.')
        result=run([loc.interpreter,'-B',package_root/'ADAPTER-UPDATE.py',*arguments],timeout=120)
        sys.stdout.write(result.stdout);sys.stderr.write(result.stderr);return result.returncode
    except (OSError,ValueError,SetupError) as error:
        print(json.dumps({'ok':False,'code':'ADAPTER_SETUP_REFUSED','message':str(error),'stores_opened':False}));return 1


if __name__=='__main__':raise SystemExit(main())
