import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { expect, test } from '@playwright/test';

const require = createRequire(import.meta.url);
const purifier = join(dirname(require.resolve('dompurify')), 'purify.min.js');

test('translation keys are rendered as text and HTML translation attributes are inert', async ({ page }) => {
    await page.route('**/__i18n_test__', (route) => route.fulfill({
        contentType: 'text/html',
        body: '<!doctype html><title>Translation test</title>',
    }));
    await page.goto('/__i18n_test__');
    await page.evaluate(async () => {
        const { applyDom } = await import('/assets/js/i18n.js');
        const fixture = document.createElement('section');
        fixture.id = 'translation-test';
        fixture.innerHTML = '<div data-i18n></div><div data-i18n-html>Keep me</div>';
        const key = '<em>Literal translation</em>';
        fixture.firstElementChild.setAttribute('data-i18n', key);
        fixture.lastElementChild.setAttribute('data-i18n-html', key);
        document.body.append(fixture);
        applyDom(fixture);
    });
    await expect(page.locator('#translation-test [data-i18n]')).toHaveText('<em>Literal translation</em>');
    await expect(page.locator('#translation-test [data-i18n-html]')).toHaveText('Keep me');
    await expect(page.locator('#translation-test em')).toHaveCount(0);
});

test('course cover preview accepts HTTP URLs and drops unsupported schemes', async ({ page }) => {
    await page.route('**/__courses_test__', (route) => route.fulfill({
        contentType: 'text/html',
        body: '<main id="app"></main><div id="modal-container"></div>',
    }));
    await page.route('**/api/auth/me', (route) => route.fulfill({ json: { id: 'tester', role: 'admin' } }));
    await page.route('**/api/courses/all', (route) => route.fulfill({ json: [] }));
    await page.route('https://images.example.test/**', (route) => route.fulfill({
        contentType: 'image/gif',
        body: Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'),
    }));
    await page.goto('/__courses_test__');
    await page.addScriptTag({ path: purifier });
    await page.evaluate(async () => {
        const [auth, courses] = await Promise.all([
            import('/assets/js/auth.js'), import('/assets/js/pages/courses.js'),
        ]);
        await auth.login();
        document.getElementById('app').innerHTML = courses.render();
        await courses.mount();
    });
    await page.locator('#add-course-btn').click();
    const cover = page.locator('#course-cover-url');
    const preview = page.locator('#cover-preview-img');
    await cover.fill('https://images.example.test/cover.png?size=120&fit=contain');
    await expect(preview).toHaveAttribute('src', 'https://images.example.test/cover.png?size=120&fit=contain');
    await cover.fill('data:image/gif;base64,example');
    await expect(preview).not.toHaveAttribute('src', /.+/);
    await expect(page.locator('#cover-preview-error')).not.toHaveClass(/hidden/);
});
