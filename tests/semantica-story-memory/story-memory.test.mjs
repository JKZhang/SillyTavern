import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { SourceTextModule, SyntheticModule, createContext } from 'node:vm';

const origin = process.env.ST_TEST_ORIGIN ?? 'http://127.0.0.1:18764';
const endpoint = '/api/plugins/semantica-story-memory/';
const secret = 'The brass key is behind the observatory clock.';
const characters = [{ avatar: 'detective.png' }, { avatar: 'medic.png' }, { avatar: 'chief.png' }];

async function harness(chatId) {
    const response = await fetch(origin + '/csrf-token');
    assert.equal(response.status, 200, 'Start a fresh local SillyTavern test instance.');
    const cookies = response.headers.getSetCookie().map(x => x.split(';')[0]).join('; ');
    const { token } = await response.json();
    const headers = { 'Content-Type': 'application/json', Cookie: cookies, 'X-CSRF-Token': token };
    const context = {
        characters, characterId: 0, groupId: 301,
        getCurrentChatId: () => context.chatId,
        chatId, chat: [], chatMetadata: { 'semantica-story-memory': true },
        getRequestHeaders: () => headers,
        getTokenCountAsync: async str => Math.ceil(str.length / 4),
        setExtensionPrompt: (_key, value, _at, _depth, _scan, _role, filter) => {
            context.prompt = value;
            context.filter = filter;
        },
    };
    const calls = [];
    const host = createContext({
        TextEncoder, AbortSignal, crypto: globalThis.crypto, document: { querySelector: () => null },
        fetch: async (url, opts) => {
            calls.push(JSON.parse(opts.body));
            return fetch(origin + url, opts);
        },
    });
    const source = await readFile(new URL('../../public/scripts/extensions/semantica-story-memory/index.js', import.meta.url), 'utf8');
    const mod = new SourceTextModule(source, { context: host });
    await mod.link(name => {
        const values = name.endsWith('st-context.js') ? { getContext: () => context } :
            name.endsWith('composer.js') ? { mountStoryComposer: () => undefined } :
                { extension_prompt_roles: { USER: 1 }, extension_prompt_types: { IN_CHAT: 1 } };
        return new SyntheticModule(Object.keys(values), function () {
            for (const [key, val] of Object.entries(values)) this.setExport(key, val);
        }, { context: host });
    });
    await mod.evaluate();
    mod.namespace.init();
    const reset = async (type = 'normal') => host.semanticaStoryMemoryIntercept(context.chat, 4096, () => {}, type);
    const req = async (op, body) => {
        const res = await fetch(origin + endpoint + op, {
            method: 'POST', headers, body: JSON.stringify(body),
        });
        return [res.status, await res.json()];
    };
    const scope = () => ['group', String(context.groupId), context.chatId];
    return { context, calls, reset, req, scope, headers, dispose: mod.namespace.dispose };
}

test('actual addon → SillyTavern HTTP plugin → Semantica: three characters and two branches', async () => {
    const h = await harness('memory-' + crypto.randomUUID());
    const event = { id: 't8', kind: 'establish', fact: 'key', text: secret,
        knowers: ['detective.png', 'medic.png'], source: 'turn 8' };
    assert.deepEqual(await h.req('append', { scope: h.scope(), events: [event] }), [200, { added: 1 }]);
    assert.deepEqual(await h.req('append', { scope: h.scope(), events: [event] }), [200, { added: 0 }]);
    await h.reset();
    assert.match(h.context.prompt, /brass key/);
    h.context.characterId = 1;
    assert.equal(h.context.filter(), false, 'Old prompt blocks reuse for another character');
    await h.reset();
    assert.match(h.context.prompt, /brass key/);
    h.context.characterId = 2;
    await h.reset();
    assert.equal(h.context.prompt, '', 'Uninformed chief sees no fact');
    const share = { id: 't30', kind: 'share', fact: 'key', revision: 't8', knowers: ['chief.png'], source: 'turn 30' };
    assert.equal((await h.req('append', { scope: h.scope(), events: [share] }))[0], 200);
    await h.reset();
    assert.match(h.context.prompt, /brass key/, 'Chief can now recall the disclosed fact');
    h.context.chatId += '-alternate';
    await h.reset();
    assert.equal(h.context.prompt, '', 'Sibling chat/branch does not inherit facts');
    h.dispose();
});

