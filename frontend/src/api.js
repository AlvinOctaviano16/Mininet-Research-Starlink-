import { FETCH_TIMEOUT_MS } from './config.js';
import { fromLegacy, fromSnapshot } from './model.js';

const RETRY_SNAPSHOT_MS = 30000;

export class ApiClient {
    constructor(base, fetchFn = (...args) => fetch(...args)) {
        this.base = base;
        this.fetch = fetchFn;
        this.snapshotRetryAt = 0;
    }

    async #get(path) {
        return this.fetch(this.base + path, {
            cache: 'no-store', signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
        });
    }

    async #json(path) {
        const res = await this.#get(path);
        if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
        return res.json();
    }

    /** Pakai /api/snapshot bila ada; bila 404, pakai dua endpoint lama. */
    async load(now = Date.now()) {
        if (now >= this.snapshotRetryAt) {
            const res = await this.#get('/api/snapshot');
            if (res.ok) return fromSnapshot(await res.json());
            if (res.status !== 404) throw new Error(`/api/snapshot: HTTP ${res.status}`);
            this.snapshotRetryAt = now + RETRY_SNAPSHOT_MS;
        }
        const [sats, state] = await Promise.all([
            this.#json('/api/satellites'), this.#json('/api/state')]);
        return fromLegacy(sats, state);
    }
}

/**
 * Jadwal tetap: poll berikutnya dihitung dari awal poll sebelumnya, bukan dari
 * akhir render. Poll yang masih berjalan tidak pernah ditumpuk.
 */
export function startPolling(task, intervalMs) {
    let busy = false;
    const run = async () => {
        if (busy) return;
        busy = true;
        try { await task(); } finally { busy = false; }
    };
    run();
    const timer = setInterval(run, intervalMs);
    return () => clearInterval(timer);
}
