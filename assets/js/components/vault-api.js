import { apiFetch, extractErrorMessage, readApiResponse } from '../api.js';

// Ошибка API vault: кроме текста несёт HTTP-статус и поля из detail
// (например current_hash при конфликте правок).
export class VaultApiError extends Error {
    constructor(message, status, data = {}) {
        super(message);
        this.status = status;
        this.data = data;
    }
}

function encodePath(path) {
    const segments = String(path).split('/');
    if (segments.some((part) => !part || part === '.' || part === '..')) {
        throw new VaultApiError('Недопустимый путь', 400);
    }
    return segments.map(encodeURIComponent).join('/');
}

async function request(endpoint, options = {}) {
    const headers = options.body ? { 'Content-Type': 'application/json' } : {};
    let response;
    try {
        response = await apiFetch(endpoint, { ...options, headers });
    } catch {
        throw new VaultApiError('Сервер недоступен. Проверьте соединение.', 0);
    }

    if (response.status === 401) {
        throw new VaultApiError('Сессия истекла — войдите заново.', 401);
    }
    if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        const detail = body.detail;
        if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
            throw new VaultApiError(detail.message || 'Ошибка запроса', response.status, detail);
        }
        const message = extractErrorMessage(body) || 'Ошибка запроса';
        throw new VaultApiError(message, response.status);
    }
    return readApiResponse(response);
}

function query(params) {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params || {})) {
        if (value !== undefined && value !== null && value !== '') {
            search.set(key, String(value));
        }
    }
    const text = search.toString();
    return text ? `?${text}` : '';
}

export const vaultApi = {
    settings: () => request('/api/vault/settings'),
    activity: () => request('/api/vault/activity').then(r => r.commits),
    issueToken: (data) => request('/api/vault/tokens', { method: 'POST', body: JSON.stringify(data) }),
    revokeToken: (id) => request(`/api/vault/tokens/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    decide: (id, approved, expectedHash) => request(`/api/vault/pending/${encodeURIComponent(id)}/decision`, {
        method: 'POST', body: JSON.stringify({ approved, expected_hash: expectedHash }),
    }),
    backlinks: (path) => request(`/api/vault/backlinks/${encodePath(path)}`).then(r => r.backlinks),
    graph: (filters) => request(`/api/vault/graph${query(filters)}`),
    localGraph: (path, depth) => request(`/api/vault/graph/local/${encodePath(path)}${query({ depth })}`),
    async events(signal, onEvent) {
        const res = await apiFetch('/api/vault/events', { signal });
        if (!res.ok) throw new VaultApiError('События недоступны', res.status);
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        let pending = '';
        try {
            while (true) {
                const { done, value } = await reader.read();
                if (done) return;
                pending += value;
                let end;
                while ((end = pending.search(/\r?\n\r?\n/)) >= 0) {
                    const frame = pending.slice(0, end);
                    pending = pending.slice(end).replace(/^\r?\n\r?\n/, '');
                    const data = frame.match(/^data: (.*)$/m);
                    if (data) onEvent(JSON.parse(data[1]));
                }
                if (pending.length > 65536) throw new Error('Invalid SSE frame');
            }
        } finally {
            await reader.cancel().catch(() => {});
            reader.releaseLock();
        }
    },
    listNotes: (filters) => request(`/api/vault/notes${query(filters)}`).then((r) => r.notes),
    listTags: () => request('/api/vault/tags').then((r) => r.tags),
    readNote: (path) => request(`/api/vault/notes/${encodePath(path)}`),
    createNote: (path, content = '') =>
        request('/api/vault/notes', { method: 'POST', body: JSON.stringify({ path, content }) }),
    saveNote: (path, content, expectedHash) =>
        request(`/api/vault/notes/${encodePath(path)}`, {
            method: 'PUT',
            body: JSON.stringify({ content, expected_hash: expectedHash || null }),
        }),
    moveNote: (path, newPath) =>
        request('/api/vault/notes/move', { method: 'POST', body: JSON.stringify({ path, new_path: newPath }) }),
    trashNote: (path) =>
        request('/api/vault/notes/trash', { method: 'POST', body: JSON.stringify({ path }) }),
    render: (content, path) =>
        request('/api/vault/render', { method: 'POST', body: JSON.stringify({ content, path: path || null }) })
            .then((r) => r.html),

    async fileUrl(path, signal) {
        const response = await apiFetch(`/api/vault/files/${encodePath(path)}`, { signal });
        if (!response.ok) throw new VaultApiError('Файл недоступен', response.status);
        return URL.createObjectURL(await response.blob());
    },
};
