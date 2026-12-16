import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { WorkerBusy, workerPool } from '../../plugins/semantica-story-memory/worker-pool.mjs';

test('queued jobs retain account, timeout kills worker, and next request starts a fresh process', async () => {
    const work = await mkdtemp(path.join(tmpdir(), 'story-transport-'));
    const script = path.join(work, 'fixture.py');
    const python = process.env.SEMANTICA_STORY_PYTHON ?? 'python3';
    await writeFile(script, [
        'import json, os, sys, time',
        'for line in sys.stdin:',
        '    request = json.loads(line)',
        '    if request["operation"] == "hang": time.sleep(2)',
        '    if request["operation"] == "bad": print("not-json", flush=True); continue',
        '    if request["operation"] in ("drafts", "large"):',
        '        print(json.dumps(dict(id=request["id"], dispatchMs=0, result=dict(data="x" * 300000))), flush=True); continue',
        '    print(json.dumps(dict(id=request["id"], dispatchMs=0, result=dict(pid=os.getpid(), db=request["db"]))), flush=True)',
    ].join('\n'));
    const pool = workerPool(python, script, { timeout: 700, limit: 2 });
    try {
        const first = await pool.run('account-A', 'recall', {});
        const keep = await pool.run('account-B', 'recall', {});
        assert.equal(keep.result.pid, first.result.pid);
        assert.equal(keep.result.db, 'account-B');
        const stuck = assert.rejects(pool.run('account-A', 'hang', {}), /timed out/);
        let queued = pool.run('account-B', 'recall', {}).catch(error => error);
        await assert.rejects(pool.run('account-C', 'recall', {}), WorkerBusy);
        await stuck;
        const next = await queued; // It may already have reached its own deadline as well.
        if (!(next instanceof Error)) assert.equal(next.result.db, 'account-B');
        const recovered = await pool.run('account-A', 'recall', {});
        assert.notEqual(recovered.result.pid, first.result.pid);
        await assert.rejects(pool.run('account-A', 'bad', {}), /JSON|protocol|Unexpected/);
        assert.notEqual((await pool.run('account-A', 'recall', {})).result.pid, recovered.result.pid);
        assert.equal((await pool.run('account-B', 'drafts', {})).result.data.length, 300000);
        await assert.rejects(pool.run('account-B', 'large', {}), /response limit/);
        assert.equal((await pool.run('account-B', 'recall', {})).result.db, 'account-B');
    } finally {
        pool.close();
        await rm(work, { recursive: true, force: true });
    }
});
