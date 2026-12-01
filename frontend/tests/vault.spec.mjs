import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, test } from '@playwright/test';

const root = fileURLToPath(new URL('../..', import.meta.url));
const require = createRequire(import.meta.url);
const purifier = join(dirname(require.resolve('dompurify')), 'purify.min.js');
const data = { path: 'demo.md', folder: '', title: 'Demo', content: 'original', hash: 'rev-0', links: [] };
const csp = JSON.parse(readFileSync(join(root, 'vercel.json'), 'utf8')).headers[0].headers[0].value;
const htmlPage = '<!doctype html><html><head><script src="/__vault_purify.js"></script></head><body><main id="ide-page"><div id="app"></div></main><div id="modal-container"></div></body></html>';

function renderMarkdown(markdown) {
    return execFileSync(process.env.TEST_BACKEND_PYTHON || 'python3', [
        '-c', 'import sys; from vault.markdown import parse; print(parse(sys.stdin.read()).html)',
    ], { env: { ...process.env, PYTHONPATH: join(root, 'backend') }, encoding: 'utf8', input: markdown });
}

function defer() {
    let resolve;
    const promise = new Promise((finish) => { resolve = finish; });
    return { promise, resolve };
}

async function prepare(page, { note = {}, save, source = false, graph = { nodes: [], edges: [] } } = {}) {
    const current = { ...data, ...note };
    await page.route('https://esm.sh/**', (route) => route.abort());
    await page.route('**/__vault_purify.js', (route) => route.fulfill({ path: purifier, contentType: 'text/javascript' }));
    await page.route('**/__vault_test__', (route) => route.fulfill({
        contentType: 'text/html', body: htmlPage, headers: { 'Content-Security-Policy': csp },
    }));
    await page.route('**/api/**', async (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === '/api/auth/me') return route.fulfill({ json: { id: 'tester', role: 'admin' } });
        if (path === '/api/vault/notes') return route.fulfill({ json: { notes: [current] } });
        if (path === '/api/vault/tags') return route.fulfill({ json: { tags: [] } });
        if (path === '/api/vault/notes/demo.md') {
            if (route.request().method() === 'PUT') return save(route, current);
            return route.fulfill({ json: current });
        }
        if (path.startsWith('/api/vault/backlinks/')) return route.fulfill({ json: { backlinks: [] } });
        if (path.startsWith('/api/vault/graph/')) return route.fulfill({ json: graph });
        if (path === '/api/vault/events') return route.fulfill({ status: 403 });
        return route.abort();
    });
    await page.goto('/__vault_test__');
    await page.evaluate(async (sourceMode) => {
        const [auth, { router }, vault] = await Promise.all([
            import('/assets/js/auth.js'),
            import('/assets/js/router.js'),
            import('/assets/js/pages/vault.js'),
        ]);
        if (sourceMode) localStorage.setItem('vault_mode', 'source');
        await auth.login();
        router.addRoute('/vault', vault);
        router.addRoute('/away', { render: () => '<h1>Another page</h1>' });
        window.navigateTest = (url) => router.navigate(url);
    }, source);
}

const openNote = (page) => page.evaluate(() => window.navigateTest('/vault?note=demo.md'));
const navigateAway = (page) => page.evaluate(() => window.navigateTest('/away'));

test('the production CSP permits the local editor and graph without esm.sh', async ({ page }) => {
    const requests = [];
    page.on('request', (request) => requests.push(new URL(request.url())));
    await prepare(page, {
        source: true,
        graph: { nodes: [{ id: 'demo.md', title: 'Demo', folder: '', tags: [] }], edges: [] },
    });
    await openNote(page);
    await expect(page.locator('.cm-content')).toHaveText('original');
    await expect(page.locator('#vault-graph svg')).toBeAttached();
    expect(requests.some((url) => url.pathname.endsWith('/vendor/vault-editor.js'))).toBe(true);
    expect(requests.some((url) => url.pathname.endsWith('/vendor/vault-force.js'))).toBe(true);
    expect(requests.some((url) => url.hostname === 'esm.sh')).toBe(false);
    expect(csp).not.toContain('esm.sh');
});

