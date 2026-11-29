"""Matched public offline research runs; no model daemon or native device."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    root = parser.parse_args().directory
    root.mkdir(mode=0o700, exist_ok=False)
    runs = []
    for study in ('study-1', 'study-2'):
        baseline = None
        for mode in ('off', 'fixture', 'qwen'):
            path = root / (study + '-' + mode)
            flags = ['--model-service', mode] if mode != 'off' else []
            start = time.monotonic()
            output = subprocess.check_output([sys.executable, '-B', '-m', 'tools.discovery_collaborative',
                '--sandbox', str(path), *flags, 'run', 'comparison', '--question', study], timeout=70)
            view = json.loads(output)
            record = view['session']['record']
            primary = {k:record[k] for k in ('status','checks','citations','uncertainty','findings')}
            if baseline is None:
                baseline = primary
            turns = record['collaborative']['turns']
            assists = [t['payload']['result']['model_assistance']['state'] for t in turns
                       if 'model_assistance' in t['payload']['result']]
            runs.append(dict(question=study, mode=mode, seconds=time.monotonic()-start,
                             work=view['organization']['consumed_work_units'], assessments=assists,
                             evidence_equal=baseline == primary, evidence=primary))
    print(json.dumps(runs, indent=2))


if __name__ == '__main__':
    main()
