import { router } from './router.js';
import { renderNavbar } from './components/navbar.js';
import { apiFetch, meApi } from './api.js';
import { getUser, initializeAuth } from './auth.js';
import { applyUserAccentColor } from './utils.js';
import { getLang, applyDom } from './i18n.js';

import * as homePage from './pages/home.js';
import * as loginPage from './pages/login.js';
import * as registerPage from './pages/register.js';
import * as passwordResetPage from './pages/password-reset.js';
import * as servicesPage from './pages/services.js';
import * as projectsPage from './pages/projects.js';
import * as projectDetailPage from './pages/project-detail.js';
import * as chatPage from './pages/chat.js';
import * as profilePage from './pages/profile.js';
import * as settingsPage from './pages/settings.js';
import * as contactPage from './pages/contact.js';
import * as botPage from './pages/bot.js';
import * as adminPanelPage from './pages/admin-panel.js';
import * as notFoundPage from './pages/not-found.js';
import * as privacyPage from './pages/privacy.js';
import * as termsPage from './pages/terms.js';
import * as worksPage from './pages/works.js';
import * as workDetailPage from './pages/work-detail.js';
import * as donatePage from './pages/donate.js';
import * as vaultPage from './pages/vault.js';
import * as coursesPage from './pages/courses.js';
import * as courseDetailPage from './pages/course-detail.js';
import * as courseReaderPage from './pages/course-reader.js';
import * as automutePage from './pages/automute.js';

document.addEventListener('error', (event) => {
    const image = event.target;
    if (!image.matches?.('img[data-course-cover]')) return;
    image.style.display = 'none';
    const fallback = image.nextElementSibling;
    if (fallback) fallback.style.display = 'flex';
}, true);

router.addRoute('/', homePage);
router.addRoute('/login', loginPage);
router.addRoute('/register', registerPage);
router.addRoute('/password-reset', passwordResetPage);
router.addRoute('/services', servicesPage, { waitForSession: true });
router.addRoute('/projects', projectsPage, { requireAuth: true });
router.addRoute('/projects/:id', projectDetailPage, { requireAuth: true });
router.addRoute('/chat', chatPage, { requireAuth: true });
router.addRoute('/profile', profilePage, { requireAuth: true });
router.addRoute('/settings', settingsPage, { requireAuth: true });
router.addRoute('/contact', contactPage);
router.addRoute('/bot', botPage);
router.addRoute('/admin', adminPanelPage, { requireAuth: true, requireAdmin: true });
router.addRoute('/works', worksPage, { waitForSession: true });
router.addRoute('/works/:slug', workDetailPage);
router.addRoute('/donate', donatePage);
router.addRoute('/vault', vaultPage, { requireAuth: true, requireAdmin: true });

router.addRoute('/privacy', privacyPage);
router.addRoute('/terms', termsPage);
router.setNotFound(notFoundPage);

router.addRoute('/courses', coursesPage, { waitForSession: true });
router.addRoute('/courses/:id', courseDetailPage, { waitForSession: true });
router.addRoute('/courses/:courseId/parts/:partId', courseReaderPage, { waitForSession: true });
router.addRoute('/automute', automutePage, { waitForSession: true });

// Статус-бар слушает это событие (см. navbar.js) — «Connected» больше
// не нарисован в разметке намертво.
function setBackendStatus(state) {
    window.dispatchEvent(new CustomEvent('backend-status', {
        detail: { state, source: 'health' },
    }));
}

async function checkBackendAwake() {
    setBackendStatus('connecting');

    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 30000);

    try {
        const res = await apiFetch('/api/health', {
            method: 'GET',
            cache: 'no-store',
            signal: controller.signal,
            expireSession: false,
        });
        setBackendStatus(res && res.ok ? 'connected' : 'offline');
    } catch {
        setBackendStatus('offline');
    } finally {
        clearTimeout(timeout);
    }
}

function initApp() {
    document.documentElement.lang = getLang();
    applyDom(document);

    renderNavbar();
    router.init(initializeAuth());
    void checkBackendAwake();
}

async function syncUserAccentColor() {
    const user = getUser();
    if (!user) {
        applyUserAccentColor(null);
        return;
    }

    try {
        const profile = await meApi.getProfile();
        if (getUser() === user) applyUserAccentColor(profile?.accent_color || null);
    } catch {
        if (getUser() === user) applyUserAccentColor(null);
    }
}

window.addEventListener('auth-changed', () => {
    syncUserAccentColor();
});

window.addEventListener('lang-changed', () => {
    applyDom(document);
    const path = window.location.pathname + window.location.search + window.location.hash;
    router.navigate(path, true);
});

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initApp);
} else {
    initApp();
}