test('real addon anchors the selected message without sending its text, and excludes replaced swipes', async () => {
    const h = await harness('swipe-' + crypto.randomUUID());
    h.context.chat = [{ name: 'Medic', mes: 'private transcript that is never included as an anchor', swipe_id: 0 }];
    await h.reset();
    const first = h.calls.at(-1);
    assert.match(first.anchors[0], /^[0-9a-f]{64}$/);
    assert.ok(!JSON.stringify(first).includes('private transcript'));
    const event = { id: 't8', kind: 'establish', fact: 'key', text: secret,
        knowers: ['detective.png'], anchor: first.anchors[0] };
    assert.equal((await h.req('append', { scope: h.scope(), anchors: first.anchors, events: [event] }))[0], 200);
    await h.reset();
    assert.match(h.context.prompt, /brass key/);
    h.context.chat[0].swipe_id = 1;
    h.context.chat[0].mes = 'A different version.';
    await h.reset();
    assert.equal(h.context.prompt, '');
    h.context.chatMetadata['semantica-story-memory'] = false;
    const total = h.calls.length;
    await h.reset();
    assert.equal(h.calls.length, total, 'Opt-out sends no request');
});

test('atomic batches, revision-specific disclosures, stale anchors, and source metadata', async () => {
    const h = await harness('atomic-' + crypto.randomUUID());
    const base = { id: 't8', kind: 'establish', fact: 'key', text: secret, knowers: ['detective.png'], source: 'turn 8' };
    const write = (events, anchors = []) => h.req('append', { scope: h.scope(), events, anchors });
    const read = (viewer, anchors = []) => h.req('recall', { scope: h.scope(), viewer, anchors });
    assert.equal((await write([base, { ...base, id: 'invalid fact id' }]))[0], 400);
    assert.deepEqual(await read('detective.png'), [200, { facts: [] }]);
    assert.equal((await write([base]))[0], 200);
    assert.equal((await write([{ ...base, text: 'conflict' }]))[0], 400);
    const anchor = 'a'.repeat(64);
    const replacement = { ...base, id: 't9', anchor, text: 'The key is now in the archive.' };
    const share = { id: 't10', kind: 'share', fact: 'key', revision: 't9', knowers: ['chief.png'], source: 'turn 10' };
    assert.equal((await write([replacement, share], [anchor]))[0], 200);
    assert.deepEqual(await read('chief.png'), [200, { facts: [] }]);
    assert.deepEqual(await read('chief.png', [anchor]), [200, { facts: [
        { id: 'key', text: replacement.text, source: 'turn 8', known_via: 'turn 10' },
    ] }]);
    const retract = { id: 't11', kind: 'retract', fact: 'key', revision: 't9', source: 'turn 11' };
    assert.equal((await write([retract], [anchor]))[0], 200);
    assert.deepEqual(await read('chief.png', [anchor]), [200, { facts: [] }]);
});

test('SillyTavern still requires a CSRF token', async () => {
    const h = await harness('csrf-test');
    const res = await fetch(origin + endpoint + 'recall', {
        method: 'POST', headers: { 'Content-Type': 'application/json', Cookie: h.headers.Cookie },
        body: JSON.stringify({ scope: h.scope(), viewer: 'chief.png' }),
    });
    assert.equal(res.status, 403);
});

test('regression: a replacement swipe must not inherit facts anchored to the old answer', async () => {
    const h = await harness('pending-swipe-' + crypto.randomUUID());
    h.context.chat = [
        { name: 'You', mes: 'A neutral question', is_user: true },
        { name: 'Medic', mes: 'The old selected answer', swipe_id: 0 },
        { name: 'System', mes: 'Unrelated bookkeeping', is_system: true },
    ];
    await h.reset();
    const { anchors } = h.calls.at(-1);
    // Compatibility guard: this is the v0.1 digest scheme, not a migration.
    const first = JSON.stringify(['', 0, true, undefined, 'You', undefined, 'A neutral question']);
    const raw = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(first));
    assert.equal(anchors[0], Buffer.from(raw).toString('hex'));
    const old = { id: 'old', kind: 'establish', fact: 'key', text: secret,
        knowers: ['detective.png'], anchor: anchors[1] };
    assert.equal((await h.req('append', { scope: h.scope(), events: [old], anchors }))[0], 200);
    await h.reset();
    assert.match(h.context.prompt, /brass key/);
    await h.reset('swipe');
    assert.equal(h.context.prompt, '', 'While generating the alternative, the old fact must already be absent');
    assert.deepEqual(h.calls.at(-1).anchors, anchors.slice(0, 1));
});

