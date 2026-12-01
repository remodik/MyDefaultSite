import { showModal, closeModal } from './modal.js';
import { vaultApi, VaultApiError } from './vault-api.js';

const MARKDOWN_EXTENSION = /\.(md|markdown)$/i;
const MAX_FILE_BYTES = 8 * 1024 * 1024;

export function openVaultImport(folder, onImported) {
    const id = showModal({
        title: 'Импорт Markdown',
        size: 'lg',
        content: `
            <form class="vault-import-form">
                <label class="vault-field">Файлы Markdown
                    <input class="vault-input" type="file" name="files" accept=".md,.markdown" multiple required>
                </label>
                <label class="vault-field">Папка в Vault
                    <input class="vault-input" name="folder"
                           placeholder="Корень Vault" autocomplete="off" spellcheck="false">
                </label>
                <button class="v1-btn v1-btn-primary" type="submit">Импортировать</button>
            </form>
            <p class="vault-import-status" role="status"></p>
            <ul class="vault-import-results"></ul>`,
    });
    const host = document.getElementById(`modal-${id}`);
    if (!host) return;
    host.classList.add('vault-settings-overlay');
    const form = host.querySelector('form');
    const files = form.elements.files;
    const status = host.querySelector('[role="status"]');
    const results = host.querySelector('.vault-import-results');
    form.elements.folder.value = folder;
    files.focus();

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const selected = [...files.files];
        const destination = form.elements.folder.value.trim().replace(/\/+$/, '');
        if (!selected.length) return;
        const decoder = new TextDecoder('utf-8', { fatal: true });
        let imported = 0;

        results.replaceChildren();
        for (const control of form.elements) control.disabled = true;
        try {
            for (const [index, file] of selected.entries()) {
                if (!host.isConnected) break;
                status.textContent = `Импорт файла ${index + 1} из ${selected.length}…`;
                const row = document.createElement('li');
                try {
                    if (!MARKDOWN_EXTENSION.test(file.name)) throw new Error('Выберите файл .md или .markdown');
                    if (/[\\/]/.test(file.name)) throw new Error('Недопустимое имя файла');
                    if (file.size > MAX_FILE_BYTES) throw new Error('Размер файла превышает 8 МБ');
                    let content;
                    try {
                        content = decoder.decode(await file.arrayBuffer());
                    } catch {
                        throw new Error('Не удалось прочитать файл в кодировке UTF-8');
                    }
                    if (!host.isConnected) break;
                    const name = file.name.replace(MARKDOWN_EXTENSION, '.md');
                    const path = destination ? `${destination}/${name}` : name;
                    const note = await vaultApi.createNote(path, content);
                    imported++;
                    row.textContent = note.path;
                } catch (error) {
                    row.className = 'vault-import-error';
                    const message = error instanceof VaultApiError && error.status === 422
                        ? 'Проверьте имя файла и путь к папке'
                        : error.message;
                    row.textContent = `${file.name} — ${message}`;
                    if (error instanceof VaultApiError && error.status === 401) {
                        results.append(row);
                        break;
                    }
                }
                results.append(row);
            }
        } finally {
            status.textContent = `Импортировано: ${imported} из ${selected.length}`;
            files.value = '';
            for (const control of form.elements) control.disabled = false;
            if (imported) onImported();
        }
    });
    return () => { if (host.isConnected) closeModal(); };
}
