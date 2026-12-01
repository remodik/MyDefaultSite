const API_URL = (function() {
    if (typeof window !== 'undefined' && window.APP_CONFIG?.API_URL !== undefined) {
        return window.APP_CONFIG.API_URL;
    }
    return '';
})();

export function resolveApiUrl(url, { allowDataImage = false } = {}) {
    const value = String(url ?? '').trim();
    if (!value || /[\u0000-\u0020\u007f\\]/.test(value)) return '';
    if (allowDataImage && /^data:image\/(?:png|jpeg|gif|webp|avif);base64,[a-z0-9+/]+={0,2}$/i.test(value)) {
        return value;
    }
    if (/^https?:\/\//i.test(value)) {
        try {
            const parsed = new URL(value);
            return parsed.username || parsed.password ? '' : parsed.href;
        } catch {
            return '';
        }
    }
    if (!value.startsWith('/') || value.startsWith('//')) return '';
    return `${API_URL.replace(/\/+$/, '')}${value}`;
}

export async function apiFetch(endpoint, { expireSession = true, ...options } = {}) {
    const response = await fetch(`${API_URL}${endpoint}`, { ...options, credentials: 'include' });
    if (response.status === 401 && expireSession) window.dispatchEvent(new CustomEvent('auth-expired'));
    return response;
}

// Читает файл и возвращает его содержимое в base64 (без data:-префикса).
function fileToBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error('Не удалось прочитать файл'));
        reader.onload = () => {
            const result = String(reader.result || '');
            const comma = result.indexOf(',');
            resolve(comma >= 0 ? result.slice(comma + 1) : result);
        };
        reader.readAsDataURL(file);
    });
}

async function apiRequest(endpoint, { responseType = 'json', ...options } = {}) {
    const response = await apiFetch(endpoint, {
        ...options,
        headers: { 'Content-Type': 'application/json', ...options.headers },
    });
    return readApiResponse(response, responseType);
}

async function formDataRequest(endpoint, formData, options = {}) {
    const response = await apiFetch(endpoint, { ...options, body: formData });
    return readApiResponse(response);
}

export function extractErrorMessage(error) {
    const detail = error?.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
        return detail.map((entry) => entry?.msg).filter((message) => typeof message === 'string').join('. ');
    }
    return '';
}

export async function readApiResponse(response, responseType = 'json') {
    if (response.status === 204 || response.status === 205) return null;
    const contentType = response.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase();
    const isJson = contentType === 'application/json' || contentType?.endsWith('+json');
    if (!response.ok) {
        const error = isJson ? await response.json().catch(() => null) : null;
        throw Object.assign(new Error(extractErrorMessage(error) || `HTTP ${response.status}`), {
            status: response.status,
        });
    }
    if (responseType === 'blob') return response.blob();
    if (!isJson) return null;
    const body = await response.text();
    return body.trim() ? JSON.parse(body) : null;
}

export const authApi = {
    async register(username, password, email = null) {
        const body = { username, password };
        if (email) body.email = email;
        return apiRequest('/api/auth/register', {
            expireSession: false,
            method: 'POST',
            body: JSON.stringify(body),
        });
    },
    
    async login(username, password) {
        return apiRequest('/api/auth/login', {
            expireSession: false,
            method: 'POST',
            body: JSON.stringify({ username, password }),
        });
    },

    async googleLogin(credential) {
        return apiRequest('/api/auth/google', {
            expireSession: false,
            method: 'POST',
            body: JSON.stringify({ credential }),
        });
    },
    
    async linkGoogle(credential, password) {
        return apiRequest('/api/auth/google/link', {
            method: 'POST',
            body: JSON.stringify({ credential, password }),
        });
    },

    async getMe(options) {
        return apiRequest('/api/auth/me', options);
    },

    async logout() {
        return apiRequest('/api/auth/logout', { method: 'POST', signal: AbortSignal.timeout(10000) });
    },
    
    async requestPasswordReset(email) {
        return apiRequest('/api/auth/password-reset-request', {
            method: 'POST',
            body: JSON.stringify({ email }),
        });
    },

    async verifyResetToken(token) {
        return apiRequest(`/api/auth/password-reset/verify?token=${encodeURIComponent(token)}`);
    },

    async resetPassword(token, newPassword) {
        return apiRequest('/api/auth/password-reset', {
            expireSession: false,
            method: 'POST',
            body: JSON.stringify({
                token,
                new_password: newPassword,
            }),
        });
    },
};