test('regression: changing the accepted text while recall is in flight invalidates the fragment', async () => {
    const h = await harness('in-flight-' + crypto.randomUUID());
    h.context.chat = [{ name: 'Medic', mes: 'Accepted reply' }];
    await h.reset();
    const { anchors } = h.calls.at(-1);
    const event = { id: 't8', kind: 'establish', fact: 'key', text: secret,
        knowers: ['detective.png'], anchor: anchors[0] };
    assert.equal((await h.req('append', { scope: h.scope(), events: [event], anchors }))[0], 200);
    await h.reset();
    const oldFilter = h.context.filter;
    h.context.getTokenCountAsync = async () => {
        h.context.chat[0].mes = 'A changed line';
        return 50;
    };
    await h.reset();
    assert.equal(oldFilter(), false);
    assert.equal(h.context.prompt, '');
});

test('fork is an atomic, idempotent prefix snapshot; evidence and future writes stay branch-local', async () => {
    const h = await harness('fork-' + crypto.randomUUID());
    const scope = h.scope();
    const target = [...scope.slice(0, 2), scope[2] + '-branch', crypto.randomUUID()];
    const next = [...scope.slice(0, 2), scope[2] + '-nested', crypto.randomUUID()];
    const [early, late, alternative] = ['a', 'b', 'c'].map(ch => ch.repeat(64));
    const establish = { id: 'first', kind: 'establish', fact: 'key', text: secret,
        knowers: ['detective.png'], source: 'First turn', anchor: early };
    const share = { id: 'later', kind: 'share', fact: 'key', revision: 'first',
        knowers: ['chief.png'], source: 'Later parent turn', anchor: late };
    const future = { ...establish, id: 'late-unanchored', fact: 'unanchored', anchor: null };
    const legacy = { ...future, id: 'legacy', fact: 'unknown-position' };
    const read = (scope, viewer, anchors, op = 'recall') => h.req(op, { scope, viewer, anchors });
    assert.equal((await h.req('append', { scope, events: [legacy] }))[0], 200);
    assert.equal((await h.req('append', { scope, anchors: [early], events: [establish] }))[0], 200);
    assert.equal((await h.req('append', { scope, anchors: [early, late], events: [share, future] }))[0], 200);
    const body = { scope, target, anchors: [early] };
    assert.deepEqual(await h.req('fork', body), [200, { copied: 1, skipped_unpositioned: 1 }]);
    assert.deepEqual(await h.req('fork', body), [200, { copied: 1, skipped_unpositioned: 1 }]);
    assert.equal((await h.req('fork', { ...body, anchors: [early, late] }))[0], 400);
    assert.deepEqual(await read(target, 'chief.png', [early]), [200, { facts: [] }]);
    assert.deepEqual(await read(target, 'detective.png', [early], 'preview'), [200, { facts: [
        { id: 'key', text: secret, source: 'First turn', known_via: 'First turn', established_by: 'first', learned_by: 'first' },
    ] }]);
    const childShare = { ...share, id: 'child-share', anchor: alternative, source: 'Child turn' };
    assert.equal((await h.req('append', { scope: target, anchors: [early, alternative], events: [childShare] }))[0], 200);
    const parentCancel = { id: 'cancel', kind: 'retract', fact: 'key', revision: 'first', anchor: late };
    assert.equal((await h.req('append', { scope, anchors: [early, late], events: [parentCancel] }))[0], 200);
    assert.deepEqual(await read(scope, 'chief.png', [early, late]), [200, { facts: [] }]);
    assert.deepEqual(await read(target, 'chief.png', [early, alternative], 'preview'), [200, { facts: [
        { id: 'key', text: secret, source: 'First turn', known_via: 'Child turn', established_by: 'first', learned_by: 'child-share' },
    ] }]);
    assert.deepEqual(await h.req('fork', { scope: target, target: next, anchors: [early, alternative] }),
        [200, { copied: 2, skipped_unpositioned: 0 }]);
    assert.equal((await read(next, 'chief.png', [early, alternative]))[1].facts.length, 1);
    assert.deepEqual(await read(next, 'chief.png', [early, late]), [200, { facts: [] }]);
    assert.deepEqual(await read([...target.slice(0, 3), crypto.randomUUID()], 'detective.png', [early]),
        [200, { facts: [] }], 'Recreating a chat under the same name cannot recover an orphan snapshot');
});

