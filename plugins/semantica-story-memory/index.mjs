import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { WorkerBusy, workerPool } from './worker-pool.mjs';

export const info = {
    id: 'semantica-story-memory',
    name: 'Semantica Story Memory',
    description: 'Opt-in story events and character-scoped fact recall.',
};

const worker = fileURLToPath(new URL('./memory.py', import.meta.url));

const persistentWorker = fileURLToPath(new URL('./worker.py', import.meta.url));
let pool;

export async function exit() {
    pool?.close();
    pool = undefined;
}

const decisionWorker = fileURLToPath(new URL('./decision.py', import.meta.url));

function run(python, args, body, timeout = 8_000, responseLimit = 32_768) {
    return new Promise((resolve, reject) => {
        const child = spawn(python, ['-X', 'utf8', ...args], {
            stdio: ['pipe', 'pipe', 'ignore'], timeout, windowsHide: true,
        });
        let output = '';
        child.stdout.setEncoding('utf8');
        child.stdout.on('data', (chunk) => {
            output += chunk;
            if (Buffer.byteLength(output) > responseLimit) {
                child.kill();
                reject(new Error('Worker output limit'));
            }
        });
        child.once('error', reject);
        child.once('close', (code) => {
            try {
                if (code !== 0) throw new Error('Worker failed');
                resolve(JSON.parse(output));
            } catch (error) {
                reject(error);
            }
        });
        child.stdin.on('error', reject);
        child.stdin.end(body);
    });
}

export async function init(router) {
    const python = process.env.SEMANTICA_STORY_PYTHON;
    if (!python || !path.isAbsolute(python)) return;
    let pendingDecisions = 0;
    router.post('/decision', async (req, res) => {
        res.set('Cache-Control', 'no-store');
        if (!req.user?.directories?.root) return res.status(403).json({ error: 'No authenticated SillyTavern data directory.' });
        if (!process.env.SEMANTICA_STORY_DECISION_CONFIG) return res.json({ status: 'off' });
        const body = JSON.stringify(req.body ?? null);
        if (Buffer.byteLength(body) > 8192) return res.status(413).json({ error: 'Request is too large.' });
        if (pendingDecisions >= 2) return res.json({ status: 'unavailable' });
        pendingDecisions++;
        try {
            const result = await run(python, [decisionWorker], body, 10_000);
            return res.status(result.error ? 400 : 200).json(result);
        } catch {
            return res.json({ status: 'unavailable' });
        } finally {
            pendingDecisions--;
        }
    });
    let inFlight = 0;
    const oneShot = process.env.STORY_MEMORY_WORKER === 'oneshot';
    const localPool = oneShot ? null : workerPool(python, persistentWorker);
    pool = localPool;
    for (const op of ['append', 'recall', 'fork', 'preview', 'catalog', 'impact', 'drafts', 'graph-status']) {
        router.post('/' + op, async (req, res) => {
            res.set('Cache-Control', 'no-store');
            const root = req.user?.directories?.root;
            if (!root) return res.status(403).json({ error: 'No authenticated SillyTavern data directory.' });
            const body = JSON.stringify(req.body ?? null);
            if (Buffer.byteLength(body) > 180_000) return res.status(413).json({ error: 'Request is too large.' });
            if (oneShot && inFlight >= 4) return res.status(503).json({ error: 'Story memory is busy.' });
            if (oneShot) inFlight++;
            try {
                const db = path.join(root, 'semantica-story-memory.sqlite3');
                const start = performance.now();
                const { result, dispatchMs, queueMs, totalMs } = oneShot
                    ? { result: await run(python, [worker, db, op], body, 8_000, op === 'drafts' ? 1_048_576 : 32_768), totalMs: performance.now() - start }
                    : await localPool.run(db, op, req.body ?? null);
                const stages = [['story_worker', totalMs], ['story_queue', queueMs], ['story_dispatch', dispatchMs]];
                res.set('Server-Timing', stages.filter(([, ms]) => Number.isFinite(ms))
                    .map(([name, ms]) => name + ';dur=' + ms.toFixed(3)).join(', '));
                return res.status(result.error ? 400 : 200).json(result);
            } catch (error) {
                if (error instanceof WorkerBusy) return res.status(503).json({ error: 'Story memory is busy.' });
                return res.status(503).json({ error: 'Story memory worker unavailable. Check SEMANTICA_STORY_PYTHON.' });
            } finally {
                if (oneShot) inFlight--;
            }
        });
    }
}
