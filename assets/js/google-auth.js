import { authApi } from './api.js';
import { login } from './auth.js';

let googleSdk;
let initializedIdentity;
let activeButton;

function loadGoogleSdk() {
    if (window.google?.accounts?.id) return Promise.resolve(window.google.accounts.id);
    if (!googleSdk) {
        googleSdk = new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.src = 'https://accounts.google.com/gsi/client';
            script.async = true;
            const fail = () => {
                googleSdk = undefined;
                script.remove();
                reject(new Error('Google SDK failed to load'));
            };
            script.onload = () => {
                const identity = window.google?.accounts?.id;
                if (identity) resolve(identity);
                else fail();
            };
            script.onerror = fail;
            document.head.append(script);
        });
    }
    return googleSdk;
}

export function renderGoogleButton(containerId, { onSuccess, onError, onCredential } = {}) {
    const configId = window.APP_CONFIG?.GOOGLE_CLIENT_ID;
    const clientId = typeof configId === 'string' ? configId.trim() : '';
    const container = document.getElementById(containerId);
    if (!container || clientId.startsWith('REPLACE_WITH_') ||
        !/^[a-z0-9_-]+\.apps\.googleusercontent\.com$/i.test(clientId)) return;
    const button = { container, onSuccess, onError, onCredential };
    activeButton = button;

    loadGoogleSdk().then((identity) => {
        if (activeButton !== button || !container.isConnected) return;
        if (!initializedIdentity) {
            identity.initialize({ client_id: clientId, callback: handleCredential });
            initializedIdentity = identity;
        }
        initializedIdentity.renderButton(container, {
            theme: 'filled_black',
            size: 'large',
            width: 320,
            text: 'continue_with',
        });
    }).catch((error) => {
        if (activeButton === button) button.onError?.(error);
    });

    return () => {
        if (activeButton === button) activeButton = null;
    };
}

async function handleCredential({ credential }) {
    const button = activeButton;
    if (!button?.container.isConnected) return;
    try {
        if (button.onCredential) {
            button.onCredential(credential);
            return;
        }
        await authApi.googleLogin(credential);
        const user = await login();
        if (activeButton === button) button.onSuccess?.(user);
    } catch (error) {
        if (activeButton === button) button.onError?.(error);
    }
}
