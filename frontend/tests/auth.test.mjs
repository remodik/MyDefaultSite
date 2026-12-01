import assert from 'node:assert/strict';
import test from 'node:test';

test('network failure leaves logout retryable and success clears the current user', async (t) => {
    const user = { id: 'user', username: 'test-user' };
    const browser = new EventTarget();
    t.mock.method(globalThis, 'fetch', async (url, options) => {
        assert.equal(options.credentials, 'include');
        if (url === '/api/auth/me') return Response.json(user);
        assert.equal(url, '/api/auth/logout');
        assert.equal(options.method, 'POST');
        throw new TypeError('Network unavailable');
    });
    globalThis.window = browser;
    t.after(() => { delete globalThis.window; });
    const auth = await import('../../assets/js/auth.js');
    await auth.login();
    let changes = 0;
    browser.addEventListener('auth-changed', () => { changes += 1; });

    await assert.rejects(auth.logout(), /Network unavailable/);
    assert.deepEqual(auth.getUser(), user);
    assert.equal(changes, 0);

    t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 204 }));
    await auth.logout();
    assert.equal(auth.getUser(), null);
    assert.equal(changes, 1);
});
