import { showModal, closeModal } from './modal.js';
import { vaultApi } from './vault-api.js';

const ACTIONS = new Map([
    ['create', 'Создание'],
    ['update', 'Изменение'],
    ['append', 'Дополнение'],
    ['move', 'Перемещение'],
    ['trash', 'В корзину'],
]);

export function openVaultHistory() {
    const id = showModal({
        title: 'Журнал изменений файлов',
        size: 'xl',
        content: `
            <label class="vault-field">Поиск по пути, автору или коммиту
                <input class="vault-input" type="search" autocomplete="off" disabled>
            </label>
            <p class="vault-history-status" role="status">Загрузка журнала…</p>
            <ul class="vault-history-list"></ul>`,
    });
    const host = document.getElementById(`modal-${id}`);
    if (!host) return;
    host.classList.add('vault-settings-overlay');

    const input = host.querySelector('input');
    const status = host.querySelector('[role="status"]');
    const list = host.querySelector('ul');
    const append = (parent, tag, content) => {
        const element = document.createElement(tag);
        element.textContent = content;
        parent.append(element);
        return element;
    };
    const dateFormat = new Intl.DateTimeFormat('ru', { dateStyle: 'medium', timeStyle: 'short' });

    void vaultApi.activity().then(commits => {
        if (!host.isConnected) return;
        function render() {
            const search = input.value.trim().toLocaleLowerCase();
            list.replaceChildren();
            for (const commit of commits) {
                const action = commit.message.split(': ', 1)[0];
                const label = ACTIONS.get(action);
                const path = label ? commit.message.slice(action.length + 2) : commit.message;
                if (![path, label, commit.author, commit.sha].join(' ').toLocaleLowerCase().includes(search)) continue;
                const row = append(list, 'li', '');
                append(row, 'strong', path);
                const meta = append(row, 'small', [label, commit.author].filter(Boolean).join(' · ') + ' · ');
                const date = new Date(Number(commit.time) * 1000);
                const time = append(meta, 'time', dateFormat.format(date));
                time.dateTime = date.toISOString();
                meta.append(' · ');
                append(meta, 'code', commit.sha.slice(0, 8)).title = commit.sha;
            }
            status.textContent = list.childElementCount ? '' : commits.length ? 'Совпадений нет' : 'Изменений пока нет';
        }

        input.disabled = !commits.length;
        input.addEventListener('input', render);
        render();
    }).catch(error => {
        status.textContent = error.message;
    });
    return () => { if (host.isConnected) closeModal(); };
}
