"""Counterbalanced T3 fsmonitor trials on fresh remounted, device-counted APFS images."""
import argparse
import json
from pathlib import Path
import shutil
import resource
import tempfile
import time

from measure import configure, trial
from device_io import delta, flush, run
from volume import attach, capacity, counters


def cpu():
    rows = [resource.getrusage(w) for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    return sum(row.ru_utime + row.ru_stime for row in rows)


def sanitized(trial):
    for row in trial['rows']:
        for label in ('handoff', 'witness_setup'):
            payload = row.get(label, {})
            for key in ('cache_entry', 'worktree','token_sha256'):
                payload.pop(key, None)
    return trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('runtime', 'fixture', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--isolate-home', action='store_true', help='Keep the private home and XDG directories outside the measured volume')
    args = parser.parse_args()
    output = args.output.resolve()
    configure(args.runtime, args.fixture, True)
    report = {'state': 'RUNNING', 'isolated_home': args.isolate_home, 'arms': []}
    for i, arm in enumerate(('native', 'witness', 'witness', 'native')):
        with tempfile.TemporaryDirectory(dir='/private/tmp', prefix='av-') as folder:
            directory = Path(folder)
            disk = directory / 'trial.sparseimage'
            mount = directory / 'm'
            mount.mkdir()
            run('hdiutil','create','-quiet','-size','2g','-type','SPARSE','-fs','APFS',disk)
            device = attach(disk, mount)
            attached = True
            try:
                (mount / '.metadata_never_index').touch()
                flush(mount,False)
                run('diskutil','eject',mount)
                attached = False
                device = attach(disk,mount)
                attached = True
                empty = capacity(mount)
                before = counters(device)
                start_cpu = cpu()
                start=time.monotonic()
                record = sanitized(trial(str(i), arm, profile_root=mount / 't', retain_witness=True,
                                     home_root=directory / 'runtime-state' if args.isolate_home else None))
                flush(mount, False)
                io = delta(before,counters(device))
                cpu_s=cpu()-start_cpu
                wall=time.monotonic()-start
                if arm=='witness':
                    receipts=list((mount/'t/witnesses').glob('*/receipt.json'))
                    assert len(receipts)==1 and (receipts[0].parent/'files').stat().st_flags & 2
                run('diskutil','eject',mount)
                attached=False
                device=attach(disk,mount)
                attached=True
                final=capacity(mount)
                after_removal = None
                if args.isolate_home:
                    if arm == 'witness':
                        private = mount / 't/witnesses'
                        receipts = list(private.glob('*/receipt.json'))
                        assert len(receipts) == 1 and (receipts[0].parent / 'files').stat().st_flags & 2
                        run('chflags', '-R', 'nouchg', private)
                        shutil.rmtree(private)
                    flush(mount,False)
                    run('diskutil','eject',mount)
                    attached=False
                    device=attach(disk,mount)
                    attached=True
                    after_removal=capacity(mount)
                report['arms'].append(dict(used_after_witness_removal=after_removal, pair=i//2,arm=arm,empty_bytes=empty,final_bytes=final,
                    added_bytes=final-empty,device_io=io,cpu_seconds=cpu_s,elapsed_seconds=wall,trial=record))
            finally:
                if attached:
                    run('diskutil','eject',mount)
            output.write_text(json.dumps(report,indent=2)+'\n')
            print('Finished',i,arm,final-empty,io,flush=True)
    report['state']='COMPLETE'
    output.write_text(json.dumps(report,indent=2)+'\n')


if __name__=='__main__':
    main()
