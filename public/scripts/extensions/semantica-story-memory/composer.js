import { extractCandidates, MAX_EXCERPT_LENGTH } from './extract.js';
import { createAutoDraftQueue } from './auto-drafts.js';

function elem(parent, tag, text = '') {
    const el = document.createElement(tag);
    el.textContent = text;
    parent.append(el);
    return el;
}

function button(parent, label) {
    const el = elem(parent, 'button', label);
    el.type = 'button';
    el.className = 'menu_button';
    return el;
}

const KINDS = [
    ['create', 'Establish a new fact'],
    ['private', 'Record a private scene'],
    ['revise', 'Revise a fact'],
    ['share', 'Disclose a fact to characters'],
    ['retract', 'Retract a fact for everyone'],
];
const MEMBERSHIP_MODES = new Set(['create', 'private', 'revise', 'share']);
const EXISTING_MODES = new Set(['revise', 'share', 'retract']);

export function mountStoryComposer(panel, host) {
    const editor = elem(panel, 'section');
    editor.setAttribute('aria-label', 'Story event review');
    elem(editor, 'h4', 'Review and publish story events');
    const operation = elem(elem(editor, 'label', 'Event type '), 'select');
    operation.setAttribute('aria-label', 'Event type');
    for (const [value, label] of KINDS) {
        const option = elem(operation, 'option', label);
        option.value = value;
    }

    const factGroup = elem(editor, 'div');
    const pick = elem(elem(factGroup, 'label', 'Active fact '), 'select');
    pick.setAttribute('aria-label', 'Active fact');
    const load = button(factGroup, 'Reload facts');
    const previous = button(factGroup, 'Previous facts');
    const next = button(factGroup, 'Next facts');
    const factLabel = elem(editor, 'label', 'Fact text ');
    const factText = elem(factLabel, 'textarea');
    factText.maxLength = 320;
    factText.rows = 2;
    factText.className = 'text_pole';
    const source = elem(elem(editor, 'label', 'Source label (optional) '), 'input');
    source.maxLength = 160;
    source.className = 'text_pole';
    const sourceNumber = elem(elem(editor, 'label', 'Source message number (1-based, blank = most recent) '), 'input');
    sourceNumber.type = 'number';
    sourceNumber.min = '1';
    sourceNumber.step = '1';
    sourceNumber.className = 'text_pole';
    const choices = elem(editor, 'fieldset');
    elem(choices, 'legend', 'Characters who will know');
    const choicesList = elem(choices, 'div');
    const privateNote = elem(editor, 'p', 'Private scenes are saved only in the story journal. A character or model may still repeat them in a later shared reply.');
    const extract = button(editor, 'Suggest candidates from source message');
    elem(editor, 'small', 'Suggestions send only the selected message to the configured Chat Completion provider. Nothing is saved until you review and publish.');
    const candidates = elem(editor, 'div');
    const autoLabel = elem(editor, 'label', 'Automatically draft from accepted replies ');
    const autoToggle = elem(autoLabel, 'input');
    autoToggle.type = 'checkbox';
    autoToggle.setAttribute('aria-label', 'Automatically draft from accepted replies');
    elem(editor, 'small', 'Opt in per chat. Sends only the selected reply to the configured Chat Completion provider. Drafts persist locally; nothing is published without review.');
    const drafts = elem(editor, 'details');
    drafts.open = true;
    const draftSummary = elem(drafts, 'summary', 'Background draft queue (0)');
    const draftRefresh = button(drafts, 'Refresh draft queue');
    const draftPause = button(drafts, 'Pause background extraction');
    const reviewSelected = button(drafts, 'Review selected drafts');
    const dismissSelected = button(drafts, 'Dismiss selected drafts');
    const draftStatus = elem(drafts, 'p');
    draftStatus.setAttribute('role', 'status');
    const draftRows = elem(drafts, 'div');
    const conflictButton = button(editor, 'Ask decision model about this revision');
    const conflictResult = elem(editor, 'p');
    conflictResult.setAttribute('aria-live', 'polite');
    const reviewButton = button(editor, 'Preview audience changes');
    const impact = elem(editor, 'div');
    const publish = button(editor, 'Publish reviewed event');
    const status = elem(editor, 'p');
    status.setAttribute('role', 'status');

    let scopeKey;
    let avatars = new Map();
    let facts = [];
    let page = 0;
    let more = false;
    let version = 0;
    let catalogVersion = 0;
    let review;
    let adopted;
    let extraction;
    let publishing = false;
    let disposed = false;
    let autoScope;
    let draftEpoch = 0;
    let recoveredDrafts = [];
    const selectedDrafts = new Set();

    const autoQueue = createAutoDraftQueue({
        extract: extractCandidates,
        context: draftContext,
        request: payload => req('drafts', payload),
        active: () => !disposed && host.enabled() && host.autoEnabled() && !host.autoPaused(),
        update: renderQueue,
        onError: error => { draftStatus.textContent = error; },
    });

    function lock() {
        const allowed = Boolean(scopeKey && host.enabled());
        const existing = EXISTING_MODES.has(operation.value);
        editor.hidden = !allowed;
        factGroup.hidden = !existing;
        factLabel.hidden = !['create', 'private', 'revise'].includes(operation.value);
        choices.hidden = !MEMBERSHIP_MODES.has(operation.value);
        privateNote.hidden = operation.value !== 'private';
        operation.disabled = factText.disabled = source.disabled = sourceNumber.disabled = publishing;
        choices.disabled = publishing;
        pick.disabled = load.disabled = publishing;
        previous.disabled = publishing || page === 0;
        next.disabled = publishing || !more;
        reviewButton.disabled = !allowed || publishing || (existing && !selectedFact());
        publish.disabled = !allowed || !review || publishing;
        extract.disabled = !allowed || publishing || Boolean(extraction) || operation.value !== 'create';
        autoToggle.disabled = !allowed;
        autoToggle.checked = allowed && host.autoEnabled();
        draftPause.disabled = !autoToggle.checked || publishing;
        draftPause.textContent = host.autoPaused() ? 'Resume background extraction' : 'Pause background extraction';
        reviewSelected.disabled = publishing || !recoveredDrafts.some(draft => selectedDrafts.has(draft.id) && draft.state === 'ready');
        dismissSelected.disabled = publishing || selectedDrafts.size === 0;
        conflictButton.hidden = !(operation.value === 'revise' && selectedFact() && !selectedFact().private);
        conflictResult.hidden = conflictButton.hidden;
        conflictButton.disabled = !allowed || publishing;
    }

    function change({ clearDraftEvidence = false } = {}) {
        version++;
        review = undefined;
        impact.replaceChildren();
        conflictResult.textContent = '';
        if (clearDraftEvidence) {
            if (adopted) factText.value = source.value = '';
            adopted = undefined;
            candidates.replaceChildren();
            extraction?.abort();
            extraction = undefined;
        }
        lock();
    }

    function selectedFact() {
        return facts.find(fact => fact.id === pick.value);
    }

    function rebuildChoices(initial) {
        choicesList.replaceChildren();
        const fact = selectedFact();
        const already = fact?.knowers ?? [];
        for (const [avatar, name] of avatars) {
            const label = elem(choicesList, 'label');
            const check = elem(label, 'input');
            check.type = 'checkbox';
            check.value = avatar;
            check.checked = initial.includes(avatar);
            check.disabled = operation.value === 'share' && already.includes(avatar);
            elem(label, 'span', ' ' + name + (check.disabled ? ' (already knows) ' : ' '));
        }
    }

    function selectFact() {
        const fact = selectedFact();
        factText.value = operation.value === 'revise' ? fact?.text ?? '' : '';
        rebuildChoices(operation.value === 'revise' ? fact?.knowers ?? [] : []);
        change({ clearDraftEvidence: true });
    }

    function snapshot() {
        const context = host.getContext();
        const scope = host.identity(context)?.scope;
        if (!scope || !host.enabled() || disposed) throw new Error('Select and enable a story chat first.');
        return { scope, key: JSON.stringify(scope), transcript: host.selectedTranscript(context.chat) };
    }

    function current(snap) {
        const context = host.getContext();
        return !disposed && host.enabled() && snap.key === JSON.stringify(host.identity(context)?.scope)
            && host.sameTranscript(snap.transcript, context.chat);
    }

    function sourceIndex(snap, mustExist) {
        const { chat } = host.getContext();
        const raw = sourceNumber.value;
        const index = raw === '' ? chat.findLastIndex(msg => !msg.is_system) : Number(raw) - 1;
        if (snap.transcript.originalLength !== snap.transcript.parts.length) throw new Error('Story events require at most 2,048 messages.');
        if (index < 0 && raw === '' && !mustExist) return -1;
        if (!Number.isInteger(index) || index < 0 || index >= chat.length || chat[index]?.is_system) {
            throw new Error('Choose a valid non-system message number.');
        }
        return index;
    }

    function req(op, body) {
        return host.request(host.getContext(), op, body);
    }

    function redrawCatalog(wanted = pick.value) {
        pick.replaceChildren();
        for (const fact of facts) {
            const option = elem(pick, 'option', fact.text + (fact.private ? ' [private scene]' : ''));
            option.value = fact.id;
        }
        if (facts.some(fact => fact.id === wanted)) pick.value = wanted;
        selectFact();
    }

    async function fetchCatalog(wantedPage = 0) {
        if (!EXISTING_MODES.has(operation.value)) return;
        const requestId = ++catalogVersion;
        const sameRequest = () => requestId === catalogVersion && EXISTING_MODES.has(operation.value);
        try {
            const snap = snapshot();
            const anchors = await host.selectedAnchors(snap.transcript.parts);
            if (!sameRequest() || !current(snap)) return;
            const result = await req('catalog', { scope: snap.scope, anchors, page: wantedPage });
            if (!sameRequest() || !current(snap)) return;
            ({ facts, more } = result);
            page = wantedPage;
            redrawCatalog();
            if (!facts.length) status.textContent = 'No active facts in this chat at this message selection.';
        } catch (error) {
            if (sameRequest()) status.textContent = error.message;
        }
    }

    function syncAutoScope() {
        const key = host.enabled() ? scopeKey : null;
        if (autoScope !== key) {
            autoScope = key;
            draftEpoch++;
            selectedDrafts.clear();
            draftStatus.textContent = '';
            autoQueue.reset();
            if (key) autoQueue.refresh();
        }
    }

    function refresh() {
        const context = host.getContext();
        const who = host.identity(context);
        const key = who && JSON.stringify(who.scope);
        const group = context.groups.find(group => String(group.id) === String(context.groupId));
        const members = (group?.members ?? [who?.viewer]).filter(Boolean);
        const nextAvatars = new Map(members.map(avatar => [avatar,
            context.characters.find(character => character.avatar === avatar)?.name ?? avatar]));
        const castChanged = JSON.stringify([...avatars]) !== JSON.stringify([...nextAvatars]);
        avatars = nextAvatars;
        if (scopeKey !== key) {
            scopeKey = key;
            catalogVersion++;
            facts = [];
            page = 0;
            more = false;
            operation.value = 'create';
            source.value = sourceNumber.value = factText.value = status.textContent = '';
            pick.replaceChildren();
            rebuildChoices([]);
            change({ clearDraftEvidence: true });
        } else if (castChanged) {
            rebuildChoices(selectedAudience());
            change();
        }
        if (!host.enabled()) change({ clearDraftEvidence: true });
        syncAutoScope();
        // A native reload can finish restoring messages without changing the scope ID.
        // Re-list on CHAT_CHANGED/panel refresh as well as on scope transitions.
        if (host.enabled()) autoQueue.refresh();
        lock();
    }

    function selectedAudience() {
        return [...choicesList.querySelectorAll('input:checked:not(:disabled)')].map(el => el.value);
    }

    function describe(state) {
        if (!state) return 'No active fact';
        return (state.private ? 'Private scene · ' : '') + state.text + ' · Knows: '
            + (state.knowers.map(id => avatars.get(id) ?? id).join(', ') || 'nobody');
    }

    async function makeReview() {
        change();
        const attempt = version;
        try {
            const snap = snapshot();
            const mode = operation.value;
            const existing = EXISTING_MODES.has(mode) ? selectedFact() : null;
            if (EXISTING_MODES.has(mode) && !existing) throw new Error('Choose an active fact.');
            const index = sourceIndex(snap, mode === 'private' || Boolean(adopted));
            if (adopted && (adopted.index !== index || adopted.key !== snap.key
                || !host.sameTranscript(adopted.transcript, host.getContext().chat))) {
                throw new Error('The source message changed. Request new suggestions or clear the draft.');
            }
            const id = adopted?.review?.event_id ?? crypto.randomUUID();
            const kind = mode === 'share' || mode === 'retract' ? mode : 'establish';
            const event = { id, kind, fact: existing?.id ?? id,
                source: source.value.trim() || (mode === 'private' ? 'Private scene' : index >= 0 ? 'Message ' + (index + 1) : 'Manual') };
            if (kind === 'establish') {
                event.text = factText.value.trim();
                if (!event.text) throw new Error('Enter the confirmed fact text.');
                if (mode === 'private' || existing?.private) event.private = true;
                if (adopted) event.evidence = { quote: adopted.quote };
            } else {
                event.revision = existing.revision;
            }
            if (kind !== 'retract') {
                event.knowers = selectedAudience();
                if (!event.knowers.length || event.knowers.length > 16) throw new Error('Select 1–16 characters.');
            }
            status.textContent = 'Checking audience changes…';
            const anchors = await host.selectedAnchors(snap.transcript.parts);
            if (!current(snap) || version !== attempt) return;
            event.anchor = index < 0 ? null : anchors[index];
            if (adopted?.review && adopted.review.anchor !== event.anchor) {
                throw new Error('The draft source no longer matches the selected reply.');
            }
            const base = { scope: snap.scope, anchors, expected_revision: existing?.revision ?? null };
            if (adopted?.review) base.draft_review = { id: adopted.review.id, candidate_index: adopted.review.candidate_index };
            const result = await req('impact', { ...base, event });
            if (!current(snap) || version !== attempt) return;
            review = { snap, request: { ...base, events: [event], expected_version: result.version } };
            elem(impact, 'p', 'Before: ' + describe(result.before));
            elem(impact, 'p', 'After: ' + describe(result.after));
            if (adopted) elem(impact, 'blockquote', adopted.quote);
            status.textContent = 'Nothing saved. Check the audience and publish when ready.';
        } catch (error) {
            if (version === attempt && !disposed) status.textContent = error.message;
        } finally {
            lock();
        }
    }

    async function publishReview() {
        if (!review || publishing || !current(review.snap)) return;
        const approved = review;
        publishing = true;
        lock();
        try {
            const result = await req('append', approved.request);
            if (current(approved.snap)) {
                autoQueue.refresh();
                change({ clearDraftEvidence: true });
                status.textContent = result.added ? 'Story event published.' : 'This reviewed event was already published.';
                factText.value = source.value = sourceNumber.value = '';
                rebuildChoices([]);
                void fetchCatalog();
                host.onPublished();
            }
        } catch (error) {
            // An ambiguous network failure leaves the approved event ID intact for an idempotent retry.
            if (current(approved.snap)) status.textContent = error.message;
        } finally {
            publishing = false;
            lock();
        }
    }

    function eligibleExcerpt(message) {
        return message && !message.is_user && !message.is_system && typeof message.mes === 'string'
            && message.mes.trim() && message.mes.trim() !== '...' && message.mes.length <= MAX_EXCERPT_LENGTH
            ? message.mes : null;
    }

    async function draftContext() {
        if (disposed || !host.enabled()) return null;
        const snap = snapshot();
        if (snap.transcript.originalLength > 2048) return null;
        const messages = host.getContext().chat.map(eligibleExcerpt);
        const anchors = await host.selectedAnchors(snap.transcript.parts);
        return { ...snap, anchors, current: () => current(snap), excerpt: index => messages[index] };
    }

    async function replyAccepted(index) {
        if (disposed || !host.enabled() || !host.autoEnabled() || host.autoPaused()) return;
        const context = host.getContext();
        const key = JSON.stringify(host.identity(context)?.scope);
        if (!Number.isInteger(index) || index < 0 || context.chat.length > 2048 || !eligibleExcerpt(context.chat[index])) return;
        const stamp = draftEpoch;
        const prefix = host.selectedTranscript(context.chat.slice(0, index + 1));
        try {
            const anchor = (await host.selectedAnchors(prefix.parts)).at(-1);
            const now = host.getContext();
            if (anchor && stamp === draftEpoch && !disposed && key === JSON.stringify(host.identity(now)?.scope)
                && host.sameTranscript(prefix, now.chat.slice(0, index + 1))) {
                autoQueue.offer({ key, anchor, index });
            }
        } catch {
            // Optional suggestions and secure-context hashing never block chat generation.
        }
    }

    function renderQueue(entries) {
        recoveredDrafts = entries;
        const shown = new Set(entries.map(entry => entry.id));
        for (const id of selectedDrafts) if (!shown.has(id)) selectedDrafts.delete(id);
        draftSummary.textContent = 'Background draft queue (' + entries.length + ')';
        draftRows.replaceChildren();
        const names = { queued: 'Queued', running: 'Extracting', ready: 'Ready for review', completed: 'No candidates', failed: 'Extraction unavailable' };
        for (const entry of entries) {
            if (!(entry.state in names)) continue;
            const row = elem(draftRows, 'div');
            const selectable = elem(elem(row, 'label'), 'input');
            selectable.type = 'checkbox';
            selectable.setAttribute('aria-label', 'Select draft for message ' + (entry.index + 1));
            selectable.checked = selectedDrafts.has(entry.id);
            selectable.addEventListener('change', () => {
                if (selectable.checked) selectedDrafts.add(entry.id);
                else selectedDrafts.delete(entry.id);
                lock();
            });
            elem(row, 'span', 'Message ' + (entry.index + 1) + ' · ' + names[entry.state]);
            if (entry.state === 'failed') {
                const retry = button(row, 'Retry extraction');
                retry.disabled = !host.autoEnabled() || host.autoPaused();
                retry.addEventListener('click', () => autoQueue.retry({ ...entry, key: scopeKey }));
            }
            if (entry.state === 'ready') button(row, 'Open background drafts').addEventListener('click', () => void openDrafts([entry]));
        }
        lock();
    }

    async function openDrafts(entries) {
        if (publishing) return;
        try {
            const view = await draftContext();
            if (!view?.current()) return;
            const valid = entries.filter(entry => entry.state === 'ready' && view.anchors[entry.index] === entry.anchor);
            if (!valid.length) return;
            if (operation.value !== 'create') {
                operation.value = 'create';
                operation.dispatchEvent(new Event('change'));
            }
            change({ clearDraftEvidence: true });
            for (const entry of valid) {
                const excerpt = view.excerpt(entry.index);
                if (!excerpt) continue;
                const queued = entry.candidates.map((item, index) => ({ item, index }))
                    .filter(({ item, index }) => !entry.consumed.includes(index) && !(entry.rejected ?? []).includes(index)
                        && excerpt.includes(item.quote))
                    .map(({ item, index }) => ({ ...item, review: {
                        id: entry.id, candidate_index: index, event_id: item.event_id, anchor: entry.anchor,
                    } }));
                if (!queued.length) continue;
                elem(candidates, 'h5', 'Message ' + (entry.index + 1));
                renderCandidates(queued, view, entry.index, true);
            }
            status.textContent = 'Background suggestions only. Review and publish explicitly.';
        } catch (error) {
            draftStatus.textContent = error.message;
        }
    }

    function advisoryText(result) {
        if (result.status === 'off') return 'No Semantica decision model is configured.';
        if (result.status === 'unavailable') return 'Decision model unavailable. Manual review can continue.';
        if (result.status === 'abstain') return 'Decision model abstained. Review the evidence yourself.';
        if (result.status !== 'ok') return 'No decision advice returned. Manual review can continue.';
        const labels = { confirmed: 'candidate fact', claim: 'character claim', speculation: 'speculation' };
        const opinion = labels[result.classification];
        const possibleConflict = { yes: 'possible conflict', no: 'no conflict flagged', uncertain: 'conflict uncertain' }[result.conflict];
        return 'Advice only: ' + [opinion, possibleConflict].filter(Boolean).join(' · ') + '. Nothing was published.';
    }

    async function advisory(button, output, body, valid) {
        if (button.disabled || !valid()) return;
        button.disabled = true;
        output.textContent = 'Requesting an optional second opinion…';
        try {
            const result = await req('decision', body);
            if (valid()) output.textContent = advisoryText(result);
        } catch {
            if (valid()) output.textContent = 'Decision model unavailable. Manual review can continue.';
        } finally {
            button.disabled = false;
        }
    }

    function renderCandidates(items, snap, index, append = false) {
        if (!append) candidates.replaceChildren();
        if (!items.length) elem(candidates, 'p', 'No usable factual candidates in the selected message.');
        for (const candidate of items) {
            const card = elem(candidates, 'div');
            const labels = { confirmed: 'Candidate fact', claim: 'Character claim', speculation: 'Speculation' };
            elem(card, 'strong', labels[candidate.classification]);
            elem(card, 'p', candidate.text);
            elem(card, 'blockquote', candidate.quote);
            const decision = button(card, 'Ask decision model about this candidate');
            decision.title = 'Sends only this candidate and quoted evidence to the configured decision model.';
            const result = elem(card, 'p');
            result.setAttribute('aria-live', 'polite');
            decision.addEventListener('click', () => void advisory(decision, result,
                { quote: candidate.quote, candidate: candidate.text },
                () => !publishing && result.isConnected && current(snap)));
            if (candidate.classification === 'confirmed') {
                button(card, 'Review this candidate').addEventListener('click', () => {
                    if (!current(snap) || publishing) return;
                    if (candidate.review) {
                        sourceNumber.value = String(index + 1);
                    } else if (sourceIndex(snap, true) !== index) {
                        return;
                    }
                    adopted = { ...snap, index, quote: candidate.quote, candidate, review: candidate.review };
                    factText.value = candidate.text;
                    source.value = 'Reviewed excerpt · Message ' + (index + 1);
                    change();
                    status.textContent = 'Draft only. Check this is true in the story and choose the characters who know.';
                });
            }
            button(card, 'Reject candidate').addEventListener('click', () => {
                if (publishing) return;
                if (adopted?.candidate === candidate) {
                    adopted = undefined;
                    factText.value = source.value = '';
                    change();
                }
                if (candidate.review) void autoQueue.reject(candidate.review.id, candidate.review.candidate_index);
                card.remove();
                status.textContent = 'Candidate rejected; no story memory was written.';
            });
        }
    }

    async function suggest() {
        if (publishing || operation.value !== 'create' || extraction) return;
        const controller = new AbortController();
        try {
            const snap = snapshot();
            const index = sourceIndex(snap, true);
            const excerpt = host.getContext().chat[index].mes;
            candidates.replaceChildren();
            extraction = controller;
            lock();
            status.textContent = 'Requesting suggestions for message ' + (index + 1) + '…';
            const items = await extractCandidates(excerpt, { signal: controller.signal });
            if (extraction !== controller || controller.signal.aborted || !current(snap)) return;
            renderCandidates(items, snap, index);
            status.textContent = 'Suggestions only. Claims and speculation cannot be published as facts from this list.';
        } catch (error) {
            if (!controller.signal.aborted && !disposed) status.textContent = error.message;
        } finally {
            if (extraction === controller) extraction = undefined;
            lock();
        }
    }

    operation.addEventListener('change', () => {
        catalogVersion++;
        facts = [];
        more = false;
        page = 0;
        status.textContent = '';
        redrawCatalog();
        void fetchCatalog();
    });
    pick.addEventListener('change', selectFact);
    load.addEventListener('click', () => void fetchCatalog(page));
    previous.addEventListener('click', () => void fetchCatalog(page - 1));
    next.addEventListener('click', () => void fetchCatalog(page + 1));
    for (const input of [source, factText, choicesList]) input.addEventListener('input', () => change());
    sourceNumber.addEventListener('input', () => change({ clearDraftEvidence: true }));
    reviewButton.addEventListener('click', () => void makeReview());
    publish.addEventListener('click', () => void publishReview());
    extract.addEventListener('click', () => void suggest());
    autoToggle.addEventListener('change', () => {
        host.setAuto(autoToggle.checked);
        if (!autoToggle.checked) autoQueue.pause();
        autoQueue.refresh();
        lock();
    });
    draftPause.addEventListener('click', () => {
        host.setAutoPaused(!host.autoPaused());
        if (host.autoPaused()) autoQueue.pause();
        autoQueue.refresh();
        lock();
    });
    draftRefresh.addEventListener('click', () => { draftStatus.textContent = ''; autoQueue.refresh(); });
    reviewSelected.addEventListener('click', () => void openDrafts(recoveredDrafts.filter(draft => selectedDrafts.has(draft.id))));
    dismissSelected.addEventListener('click', () => { void autoQueue.dismiss([...selectedDrafts]); });
    conflictButton.title = 'Sends the draft, chosen excerpt, and selected non-private fact to the configured decision model.';
    conflictButton.addEventListener('click', async () => {
        try {
            const snap = snapshot();
            const fact = selectedFact();
            const draft = factText.value.trim();
            if (!fact || fact.private || !draft || operation.value !== 'revise') return;
            const index = sourceIndex(snap, true);
            const excerpt = host.getContext().chat[index].mes;
            if (typeof excerpt !== 'string' || !excerpt.trim() || excerpt.length > 600) {
                conflictResult.textContent = 'Choose a source message up to 600 characters for decision review.';
                return;
            }
            const stamp = version;
            await advisory(conflictButton, conflictResult, { quote: excerpt, candidate: draft, existing: fact.text },
                () => !publishing && stamp === version && current(snap));
        } catch (error) {
            conflictResult.textContent = error.message;
        }
    });
    return {
        refresh, replyAccepted: index => { void replyAccepted(index); },
        messagesChanged: () => {
            change({ clearDraftEvidence: true });
            autoQueue.refresh();
        },
        dispose: () => { disposed = true; catalogVersion++; extraction?.abort(); autoQueue.reset(); },
    };
}
