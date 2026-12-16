/** Bounded, best-effort draft work for the opted-in foreground chat. Never writes story memory. */
export function createAutoDraftQueue({ extract, isCurrent, update, limit = 8 }) {
    const records = new Map();
    const seen = new Set();
    let running;
    let scheduled = false;

    function rows() {
        return [...records.values()];
    }

    function refresh() {
        for (const [id, entry] of records) {
            if (!isCurrent(entry.source)) {
                records.delete(id);
                if (running?.entry === entry) running.controller.abort();
            }
        }
        update(rows());
    }

    function schedule() {
        if (scheduled || running) return;
        scheduled = true;
        setTimeout(pump, 0);
    }

    async function pump() {
        scheduled = false;
        if (running) return;
        refresh();
        const entry = rows().find(row => row.state === 'pending');
        if (!entry) return;
        const controller = new AbortController();
        const job = { entry, controller };
        running = job;
        entry.state = 'running';
        update(rows());
        try {
            const items = await extract(entry.source.excerpt, { signal: controller.signal });
            if (!controller.signal.aborted && isCurrent(entry.source)) {
                entry.state = items.length ? 'ready' : 'empty';
                entry.items = items;
            }
        } catch {
            if (!controller.signal.aborted && isCurrent(entry.source)) entry.state = 'failed';
        } finally {
            if (running === job) running = undefined;
            refresh();
            scheduleIfPending();
        }
    }

    function scheduleIfPending() {
        if (rows().some(row => row.state === 'pending')) schedule();
    }

    function offer(source) {
        refresh();
        if (!isCurrent(source) || seen.has(source.id)) return false;
        if (records.size >= limit) {
            const oldest = rows().find(row => !['running', 'pending'].includes(row.state));
            if (!oldest) return false;
            records.delete(oldest.source.id);
        }
        seen.add(source.id);
        // Single foreground session, at most 2,048 turns; allow old ids to age out after edits.
        if (seen.size > 4096) seen.delete(seen.values().next().value);
        records.set(source.id, { source, state: 'pending' });
        update(rows());
        schedule();
        return true;
    }

    function retry(id) {
        const entry = records.get(id);
        if (!entry || entry.state !== 'failed' || !isCurrent(entry.source)) return false;
        entry.state = 'pending';
        update(rows());
        schedule();
        return true;
    }

    return {
        offer, retry, refresh,
        removeCandidate(id, candidate) {
            const entry = records.get(id);
            if (!entry?.items) return;
            entry.items = entry.items.filter(item => item !== candidate);
            if (!entry.items.length) entry.state = 'empty';
            refresh();
        },
        reset() {
            running?.controller.abort();
            records.clear();
            seen.clear();
            update(rows());
        },
    };
}
