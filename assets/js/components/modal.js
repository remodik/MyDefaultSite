import { generateId } from '../utils.js';
import { t } from '../i18n.js';

let activeModal = null;

function setModalContent(container, content) {
    if (content instanceof Node) {
        container.append(content);
        return;
    }
    const html = String(content ?? '');
    const purifier = window.DOMPurify;
    if (!purifier?.sanitize || purifier.isSupported === false) {
        container.textContent = html;
        return;
    }
    container.append(purifier.sanitize(html, {
        USE_PROFILES: { html: true },
        RETURN_DOM_FRAGMENT: true,
    }));
}

export function showModal({ title, content, footer, onClose, size = 'md' }) {
    const container = document.getElementById('modal-container');
    if (!container) return;
    closeModal();
    if (activeModal) return;

    const id = generateId();
    const sizes = new Set(['sm', 'md', 'lg', 'xl', '2xl', 'full']);
    const sizeClass = sizes.has(size) ? `v1-modal-${size}` : 'v1-modal-md';
    container.innerHTML = `
        <div class="v1-modal-overlay fade-in" id="modal-${id}">
            <div class="v1-modal ${sizeClass}" role="dialog" aria-modal="true" aria-labelledby="modal-title-${id}">
                <div class="v1-modal-header">
                    <h3 class="v1-modal-title" id="modal-title-${id}"></h3>
                    <button class="v1-modal-close" data-close-modal>
                        <i class="fas fa-times"></i>
                    </button>
                </div>
                <div class="v1-modal-body"></div>
                ${footer ? '<div class="v1-modal-footer"></div>' : ''}
            </div>
        </div>
    `;

    activeModal = { id, onClose };
    const overlay = container.firstElementChild;
    overlay.querySelector('.v1-modal-title').textContent = title ?? '';
    const closeBtn = overlay.querySelector('[data-close-modal]');
    closeBtn.setAttribute('aria-label', t('common_close'));
    closeBtn.addEventListener('click', closeModal);
    setModalContent(overlay.querySelector('.v1-modal-body'), content);
    if (footer) setModalContent(overlay.querySelector('.v1-modal-footer'), footer);
    overlay.addEventListener('click', (event) => {
        if (event.target === overlay) closeModal();
    });
    document.addEventListener('keydown', handleEscape);
    return id;
}

export function closeModal() {
    const container = document.getElementById('modal-container');
    if (!container) return;
    const onClose = activeModal?.onClose;
    container.replaceChildren();
    activeModal = null;
    document.removeEventListener('keydown', handleEscape);
    onClose?.();
}

function handleEscape(event) {
    if (event.key === 'Escape') closeModal();
}

export function confirmModal(message, onConfirm, onCancel) {
    const content = document.createElement('p');
    content.className = 'v1-muted';
    content.textContent = message ?? '';

    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'v1-btn';
    cancel.textContent = t('common_cancel');
    cancel.dataset.cancel = '';
    cancel.addEventListener('click', closeModal);

    const confirm = document.createElement('button');
    confirm.type = 'button';
    confirm.className = 'v1-btn v1-btn-danger';
    confirm.textContent = t('confirm_ok');
    confirm.dataset.confirm = '';
    const footer = document.createDocumentFragment();
    footer.append(cancel, confirm);

    const id = showModal({ title: t('confirm_title'), content, footer, onClose: onCancel });
    confirm.addEventListener('click', () => {
        if (activeModal?.id !== id) return;
        activeModal.onClose = null;
        closeModal();
        onConfirm?.();
    });
    return id;
}
