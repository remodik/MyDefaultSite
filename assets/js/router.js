import { isAdmin, isAuthenticated } from './auth.js';
import { t } from './i18n.js';

class Router {
    constructor() {
        this.routes = [];
        this.currentPage = null;
        this.notFoundHandler = null;
        this.navigationId = 0;
        this.sessionReady = null;
    }
    
    addRoute(path, handler, options = {}) {
        const pattern = path.replace(/:(\w+)/g, '(?<$1>[^/]+)');
        const regex = new RegExp(`^${pattern}$`);
        
        this.routes.push({
            path,
            regex,
            handler,
            ...options,
        });
    }
    
    setNotFound(handler) {
        this.notFoundHandler = handler;
    }
    
    matchRoute(path) {
        for (const route of this.routes) {
            const match = path.match(route.regex);
            if (match) {
                try {
                    const params = Object.fromEntries(
                        Object.entries(match.groups || {}).map(([key, value]) => [key, decodeURIComponent(value)]),
                    );
                    return { route, params };
                } catch (error) {
                    if (!(error instanceof URIError)) throw error;
                    return null;
                }
            }
        }
        return null;
    }
    
    async navigate(path, replace = false) {
        const navId = ++this.navigationId;
        const url = new URL(path, window.location.origin);
        const fullPath = url.pathname + url.search + url.hash;

        if (replace) {
            history.replaceState({ path: fullPath }, '', fullPath);
        } else {
            history.pushState({ path: fullPath }, '', fullPath);
        }

        const routePath = url.pathname;
        const { route, params } = this.matchRoute(routePath) || {};
        const previousPage = this.currentPage;
        this.currentPage = null;
        previousPage?.unmount?.();
        if (navId !== this.navigationId) return;

        const app = document.getElementById('app');
        if (this.sessionReady && (route?.requireAuth || route?.requireAdmin || route?.waitForSession)) {
            if (app) {
                const status = document.createElement('div');
                status.className = 'v1-loading';
                status.setAttribute('role', 'status');
                status.textContent = t('loading');
                app.replaceChildren(status);
            }
            await this.sessionReady;
        }
        if (navId !== this.navigationId) return;
        if (route?.requireAuth && !isAuthenticated()) return this.navigate('/login', true);
        if (route?.requireAdmin && !isAdmin()) return this.navigate('/', true);

        const page = route?.handler || this.notFoundHandler;
        if (app && page) {
            const result = page.render(params);
            const html = typeof result?.then === 'function' ? await result : result;
            if (navId !== this.navigationId) return;
            app.innerHTML = html;
            this.currentPage = page;
        }
        window.dispatchEvent(new CustomEvent('route-changed', { detail: { path: routePath } }));
        if (app && page && navId === this.navigationId) await page.mount?.(params);
    }

    init(sessionReady) {
        this.sessionReady = sessionReady?.finally(() => { this.sessionReady = null; });
        const currentPath = () => window.location.pathname + window.location.search + window.location.hash;
        window.addEventListener('popstate', () => {
            this.navigate(currentPath(), true);
        });

        document.addEventListener('click', (event) => {
            const link = event.target.closest('a[href]');
            if (link) {
                const href = link.getAttribute('href');
                if (href.startsWith('/') && !href.startsWith('//')) {
                    event.preventDefault();
                    this.navigate(href);
                }
            }
        });

        this.navigate(currentPath(), true);
    }
}

export const router = new Router();
