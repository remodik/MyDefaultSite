import { defineConfig } from '@playwright/test';

const port = 43127;

export default defineConfig({
    testDir: './tests',
    testMatch: '**/*.spec.mjs',
    use: { baseURL: `http://127.0.0.1:${port}` },
    webServer: {
        command: `node ../scripts/build-frontend.js && node node_modules/serve/build/main.js ../dist -l tcp://127.0.0.1:${port}`,
        url: `http://127.0.0.1:${port}`,
    },
});
