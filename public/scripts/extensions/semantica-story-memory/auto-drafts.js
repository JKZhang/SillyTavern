/**
 * Foreground provider runner for a server-side durable draft queue. The server owns leases, quotas,
 * candidate state and deduplication. Neither browser nor queue publishes a story event by itself.
 */
export function createAutoDraftQueue({ extract, context, request, active, update, onError, limit = 8 }) {
    const pending = new Map();
    let running;
    let epoch = 0;
    let revision = 0;
    let exportTimer;
    let workTimer;

    function valid(view, item) {
        return Boolean(view && view.key === item.key && view.anchors[item.index] === item.anchor && view.current());
    }

    function showError(error, stamp) {
        if (epoch === stamp) onError(error.message || 'Draft service unavailable.');
    }

    function refresh() {
        // A burst of message events should coalesce to one hash pass and list request.
        if (exportTimer !== undefined) clearTimeout(exportTimer);
        exportTimer = setTimeout(() => {
            exportTimer = undefined;
            void load();
        }, 25);
    }

    async function load() {
        const stamp = epoch;
        const ticket = ++revision;
        try {
            const view = await context();
            if (!view || stamp !== epoch || ticket !== revision || !view.current()) return;
            if (running?.item && !valid(view, running.item)) running.controller.abort();
            for (const [k, item] of pending) if (!valid(view, item)) pending.delete(k);
            const { drafts } = await request({ scope: view.scope, anchors: view.anchors, action: 'list' });
            if (stamp === epoch && ticket === revision && view.current()) update(drafts);
        } catch (error) {
            showError(error, stamp);
        }
    }

    function start() {
        if (running || !pending.size || workTimer !== undefined) return;
        workTimer = setTimeout(() => {
            workTimer = undefined;
            void pump();
        }, 0);
    }

    async function pump() {
        if (running || !pending.size || !active()) return;
        const item = pending.values().next().value;
        pending.delete(item.anchor);
        const stamp = epoch;
        const controller = new AbortController();
        const job = { item, controller };
        running = job;
        try {
            const view = await context();
            if (!valid(view, item) || !active() || stamp !== epoch) return;
            const excerpt = view.excerpt(item.index);
            if (!excerpt) return;
            const action = item.id ? { action: 'retry', id: item.id }
                : { action: 'reserve', index: item.index, anchor: item.anchor };
            const { draft, acquired } = await request({ scope: view.scope, anchors: view.anchors, ...action });
            if (!acquired || !draft?.lease) return;
            refresh();
            let result;
            try {
                // Never issue a new provider request if the chat changed during reservation.
                const accepted = await context();
                if (stamp !== epoch || !active() || !valid(accepted, item) || controller.signal.aborted) return;
                const candidates = await extract(excerpt, { signal: controller.signal });
                result = { action: 'complete', candidates };
            } catch {
                result = { action: 'fail' };
            }
            if (stamp !== epoch || controller.signal.aborted) return;
            const latest = await context();
            if (!valid(latest, item)) return;
            await request({ scope: latest.scope, anchors: latest.anchors, id: draft.id, lease: draft.lease, ...result });
        } catch (error) {
            showError(error, stamp);
        } finally {
            if (running === job) running = undefined;
            if (stamp === epoch) refresh();
            if (active()) start();
        }
    }

    function enqueue(item) {
        if (!active() || pending.has(item.anchor) || (running?.item.anchor === item.anchor && running.item.key === item.key) || pending.size >= limit) return false;
        pending.set(item.anchor, item);
        start();
        return true;
    }

    async function change(action, fields) {
        const stamp = epoch;
        try {
            const view = await context();
            if (!view || stamp !== epoch || !view.current()) return;
            await request({ scope: view.scope, anchors: view.anchors, action, ...fields });
            if (stamp === epoch) refresh();
        } catch (error) {
            showError(error, stamp);
        }
    }

    return {
        offer: enqueue,
        retry: enqueue,
        reject: (id, candidateIndex) => change('reject', { id, candidate_index: candidateIndex }),
        dismiss: ids => change('dismiss', { ids }),
        refresh,
        pause() { pending.clear(); },
        reset() {
            epoch++;
            revision++;
            pending.clear();
            running?.controller.abort();
            if (exportTimer !== undefined) clearTimeout(exportTimer);
            if (workTimer !== undefined) clearTimeout(workTimer);
            exportTimer = workTimer = undefined;
            update([]);
        },
    };
}