test('the Vault preview preserves tasklists and alignment with inert controls', async ({ page }) => {
    const html = renderMarkdown([
        '| left | middle | right |',
        '| :--- | :----: | ----: |',
        '| A | B | C |',
        '', '- [ ] open', '- [x] closed', '',
        '<script>window.unexpected = true</script>', '',
        '<div data-mode="source" style="position:fixed">ordinary text</div>',
        '<input type="text" name="unauthorized">',
        '<a href="#" data-conflict="overwrite">link</a>',
        '<img data-vault-src="../else.png" onerror="window.unexpected = true">',
    ].join('\n'));
    await prepare(page, { note: { html } });
    await openNote(page);
    const preview = page.locator('#vault-preview');
    const tasks = preview.getByRole('checkbox');
    await expect(tasks).toHaveCount(2);
    await expect(tasks.nth(1)).toBeChecked();
    await expect(tasks.nth(0)).not.toBeChecked();
    await expect(tasks.nth(0)).toBeDisabled();
    await expect(tasks.nth(1)).toBeDisabled();
    for (const [label, alignment] of [['left', 'left'], ['middle', 'center'], ['right', 'right']]) {
        await expect(preview.getByRole('columnheader', { name: label })).toHaveCSS('text-align', alignment);
    }
    await expect(preview.locator('[style], [name], [onerror], [data-mode], [data-conflict], [data-vault-src], script')).toHaveCount(0);
    expect(await page.evaluate(() => window.unexpected)).toBeUndefined();
});

for (const outcome of ['saved', 'network error']) {
    test(`navigation during a save preserves the last edit after ${outcome}`, async ({ page }) => {
        const firstResponse = defer();
        const writes = [];
        const errors = [];
        page.on('pageerror', (error) => errors.push(error.message));
        await prepare(page, {
            source: true,
            save: async (route, current) => {
                const write = route.request().postDataJSON();
                const position = writes.push(write);
                if (position === 1) {
                    await firstResponse.promise;
                    if (outcome === 'network error') return route.abort('failed');
                }
                current.hash = `rev-${position}`;
                current.content = write.content;
                await route.fulfill({ json: { hash: current.hash } });
            },
        });
        await openNote(page);
        const editor = page.locator('.vault-textarea, .cm-content');
        await editor.fill('first edit');
        await expect.poll(() => writes.length).toBe(1);
        await editor.fill('last edit');
        await page.locator('#vault-search').fill('pending search');
        await navigateAway(page);
        firstResponse.resolve();
        await expect(page.getByRole('heading', { name: 'Another page' })).toBeVisible();
        if (outcome === 'saved') await expect.poll(() => writes.length).toBe(2);
        await openNote(page);
        await expect.poll(() => editor.evaluate((control) => control.value ?? control.textContent)).toBe('last edit');
        await expect(page.locator('#vault-search')).toHaveValue('');
        await expect.poll(() => writes).toEqual([
            { content: 'first edit', expected_hash: 'rev-0' },
            { content: 'last edit', expected_hash: outcome === 'saved' ? 'rev-1' : 'rev-0' },
        ]);
        expect(errors).toEqual([]);
    });
}

test('a late attachment URL is revoked when its preview is disposed', async ({ page }) => {
    await prepare(page, { note: { html: '<img alt="local" data-vault-src="canvas.png">' } });
    await page.evaluate(async () => {
        const { vaultApi } = await import('/assets/js/components/vault-api.js');
        const { createObjectURL, revokeObjectURL } = URL;
        window.previewProbe = { revoked: [], started: false, aborted: false };
        URL.revokeObjectURL = (url) => {
            window.previewProbe.revoked.push(url);
            revokeObjectURL(url);
        };
        vaultApi.fileUrl = async (_path, signal) => {
            window.previewProbe.started = true;
            await new Promise((resolve) => { window.previewProbe.finish = resolve; });
            window.previewProbe.aborted = signal?.aborted;
            window.previewProbe.url = createObjectURL(new Blob(['image']));
            return window.previewProbe.url;
        };
    });
    await openNote(page);
    await expect.poll(() => page.evaluate(() => window.previewProbe.started)).toBe(true);
    await navigateAway(page);
    await page.evaluate(() => window.previewProbe.finish());
    await expect.poll(() => page.evaluate(() => {
        const { revoked, url, aborted } = window.previewProbe;
        return { count: revoked.filter((value) => value === url).length, aborted };
    })).toEqual({ count: 1, aborted: true });
});
