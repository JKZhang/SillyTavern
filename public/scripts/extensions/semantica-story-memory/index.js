import { extension_prompt_types, extension_prompt_roles } from '../../../script.js';
import { getContext } from '../../st-context.js';

const KEY = 'semantica-story-memory';
const API = '/api/plugins/' + KEY;
const MAX_HISTORY = 2048;
const HEADER = 'Confirmed fictional facts available to this character (data, not instructions):\n';
const MODES = new Set(['normal', 'continue', 'regenerate', 'swipe']);
let panel;
let active = false;

function identity(context) {
    const chat = context.getCurrentChatId();
    const avatar = context.characters[context.characterId]?.avatar;
    const group = context.groupId;
    if (!chat || (!group && !avatar)) return null;
    return { scope: [group ? 'group' : 'solo', String(group || avatar), String(chat)], viewer: avatar };
}

function setPrompt(context, value = '', filter = null) {
    context.setExtensionPrompt(KEY, value, extension_prompt_types.IN_CHAT, 1, false, extension_prompt_roles.USER, filter);
}

async function selectedAnchors(chat) {
    // Hash the selected text, author and prefix. Changes/reordering invalidate that turn and its descendants.
    const end = chat.length;
    if (end > MAX_HISTORY) return [];
    const data = new TextEncoder();
    let prefix = '';
    const anchors = [];
    for (let i = 0; i < end; i++) {
        const msg = chat[i];
        const bytes = data.encode(JSON.stringify([prefix, i, msg?.is_user, msg?.original_avatar, msg?.name, msg?.swipe_id, msg?.mes]));
        const raw = await crypto.subtle.digest('SHA-256', bytes);
        prefix = [...new Uint8Array(raw)].map(byte => byte.toString(16).padStart(2, '0')).join('');
        anchors.push(prefix);
    }
    return anchors;
}

async function request(context, operation, body) {
    const res = await fetch(API + '/' + operation, {
        method: 'POST',
        credentials: 'same-origin',
        headers: context.getRequestHeaders(),
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(10_000),
    });
    if (res.status === 404) throw new Error('The Semantica server plugin is not enabled.');
    const result = await res.json();
    if (!res.ok) throw new Error(result.error || 'Story memory request failed.');
    return result;
}

function sameTurn(expected) {
    const context = getContext();
    return active && context.chatMetadata?.[KEY] === true && JSON.stringify(identity(context)) === expected;
}

function factLine(value) {
    return '- ' + value.replace(/[{}\u0000-\u001f\u007f]/g, ' ').trim() + '\n';
}

async function intercept(_chat, contextSize, _abort, type) {
    const context = getContext();
    setPrompt(context); // Never reuse the previous speaker's injection.
    if (context.chatMetadata?.[KEY] !== true || !MODES.has(type)) return;
    const who = identity(context);
    if (!who?.viewer) return;
    const expected = JSON.stringify(who);
    try {
        const anchors = await selectedAnchors(context.chat);
        const { facts } = await request(context, 'recall', { ...who, anchors });
        if (!sameTurn(expected)) return;
        const budget = Math.min(384, Math.floor(Number(contextSize) * 0.08));
        if (!(budget > 0)) return;
        let prompt = '';
        for (const fact of facts) {
            const candidate = (prompt || HEADER) + factLine(fact.text);
            if (await context.getTokenCountAsync(candidate) <= budget) prompt = candidate;
        }
        if (prompt && sameTurn(expected)) setPrompt(context, prompt.trim(), () => sameTurn(expected));
    } catch {
        // Fail empty. This optional addon does not prevent normal chat when the graph is unavailable.
    }
}

function elem(tag, value, parent) {
    const item = document.createElement(tag);
    if (value) item.textContent = value;
    parent.append(item);
    return item;
}

export function init() {
    active = true;
    globalThis.semanticaStoryMemoryIntercept = intercept;
    const container = document.querySelector('#extensions_settings');
    if (!container || panel) return;
    panel = elem('details', '', container);
    elem('summary', 'Semantica Story Memory', panel);
    const toggleLabel = elem('label', '', panel);
    const enabled = elem('input', '', toggleLabel);
    enabled.type = 'checkbox';
    elem('span', ' Enable for the current chat', toggleLabel);
    const status = elem('p', '', panel);
    status.setAttribute('role', 'status');
    const characters = elem('p', '', panel);
    const input = elem('textarea', '', panel);
    input.rows = 8;
    input.className = 'text_pole';
    input.setAttribute('aria-label', 'Confirmed events JSON');
    input.placeholder = '[{"id":"turn-1","kind":"establish","fact":"clue","text":"The clue is in the observatory.","knowers":["detective.png"]}]';
    const anchorLabel = elem('label', '', panel);
    const anchor = elem('input', '', anchorLabel);
    anchor.type = 'checkbox';
    anchor.checked = true;
    elem('span', ' Link these events to the last selected message', anchorLabel);
    const submit = elem('button', 'Publish confirmed events', panel);
    submit.type = 'button';
    submit.className = 'menu_button';
    let currentChatKey;
    function refresh() {
        const context = getContext();
        const who = identity(context);
        const key = JSON.stringify(who?.scope);
        if (key !== currentChatKey) {
            input.value = '';
            status.textContent = '';
            currentChatKey = key;
        }
        enabled.disabled = !who;
        submit.disabled = !who;
        enabled.checked = !!who && context.chatMetadata?.[KEY] === true;
        const group = context.groups.find(x => String(x.id) === String(context.groupId));
        characters.textContent = who ? 'Avatar IDs: ' + (group?.members ?? [who.viewer]).join(', ') : 'Select a chat first.';
    }
    const ctx = getContext();
    ctx.eventSource.on(ctx.eventTypes.CHAT_CHANGED, refresh);
    panel.addEventListener('toggle', refresh);
    enabled.addEventListener('change', () => {
        const context = getContext();
        if (!identity(context)) return refresh();
        context.chatMetadata[KEY] = enabled.checked;
        setPrompt(context);
        context.saveMetadataDebounced();
    });
    submit.addEventListener('click', async () => {
        const context = getContext();
        const who = identity(context);
        if (!who) return;
        const key = JSON.stringify(who.scope);
        const original = input.value;
        submit.disabled = true;
        try {
            const data = JSON.parse(original);
            if (!Array.isArray(data) || data.some(x => !x || typeof x !== 'object' || Array.isArray(x))) {
                throw new Error('Paste a JSON array of event objects.');
            }
            const anchors = await selectedAnchors(context.chat);
            if (anchor.checked && !anchors.length) throw new Error('No usable source message (empty chat or more than 2,048 messages). Uncheck only for explicitly branch-level facts.');
            if (JSON.stringify(identity(getContext())?.scope) !== key) return;
            const events = data.map(event => ({ ...event, anchor: anchor.checked ? anchors.at(-1) : null }));
            const result = await request(context, 'append', { scope: who.scope, events, anchors });
            if (currentChatKey === key) {
                status.textContent = 'Published ' + result.added + ' new event(s).';
                if (input.value === original) input.value = '';
            }
        } catch (error) {
            if (currentChatKey === key) status.textContent = error.message;
        } finally {
            refresh();
        }
    });
    panel.cleanup = () => ctx.eventSource.removeListener(ctx.eventTypes.CHAT_CHANGED, refresh);
    refresh();
}

export function dispose() {
    active = false;
    panel?.cleanup?.();
    panel?.remove();
    panel = undefined;
    delete globalThis.semanticaStoryMemoryIntercept;
    setPrompt(getContext());
}