export const projectsApi = {
    async getAll() {
        return apiRequest('/api/projects');
    },
    
    async getById(id) {
        return apiRequest(`/api/projects/${encodeURIComponent(id)}`);
    },
    
    async create(name, description = '') {
        return apiRequest('/api/projects', {
            method: 'POST',
            body: JSON.stringify({ name, description }),
        });
    },
    
    async update(id, data) {
        return apiRequest(`/api/projects/${encodeURIComponent(id)}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },
    
    async delete(id) {
        return apiRequest(`/api/projects/${encodeURIComponent(id)}`, {
            method: 'DELETE',
        });
    },
};

export const filesApi = {
    async getById(id) {
        return apiRequest(`/api/files/${encodeURIComponent(id)}`);
    },
    
    async create(projectId, name, content = '', fileType = '', parentPath = '', isFolder = false) {
        return apiRequest('/api/files', {
            method: 'POST',
            body: JSON.stringify({
                project_id: projectId,
                name,
                content,
                file_type: fileType,
                parent_path: parentPath,
                is_folder: isFolder
            }),
        });
    },
    
    async upload(projectId, file, parentPath = '', signal) {
        // Содержимое отправляем в base64, иначе WAF перед бэкендом блокирует
        // загрузку файлов с «кодом» (видит SQL/shell-паттерны в теле и режет 403).
        const b64 = await fileToBase64(file);
        const formData = new FormData();
        formData.append('project_id', projectId);
        formData.append('file', new Blob([b64], { type: 'text/plain' }), file.name);
        formData.append('encoding', 'base64');
        if (parentPath) {
            formData.append('parent_path', parentPath);
        }

        return formDataRequest('/api/files/upload', formData, { method: 'POST', signal });
    },
    async update(id, data) {
        return apiRequest(`/api/files/${encodeURIComponent(id)}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },
    
    async delete(id) {
        return apiRequest(`/api/files/${encodeURIComponent(id)}`, {
            method: 'DELETE',
        });
    },

    async move(id, newParentPath) {
        return apiRequest(`/api/files/${encodeURIComponent(id)}/move`, {
            method: 'PUT',
            body: JSON.stringify({
                new_parent_path: newParentPath,
            }),
        });
    },

    async rename(id, newName) {
        return apiRequest(`/api/files/${encodeURIComponent(id)}/rename?new_name=${encodeURIComponent(newName)}`, {
            method: 'PUT',
        });
    },

    async createFolder(projectId, name, parentPath = '') {
        return apiRequest(`/api/folders`, {
            method: 'POST',
            body: JSON.stringify({
                project_id: projectId,
                name,
                parent_path: parentPath,
            }),
        })
    }
};

export const servicesApi = {
    async getAll() {
        return apiRequest('/api/services');
    },
    
    async create(data) {
        return apiRequest('/api/services', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },
    
    async update(id, data) {
        return apiRequest(`/api/services/${encodeURIComponent(id)}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },
    
    async delete(id) {
        return apiRequest(`/api/services/${encodeURIComponent(id)}`, {
            method: 'DELETE',
        });
    },
};

export const contactApi = {
    async send(data) {
        return apiRequest('/api/contact', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },
};

export const donateApi = {
    // Создаёт платёж ЮKassa и возвращает { confirmation_url } для редиректа.
    async create(amount, message = null) {
        const body = { amount };
        if (message) body.message = message;
        return apiRequest('/api/donate', {
            method: 'POST',
            body: JSON.stringify(body),
        });
    },
};

export const adminApi = {
    async getUsers() {
        return apiRequest('/api/admin/users');
    },
    
    async updateUserRole(userId, role) {
        return apiRequest(`/api/admin/users/${encodeURIComponent(userId)}/role?role=${encodeURIComponent(role)}`, {
            method: 'PUT',
        });
    },
    
    async resetUserPassword(userId) {
        return apiRequest(`/api/admin/reset-password/${encodeURIComponent(userId)}`, {
            method: 'POST',
        });
    },
    
    async getResetRequests() {
        return apiRequest('/api/admin/reset-requests');
    },
};

export const meApi = {
    async get() {
        return apiRequest('/api/me');
    },

    async getProfile() {
        return apiRequest('/api/me/profile');
    },

    async updateProfile(data) {
        return apiRequest('/api/me/profile', {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },

    async uploadAvatar(file) {
        const formData = new FormData();
        formData.append('file', file);
        return formDataRequest('/api/me/avatar', formData, {
            method: 'POST',
        });
    },

    async deleteAvatar() {
        return apiRequest('/api/me/avatar', {
            method: 'DELETE',
        });
    },

    async getConversations() {
        return apiRequest('/api/me/conversations');
    },
};

export const usersApi = {
    async search(query, limit = 20) {
        const q = (query || '').trim();
        if (!q) return [];
        return apiRequest(`/api/users/search?q=${encodeURIComponent(q)}&limit=${encodeURIComponent(limit)}`);
    },

    async getProfile(userId) {
        return apiRequest(`/api/users/${encodeURIComponent(userId)}/profile`);
    },
};

export const conversationsApi = {
    async createOrGet(userId) {
        return apiRequest('/api/conversations', {
            method: 'POST',
            body: JSON.stringify({ user_id: userId }),
        });
    },

    async getMessages(conversationId, { limit = 50, before = null } = {}) {
        const params = new URLSearchParams();
        params.set('limit', String(limit));
        if (before) params.set('before', before);
        return apiRequest(`/api/conversations/${encodeURIComponent(conversationId)}/messages?${params.toString()}`);
    },

    async sendMessage(conversationId, text) {
        return apiRequest(`/api/conversations/${encodeURIComponent(conversationId)}/messages`, {
            method: 'POST',
            body: JSON.stringify({ text }),
        });
    },
};

export function createChatWebSocket(onMessage, onOpen, onClose, onError) {
    let wsUrl;
    if (API_URL) {
        const wsProtocol = API_URL.startsWith('https') ? 'wss' : 'ws';
        wsUrl = API_URL.replace(/^https?/, wsProtocol);
    } else {
        const loc = window.location;
        const wsProtocol = loc.protocol === 'https:' ? 'wss:' : 'ws:';
        wsUrl = `${wsProtocol}//${loc.host}`;
    }
    
    const ws = new WebSocket(`${wsUrl}/api/ws/chat`, ['chat']);

    // Пока чат открыт, живое состояние сокета — самый точный сигнал для
    // индикатора связи в статус-баре (слушатель в navbar.js).
    emitBackendStatus('connecting');

    ws.onopen = () => {
        emitBackendStatus('connected');
        if (onOpen) onOpen();
    };

    ws.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (onMessage) onMessage(data);
    };

    ws.onclose = (event) => {
        emitBackendStatus('offline');
        if (onClose) onClose(event);
    };

    ws.onerror = (error) => {
        console.error('WebSocket error', error);
        emitBackendStatus('offline');
        if (onError) onError(error);
    };

    return ws;
}

function emitBackendStatus(state) {
    if (typeof window === 'undefined') return;
    window.dispatchEvent(new CustomEvent('backend-status', {
        detail: { state, source: 'websocket' },
    }));
}

export function clearChatWebSocketStatus() {
    emitBackendStatus('inactive');
}

export { API_URL };

export const coursesApi = {
    async getAll() {
        return apiRequest('/api/courses');
    },
    async getAllAdmin() {
        return apiRequest('/api/courses/all');
    },
    async getById(id) {
        return apiRequest(`/api/courses/${encodeURIComponent(id)}`);
    },
    async create(data) {
        return apiRequest('/api/courses', {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },
    async update(id, data) {
        return apiRequest(`/api/courses/${encodeURIComponent(id)}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },
    async delete(id) {
        return apiRequest(`/api/courses/${encodeURIComponent(id)}`, { method: 'DELETE' });
    },
    async createPart(courseId, data) {
        return apiRequest(`/api/courses/${encodeURIComponent(courseId)}/parts`, {
            method: 'POST',
            body: JSON.stringify(data),
        });
    },
    async updatePart(courseId, partId, data) {
        return apiRequest(`/api/courses/${encodeURIComponent(courseId)}/parts/${encodeURIComponent(partId)}`, {
            method: 'PUT',
            body: JSON.stringify(data),
        });
    },
    async deletePart(courseId, partId) {
        return apiRequest(`/api/courses/${encodeURIComponent(courseId)}/parts/${encodeURIComponent(partId)}`, {
            method: 'DELETE',
        });
    },
    async getPartContent(courseId, partId) {
        return apiRequest(`/api/courses/${encodeURIComponent(courseId)}/parts/${encodeURIComponent(partId)}/content`);
    },
    async purchaseCourse(courseId) {
        return apiRequest(`/api/courses/${encodeURIComponent(courseId)}/purchase`, { method: 'POST' });
    },
    async purchasePart(courseId, partId) {
        return apiRequest(
            `/api/courses/${encodeURIComponent(courseId)}/parts/${encodeURIComponent(partId)}/purchase`,
            { method: 'POST' },
        );
    },
    async getMyPurchases() {
        return apiRequest('/api/me/purchases');
    },
};

export const adminPurchasesApi = {
    async getAll(status = null) {
        const qs = status ? `?status=${encodeURIComponent(status)}` : '';
        return apiRequest(`/api/admin/purchases${qs}`);
    },
    async updateStatus(purchaseId, status) {
        return apiRequest(
            `/api/admin/purchases/${encodeURIComponent(purchaseId)}/status?status=${encodeURIComponent(status)}`,
            { method: 'PUT' },
        );
    },
};

export const adminDonationsApi = {
    async getAll(status = null) {
        const qs = status ? `?status=${encodeURIComponent(status)}` : '';
        return apiRequest(`/api/admin/donations${qs}`);
    },
};

export const automuteApi = {
    async subscribe(plan) {
        return apiRequest('/api/automute/subscribe', {
            method: 'POST',
            body: JSON.stringify({ plan }),
        });
    },
    async getMySubscription() {
        return apiRequest('/api/automute/me/subscription');
    },
    async getMyLogs(limit = 50, offset = 0) {
        return apiRequest(`/api/automute/me/logs?limit=${encodeURIComponent(limit)}&offset=${encodeURIComponent(offset)}`);
    },
    async getScreenshot(logId) {
        return apiRequest(`/api/automute/log/${encodeURIComponent(logId)}/screenshot`, { responseType: 'blob' });
    },
};

export const adminAutomuteApi = {
    async getPurchases(status = null) {
        const qs = status ? `?status=${encodeURIComponent(status)}` : '';
        return apiRequest(`/api/automute/admin/purchases${qs}`);
    },
    async confirmPurchase(purchaseId) {
        return apiRequest(`/api/automute/admin/purchases/${encodeURIComponent(purchaseId)}/confirm`, { method: 'POST' });
    },
    async cancelPurchase(purchaseId) {
        return apiRequest(`/api/automute/admin/purchases/${encodeURIComponent(purchaseId)}/cancel`, { method: 'POST' });
    },
};
