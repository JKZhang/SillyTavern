import { spawn } from 'node:child_process';

export class WorkerBusy extends Error {}

/** One serial transport. Never respawn until the previous process has exited. */
export function workerPool(python, script, { limit = 4, timeout = 8000 } = {}) {
    let current;
    let active;
    let nextId = 0;
    let closed = false;
    const queue = [];

    function finish(job, error, value) {
        clearTimeout(job.timer);
        if (error) job.reject(error);
        else job.resolve(value);
    }

    function restart(state, error) {
        if (current !== state || state.terminating) return;
        state.terminating = true;
        if (active) {
            finish(active, error);
            active = undefined;
        }
        state.child.kill('SIGKILL');
    }

    function open() {
        const state = {
            child: spawn(python, ['-X', 'utf8', script], { stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true }),
            output: '', terminating: false,
        };
        current = state;
        // Ignore child errors after close/shutdown; each callback is generation-bound.
        state.child.once('error', error => restart(state, error));
        state.child.stdin.on('error', error => restart(state, error));
        state.child.stdout.setEncoding('utf8');
        state.child.stdout.on('data', data => {
            if (current !== state || state.terminating) return;
            state.output += data;
            const responseLimit = active?.call.operation === 'drafts' ? 1_048_576 : 36_000;
            if (Buffer.byteLength(state.output) > responseLimit + 1) return restart(state, Error('Worker response limit'));
            const newline = state.output.indexOf('\n');
            if (newline === -1) return;
            try {
                const { id, result, dispatchMs } = JSON.parse(state.output.slice(0, newline));
                if (!active || id !== active.id || newline !== state.output.length - 1
                    || !result || typeof result !== 'object' || Array.isArray(result)
                    || !Number.isFinite(dispatchMs) || dispatchMs < 0) throw Error('Worker protocol error');
                const job = active;
                active = undefined;
                state.output = '';
                finish(job, null, { result, dispatchMs, queueMs: job.sent - job.start, totalMs: performance.now() - job.start });
                drain();
            } catch (error) {
                restart(state, error);
            }
        });
        state.child.once('close', () => {
            if (current !== state) return;
            if (active) {
                finish(active, Error('Worker stopped'));
                active = undefined;
            }
            current = undefined;
            drain();
        });
        return state;
    }

    function drain() {
        if (closed || active || !queue.length || current?.terminating) return;
        const state = current ?? open();
        active = queue.shift();
        active.sent = performance.now();
        state.child.stdin.write(JSON.stringify(active.call) + '\n');
    }

    return {
        run(db, operation, body) {
            if (closed) return Promise.reject(Error('Worker pool closed'));
            if (queue.length + Number(!!active) >= limit) return Promise.reject(new WorkerBusy('Story memory is busy'));
            return new Promise((resolve, reject) => {
                const job = { id: ++nextId, start: performance.now(), resolve, reject };
                job.call = { id: job.id, db, operation, body };
                job.timer = setTimeout(() => {
                    if (job === active) {
                        restart(current, Error('Worker timed out'));
                    } else {
                        const i = queue.indexOf(job);
                        if (i !== -1) {
                            queue.splice(i, 1);
                            finish(job, Error('Worker queue timed out'));
                        }
                    }
                }, timeout);
                queue.push(job);
                drain();
            });
        },
        close() {
            closed = true;
            if (current) restart(current, Error('Worker pool closed'));
            for (const job of queue.splice(0)) finish(job, Error('Worker pool closed'));
        },
    };
}
