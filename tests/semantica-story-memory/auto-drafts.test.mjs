import assert from 'node:assert/strict';
import { test } from 'node:test';
import { setTimeout as delay } from 'node:timers/promises';
import { createAutoDraftQueue } from '../../public/scripts/extensions/semantica-story-memory/auto-drafts.js';

async function until(check) {
    for (let i = 0; i < 120; i++) {
        if (check()) return;
        await delay(5);
    }
    assert.fail('Timed out waiting for the foreground draft queue.');
}

// A deterministic transport fixture; Python transaction semantics are tested independently in test_drafts.py.
function fixture() {
    let anchors = ['a'];
    let active = true;
    const records = new Map();
    const requests = [];
    const pending = [];
    const rows = [];
    const err = [];
    const start = () => createAutoDraftQueue({
        context: async () => ({ key: 'scope', scope: ['solo', 'role', 'chat'], anchors, current: () => true,
            excerpt: index => 'selected story excerpt ' + index }),
        active: () => active,
        update: drafts => { rows.splice(0, rows.length, ...drafts.map(d => ({ ...d }))); },
        onError: error => err.push(error),
        extract: (excerpt, { signal }) => new Promise((resolve, reject) => pending.push({ excerpt, signal, resolve, reject })),
        request: async ({ action, anchors: visible, anchor, id, index, candidates, ids }) => {
            requests.push(action);
            if (action === 'list') return { drafts: [...records.values()].filter(row => visible.includes(row.anchor)) };
            if (action === 'dismiss') {
                for (const wanted of ids) records.delete(wanted);
                return {};
            }
            if (action === 'reserve') {
                const old = records.get(anchor);
                if (old) return { draft: old, acquired: false };
                const draft = { id: anchor, anchor, index, state: 'running' };
                records.set(anchor, draft);
                return { draft: { ...draft, lease: 'lease' }, acquired: true };
            }
            const draft = records.get(id);
            if (action === 'retry') {
                draft.state = 'running';
                return { draft: { ...draft, lease: 'retry-lease' }, acquired: true };
            }
            if (action === 'fail') draft.state = 'failed';
            if (action === 'complete') {
                draft.state = 'ready';
                draft.candidates = candidates;
            }
            return { draft };
        },
    });
    return { start, rows, err, requests, pending, setAnchors: value => { anchors = value; }, pause: () => { active = false; },
        resume: () => { active = true; } };
}

test('accepted replies are nonblocking, leased once, and restored without another provider call', async () => {
    const f = fixture();
    const queue = f.start();
    const source = { key: 'scope', index: 0, anchor: 'a' };
    assert.equal(queue.offer(source), true);
    assert.equal(queue.offer(source), false);
    assert.equal(f.pending.length, 0);
    await until(() => f.pending.length === 1);
    assert.deepEqual(f.pending.map(p => p.excerpt), ['selected story excerpt 0']);
    f.pending[0].resolve([{ text: 'draft' }]);
    await until(() => f.rows[0]?.state === 'ready');
    queue.reset();
    const reloaded = f.start();
    reloaded.refresh();
    await until(() => f.rows[0]?.state === 'ready');
    // A second tab receives a persisted state, but never a lease for this reply.
    reloaded.offer(source);
    await until(() => f.requests.filter(x => x === 'reserve').length === 2);
    assert.equal(f.pending.length, 1);
    await reloaded.dismiss(['a']);
    await until(() => f.rows.length === 0);
    assert.deepEqual(f.err, []);
    reloaded.reset();
});

test('editing or swiping invalidates the old anchor and discards late provider output', async () => {
    const f = fixture();
    const queue = f.start();
    queue.offer({ key: 'scope', index: 0, anchor: 'a' });
    await until(() => f.pending.length === 1);
    f.setAnchors(['b']);
    queue.refresh();
    await until(() => f.pending[0].signal.aborted);
    f.pending[0].resolve([{ text: 'stale' }]);
    await until(() => f.rows.length === 0);
    queue.offer({ key: 'scope', index: 0, anchor: 'b' });
    await until(() => f.pending.length === 2);
    f.pending[1].resolve([{ text: 'current' }]);
    await until(() => f.rows[0]?.state === 'ready');
    assert.equal(f.requests.filter(x => x === 'complete').length, 1);
    assert.deepEqual(f.rows[0].candidates, [{ text: 'current' }]);
    queue.reset();
});

test('pause blocks starts and provider failure needs an explicit retry', async () => {
    const f = fixture();
    const queue = f.start();
    const source = { key: 'scope', index: 0, anchor: 'a' };
    f.pause();
    queue.pause();
    assert.equal(queue.offer(source), false);
    f.resume();
    queue.offer(source);
    await until(() => f.pending.length === 1);
    f.pending[0].reject(new Error('offline'));
    await until(() => f.rows[0]?.state === 'failed');
    assert.equal(f.pending.length, 1);
    assert.equal(queue.retry({ ...source, id: 'a' }), true);
    await until(() => f.pending.length === 2);
    f.pending[1].resolve([{ text: 'retried' }]);
    await until(() => f.rows[0]?.state === 'ready');
    queue.reset();
});
