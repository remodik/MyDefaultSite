import { vaultApi } from './vault-api.js';

const MERMAID_URL = 'https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.esm.min.mjs';
const PREVIEW_DATA_ATTRIBUTES = {
    'data-note': 'a, .vault-embed',
    'data-target': 'a',
    'data-tag': 'a',
    'data-heading-target': 'a',
    'data-heading': 'h1, h2, h3, h4, h5, h6',
    'data-vault-src': 'img',
    'data-callout': 'details, div',
};

let mermaidPromise = null;
let mermaidCounter = 0;

function loadMermaid() {
    if (!mermaidPromise) {
        mermaidPromise = import(MERMAID_URL).then((module) => {
            const mermaid = module.default;
            // strict: в подписях диаграмм не исполняется HTML и нет кликов-скриптов.
            mermaid.initialize({ startOnLoad: false, theme: 'dark', securityLevel: 'strict', htmlLabels: false });
            return mermaid;
        });
        mermaidPromise.catch(() => { mermaidPromise = null; });
    }
    return mermaidPromise;
}

function renderMath(root) {
    if (!window.katex) return;
    root.querySelectorAll('.math').forEach((el) => {
        const source = el.textContent;
        try {
            window.katex.render(source, el, {
                displayMode: el.classList.contains('math-block'),
                throwOnError: false,
                trust: false,
                maxExpand: 1000,
                maxSize: 50,
            });
        } catch {
            el.textContent = source;
        }
    });
}

function highlightCode(root) {
    if (!window.Prism) return;
    root.querySelectorAll('pre > code[class*="language-"]').forEach((code) => {
        if (code.classList.contains('language-mermaid')) return;
        try {
            window.Prism.highlightElement(code);
        } catch {
            /* неизвестный язык — оставляем как есть */
        }
    });
}

async function renderMermaid(root, signal) {
    const blocks = [...root.querySelectorAll('pre > code.language-mermaid')];
    if (!blocks.length) return;
    let mermaid;
    try {
        mermaid = await loadMermaid();
    } catch {
        return; // CDN недоступен — диаграмма остаётся блоком кода
    }
    for (const code of blocks) {
        const pre = code.parentElement;
        if (signal.aborted || !pre || !root.contains(pre)) continue;
        const holder = document.createElement('div');
        holder.className = 'vault-mermaid';
        try {
            mermaidCounter += 1;
            const { svg } = await mermaid.render(`vault-mermaid-${mermaidCounter}`, code.textContent);
            if (signal.aborted || !root.contains(pre)) return;
            const fragment = window.DOMPurify.sanitize(svg, {
                USE_PROFILES: { svg: true, svgFilters: true },
                RETURN_DOM_FRAGMENT: true,
            });
            holder.append(fragment);
            if (holder.querySelector('svg')) pre.replaceWith(holder);
        } catch {
            if (!signal.aborted && root.contains(pre)) pre.classList.add('vault-mermaid-error');
        }
    }
}

function loadImages(root, objectUrls, signal) {
    root.querySelectorAll('img[data-vault-src]').forEach(async (img) => {
        try {
            const url = await vaultApi.fileUrl(img.dataset.vaultSrc, signal);
            if (signal.aborted || !root.contains(img)) {
                URL.revokeObjectURL(url);
                return;
            }
            objectUrls.add(url);
            img.src = url;
        } catch {
            if (signal.aborted || !root.contains(img)) return;
            img.classList.add('is-broken');
            img.alt = `${img.alt || img.dataset.vaultSrc} (не загружено)`;
        }
    });
}

function decorateLinks(root) {
    root.querySelectorAll('a.external-link, a[href^="http"]').forEach((link) => {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
    });
}

/**
 * Вставляет серверный HTML заметки в контейнер и доводит его на клиенте:
 * KaTeX, Prism, mermaid, картинки vault. Разметку Obsidian (ссылки, теги,
 * выноски, embeds) сервер уже отрисовал — здесь она не разбирается повторно.
 *
 * Возвращает функцию очистки (отзывает object URL картинок).
 */
export function renderPreview(container, html) {
    const purifier = window.DOMPurify;
    if (!purifier?.sanitize || purifier.isSupported === false) {
        console.error('DOMPurify unavailable. Rendering the Vault preview as text.');
        container.textContent = html;
        return () => {};
    }
    const fragment = purifier.sanitize(html, {
        USE_PROFILES: { html: true },
        FORBID_TAGS: ['style', 'form', 'textarea', 'button', 'select'],
        FORBID_ATTR: ['style', 'id', 'name'],
        ALLOW_DATA_ATTR: false,
        ADD_ATTR: Object.keys(PREVIEW_DATA_ATTRIBUTES),
        RETURN_DOM_FRAGMENT: true,
    });
    for (const [attribute, allowedElements] of Object.entries(PREVIEW_DATA_ATTRIBUTES)) {
        fragment.querySelectorAll(`[${attribute}]`).forEach((element) => {
            if (!element.matches(allowedElements)) element.removeAttribute(attribute);
        });
    }
    fragment.querySelectorAll('input').forEach((input) => {
        if (input.type !== 'checkbox' || !input.classList.contains('task-list-item-checkbox')) {
            input.remove();
            return;
        }
        for (const attribute of input.getAttributeNames()) {
            if (!['class', 'type', 'checked', 'disabled'].includes(attribute)) input.removeAttribute(attribute);
        }
        input.disabled = true;
    });
    container.replaceChildren(fragment);
    const objectUrls = new Set();
    const controller = new AbortController();
    renderMath(container);
    highlightCode(container);
    decorateLinks(container);
    loadImages(container, objectUrls, controller.signal);
    void renderMermaid(container, controller.signal);
    return () => {
        controller.abort();
        objectUrls.forEach((url) => URL.revokeObjectURL(url));
        objectUrls.clear();
    };
}

/** Прокручивает предпросмотр к заголовку по его slug. */
export function scrollToHeading(container, slug) {
    if (!container || !slug) return false;
    const target = [...container.querySelectorAll('[data-heading]')].find(
        (el) => el.dataset.heading === slug && !el.closest('.vault-embed'),
    );
    if (!target) return false;
    target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    return true;
}
