import assert from 'node:assert/strict';
import { test } from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';
import { createAutoDraftQueue } from '../../public/scripts/extensions/semantica-story-memory/auto-drafts.js';

async function until(check) {
    for (let i = 0; i < 100; i++) {
        if (check()) return;
        await delay(5);
    }
    assert.fail('Timed out waiting for the foreground draft queue.');
}

test('accepted replies enqueue without blocking and duplicate digests do not call the provider twice', async () => {
    let rows;
    const calls = [];
    let finish;
    const queue = createAutoDraftQueue({ isCurrent: () => true, update: value => { rows = value; },
        extract: excerpt => { calls.push(excerpt); return new Promise(resolve => { finish = resolve; }); } });
    const source = { id: 'accepted-prefix-a', excerpt: '中国剧情片段' };
    assert.equal(queue.offer(source), true);
    assert.equal(queue.offer(source), false);
    assert.deepEqual(calls, [], 'No provider work runs inline on the story generation event.');
    await until(() => calls.length === 1);
    assert.equal(rows[0].state, 'running');
    const candidate = { text: 'draft only' };
    finish([candidate]);
    await until(() => rows[0].state === 'ready');
    assert.equal(queue.offer(source), false);
    assert.deepEqual(calls, [source.excerpt]);
    queue.removeCandidate(source.id, candidate);
    assert.equal(rows[0].state, 'empty');
    assert.deepEqual(rows[0].items, []);
});

test('editing or swiping invalidates the old accepted prefix and prevents late results', async () => {
    const valid = new Set(['old', 'new']);
    let rows;
    const pending = [];
    const queue = createAutoDraftQueue({ isCurrent: source => valid.has(source.id), update: value => { rows = value; },
        extract: (excerpt, { signal }) => new Promise(resolve => pending.push({ excerpt, signal, resolve })) });
    queue.offer({ id: 'old', excerpt: 'old swipe' });
    await until(() => pending.length === 1);
    valid.delete('old');
    queue.refresh();
    assert.equal(pending[0].signal.aborted, true);
    assert.deepEqual(rows, []);
    queue.offer({ id: 'new', excerpt: 'selected swipe' });
    pending[0].resolve([{ text: 'stale' }]);
    await until(() => pending.length === 2);
    pending[1].resolve([{ text: 'current' }]);
    await until(() => rows[0]?.state === 'ready');
    assert.deepEqual(rows[0].items, [{ text: 'current' }]);
    queue.reset();
    assert.deepEqual(rows, []);
});

test('provider failure is local to the queue; retry is explicit, then new chats start clean', async () => {
    let rows;
    let calls = 0;
    const queue = createAutoDraftQueue({ isCurrent: () => true, update: value => { rows = value; },
        extract: async () => { if (++calls === 1) throw new Error('offline'); return []; } });
    queue.offer({ id: 'err', excerpt: 'retryable' });
    await until(() => rows[0].state === 'failed');
    assert.equal(queue.offer({ id: 'err' }), false);
    assert.equal(queue.retry('err'), true);
    assert.equal(queue.retry('err'), false);
    await until(() => rows[0].state === 'empty');
    queue.reset();
    assert.equal(calls, 2);
    assert.deepEqual(rows, []);
});
