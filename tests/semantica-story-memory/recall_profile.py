"""Profile local recall with a synthetic journal and the actual plugin worker."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

WORKER = Path(__file__).resolve().parents[2] / 'plugins/semantica-story-memory/memory.py'


def millis(start):
    return (time.perf_counter() - start) * 1000


def load_worker():
    # Match Python's import path when invoking memory.py directly.
    sys.path.insert(0, str(WORKER.parent))
    spec = importlib.util.spec_from_file_location('story_memory_profile', WORKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(events: int, samples: int):
    os.environ['STORY_MEMORY_GRAPH_BACKEND'] = 'local'
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    worker = load_worker()
    body = {'scope': ['solo', 'profile-avatar.png', 'synthetic-chat'], 'viewer': 'profile-avatar.png'}
    timings = {k: [] for k in ('python_empty', 'python_import_context_graph', 'subprocess_recall',
                                'warm_dispatch', 'warm_projection_and_graph')}
    with tempfile.TemporaryDirectory(prefix='story-profile-') as folder:
        db = Path(folder) / 'journal.sqlite3'
        journal = [{'id': f'e{i}', 'fact': f'f{i}', 'kind': 'establish',
                    'text': f'Synthetic fact {i}', 'knowers': ['profile-avatar.png']}
                   for i in range(events)]
        for i in range(0, events, 16):
            actual = worker.dispatch(str(db), 'append', {**body, 'events': journal[i:i+16]})
            assert actual['added'] == len(journal[i:i+16])
        normalized = [worker.normalize(entry) for entry in journal]
        payload = json.dumps(body)
        expected = worker.dispatch(str(db), 'recall', body)
        assert len(expected['facts']) == min(events, 8)
        for _ in range(samples):
            commands = {
                'python_empty': ['-c', 'pass'],
                'python_import_context_graph': ['-c', 'from semantica.context import ContextGraph'],
                'subprocess_recall': ['-X', 'utf8', str(WORKER), str(db), 'recall'],
            }
            for name, command in commands.items():
                start = time.perf_counter()
                result = subprocess.run([sys.executable, *command], input=payload, env=env,
                                        capture_output=True, text=True, check=True, timeout=30)
                timings[name].append(millis(start))
                if name == 'subprocess_recall':
                    assert json.loads(result.stdout) == expected
            start = time.perf_counter()
            actual = worker.dispatch(str(db), 'recall', body)
            timings['warm_dispatch'].append(millis(start))
            assert actual == expected
            start = time.perf_counter()
            projected = worker.recall(normalized, body['viewer'], set())
            timings['warm_projection_and_graph'].append(millis(start))
            assert projected == expected['facts']
    report = {name: {'p50_ms': round(statistics.median(values), 3),
                     'min_ms': round(min(values), 3), 'max_ms': round(max(values), 3)}
              for name, values in timings.items()}
    print(json.dumps({'events': events, 'samples': samples, 'timings': report}, indent=2))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--events', type=int, default=128, choices=range(1, 257), metavar='1..256')
    cli.add_argument('--samples', type=int, default=9)
    opts = cli.parse_args()
    if opts.samples < 3:
        cli.error('use at least three samples')
    run(opts.events, opts.samples)
