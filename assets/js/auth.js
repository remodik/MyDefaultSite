import { authApi } from './api.js';

let currentUser = null;
let sessionVersion = 0;

export function getUser() {
    return currentUser;
}

export function isAuthenticated() {
    return currentUser !== null;
}

export function isAdmin() {
    return currentUser?.role === 'admin';
}

function setCurrentUser(user) {
    ++sessionVersion;
    currentUser = user;
    window.dispatchEvent(new CustomEvent('auth-changed'));
}

export async function initializeAuth() {
    const version = sessionVersion;
    try {
        localStorage.removeItem('auth_token');
        localStorage.removeItem('user');
    } catch { }
    const user = await authApi.getMe({
        expireSession: false,
        signal: AbortSignal.timeout(10000),
    }).catch(() => null);
    if (version === sessionVersion) setCurrentUser(user);
}

export async function login() {
    const version = ++sessionVersion;
    const user = await authApi.getMe();
    if (version === sessionVersion) setCurrentUser(user);
    return user;
}

export async function logout() {
    const version = sessionVersion;
    await authApi.logout();
    if (version === sessionVersion) setCurrentUser(null);
}

if (typeof window !== 'undefined') {
    window.addEventListener('auth-expired', () => {
        if (!isAuthenticated()) return;
        setCurrentUser(null);
        if (window.location.pathname !== '/login') window.location.replace('/login');
    });
}