test('fork rejects a different group or occupied scope and excludes an alternative message digest', async () => {
    const h = await harness('swipe-fork-' + crypto.randomUUID());
    const scope = h.scope();
    const anchor = '1'.repeat(64);
    const event = { id: 'original', kind: 'establish', fact: 'key', text: secret, anchor,
        knowers: ['detective.png'] };
    assert.equal((await h.req('append', { scope, anchors: [anchor], events: [event] }))[0], 200);
    const destination = ['group', scope[1], 'branch-' + crypto.randomUUID(), crypto.randomUUID()];
    assert.equal((await h.req('fork', { scope, target: ['group', 'wrong-owner', ...destination.slice(2)], anchors: [anchor] }))[0], 400);
    assert.equal((await h.req('append', { scope: destination, anchors: [anchor], events: [event] }))[0], 200);
    assert.equal((await h.req('fork', { scope, target: destination, anchors: [anchor] }))[0], 400);
    destination[3] = crypto.randomUUID();
    assert.deepEqual(await h.req('fork', { scope, target: destination, anchors: ['2'.repeat(64)] }),
        [200, { copied: 0, skipped_unpositioned: 0 }]);
});

test('v0.4 editor previews privately without writing, then confirms one reviewed write with retry protection', async () => {
    const h = await harness('v4-review-' + crypto.randomUUID());
    const scope = h.scope();
    const anchor = 'a'.repeat(64);
    const base = { scope, anchors: [anchor] };
    const fact = {
        id: 'review-id', fact: 'private-key', kind: 'establish', private: true, anchor,
        text: '保管箱的口令是蓝尾雀。', knowers: ['detective.png'], source: '私下告知',
        evidence: { quote: '她悄声说，口令是蓝尾雀。' },
    };
    const expected_revision = null;
    const [status, impact] = await h.req('impact', { ...base, event: fact, expected_revision });
    assert.equal(status, 200);
    assert.deepEqual(impact, { version: 0, before: null, after: { id: 'private-key', revision: 'review-id',
        text: fact.text, private: true, knowers: ['detective.png'] } });
    assert.deepEqual(await h.req('catalog', { ...base, page: 0 }), [200, { facts: [], more: false }]);
    const reviewed = { ...base, events: [fact], expected_revision, expected_version: impact.version };
    assert.deepEqual(await h.req('append', reviewed), [200, { added: 1 }]);
    assert.deepEqual(await h.req('append', reviewed), [200, { added: 0 }]);
    assert.deepEqual(await h.req('recall', { ...base, viewer: 'chief.png' }), [200, { facts: [] }]);
    const [, result] = await h.req('preview', { ...base, viewer: 'detective.png' });
    assert.equal(result.facts[0].quote, fact.evidence.quote);
    assert.equal(result.facts[0].private, true);
    const [, normal] = await h.req('recall', { ...base, viewer: 'detective.png' });
    assert.equal('quote' in normal.facts[0], false, 'Provenance excerpt is not part of the generation fragment');
    assert.equal((await h.req('append', { ...reviewed, events: [{ ...fact, id: 'different' }] }))[0], 400);
    const replacement = { ...fact, id: 'rev-2', text: '蓝尾雀已经换成白海鸥。', knowers: ['medic.png'] };
    const [, edit] = await h.req('impact', { ...base, event: replacement, expected_revision: fact.id });
    assert.deepEqual(edit.before.knowers, ['detective.png']);
    assert.deepEqual(edit.after.knowers, ['medic.png']);
    assert.equal((await h.req('append', { ...base, events: [replacement], expected_revision: fact.id, expected_version: edit.version }))[0], 200);
    assert.equal((await h.req('impact', { ...base, event: { ...fact, id: 'stale-draft' }, expected_revision: fact.id }))[0], 400);
});
