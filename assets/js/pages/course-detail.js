import { coursesApi, resolveApiUrl } from '../api.js';
import { isAdmin, isAuthenticated } from '../auth.js';
import { router } from '../router.js';
import { showToast, escapeHtml, renderMarkdown, renderMarkdownMath, safeRedirect } from '../utils.js';
import { showModal, closeModal, confirmModal } from '../components/modal.js';

let course = null;
let purchases = [];
let activeView = null;

const PURCHASE_BUTTONS = '#purchase-course-btn, #purchase-course-retry-btn, .purchase-part-btn';

const SBP_PHONE_FALLBACK = '+7 987 745 65 36';
const SBP_BANK_FALLBACK = 'Т-банк / Сбер';

function formatPrice(amount) {
    return `${escapeHtml(String(Number(amount || 0).toLocaleString('ru-RU')))} ₽`;
}

function renderCover() {
    const coverUrl = resolveApiUrl(course?.cover_url);
    if (coverUrl) {
        return `
            <div class="course-detail-cover-frame">
                <img
                    src="${escapeHtml(coverUrl)}"
                    alt="${escapeHtml(course.title)}"
                    class="course-detail-cover-image"
                    referrerpolicy="no-referrer"
                    data-course-cover
                >
                <div class="course-detail-cover-fallback hidden">
                    <i class="fas fa-graduation-cap" aria-hidden="true"></i>
                </div>
            </div>
        `;
    }

    return `
        <div class="course-detail-cover-frame course-detail-cover-fallback">
            <i class="fas fa-graduation-cap" aria-hidden="true"></i>
        </div>
    `;
}

function getCoursePurchase() {
    return purchases.find((item) => item.course_id === course.id && !item.part_id) || null;
}

function renderCoursePurchaseBlock() {
    if (!course || Number(course.price || 0) <= 0) {
        return '';
    }

    const purchase = getCoursePurchase();

    if (!purchase) {
        return `
            <div class="v1-card v1-callout">
                <div class="v1-actions v1-actions-between">
                    <div>
                        <h3 class="v1-card-h">Полный доступ к курсу</h3>
                        <p class="v1-muted">Оплатите курс, чтобы открыть все разделы</p>
                    </div>
                    <button class="v1-btn v1-btn-primary" id="purchase-course-btn">
                        Купить курс за ${formatPrice(course.price)}
                    </button>
                </div>
            </div>
        `;
    }

    if (purchase.status === 'pending') {
        const amountText = formatPrice(purchase.amount);
        const comment = escapeHtml(purchase.sbp_comment || '');
        return `
            <div class="v1-card v1-callout warning">
                <div class="v1-actions v1-actions-between v1-actions-start">
                    <div>
                        <span class="v1-badge v1-badge-warn">Ожидает подтверждения</span>
                        <p class="v1-muted v1-leading">
                            Ожидает подтверждения. Переведите ${amountText} на ${escapeHtml(SBP_PHONE_FALLBACK)} (${escapeHtml(SBP_BANK_FALLBACK)}) с комментарием <strong>${comment}</strong>
                        </p>
                    </div>
                    <button class="v1-btn v1-btn-sm" id="copy-course-comment-btn" data-comment="${comment}">
                        Скопировать комментарий
                    </button>
                </div>
            </div>
        `;
    }

    if (purchase.status === 'completed') {
        return `
            <div class="v1-card v1-callout success">
                <span class="v1-badge v1-badge-success">Полный доступ открыт ✓</span>
            </div>
        `;
    }

    return `
        <div class="v1-card v1-callout danger">
            <div class="v1-actions v1-actions-between">
                <div>
                    <span class="v1-badge v1-badge-danger">Оплата отклонена</span>
                    <p class="v1-muted">Попробуйте создать оплату повторно</p>
                </div>
                <button class="v1-btn v1-btn-primary" id="purchase-course-retry-btn">
                    Купить курс за ${formatPrice(course.price)}
                </button>
            </div>
        </div>
    `;
}

function renderPartAction(part) {
    const canRead = Boolean(part.has_access || part.is_preview);
    const partPrice = Number(part.price || 0);

    if (canRead) {
        return `
            <button class="v1-btn v1-btn-primary v1-btn-sm read-part-btn" data-part-id="${escapeHtml(part.id)}">
                Читать →
            </button>
        `;
    }

    if (partPrice > 0) {
        return `
            <button class="v1-btn v1-btn-primary v1-btn-sm purchase-part-btn" data-part-id="${escapeHtml(part.id)}">
                Купить раздел за ${formatPrice(partPrice)}
            </button>
        `;
    }

    return `
        <div class="v1-muted v1-actions">
            <i class="fas fa-lock"></i>
            Требуется покупка курса
        </div>
    `;
}

function renderPartsList() {
    const parts = [...(course?.parts || [])].sort((a, b) => {
        const left = Number(a.order || 0);
        const right = Number(b.order || 0);
        return left - right;
    });

    if (!parts.length) {
        return `
            <div class="v1-empty">
                <i class="fas fa-book-open v1-empty-icon" aria-hidden="true"></i>
                <div class="v1-empty-h">Разделов пока нет</div>
            </div>
        `;
    }

    const groups = [];
    let currentModule = null;
    let currentParts = [];

    for (const part of parts) {
        const mod = part.module_title || '';
        if (mod !== currentModule) {
            if (currentParts.length) {
                groups.push({ title: currentModule, parts: currentParts });
            }
            currentModule = mod;
            currentParts = [part];
        } else {
            currentParts.push(part);
        }
    }
    if (currentParts.length) {
        groups.push({ title: currentModule, parts: currentParts });
    }

    let globalIndex = 0;

    return `
        <div class="v1-vstack-lg">
            ${groups.map((group) => `
                ${group.title ? `
                    <h3 class="v1-section-title v1-module-title">
                        <span class="v1-title-icon">#</span>
                        ${escapeHtml(group.title)}
                    </h3>
                ` : ''}
                <div class="v1-vstack">
                    ${group.parts.map((part) => {
        globalIndex++;
        const partPrice = Number(part.price || 0);
        const showPartPrice = partPrice > 0 && !part.has_access;

        return `
                            <article class="v1-card v1-part-card">
                                <div class="v1-actions v1-actions-between v1-actions-start">
                                    <div>
                                        <div class="v1-actions">
                                            <span class="v1-soft">${escapeHtml(String(globalIndex))}.</span>
                                            <h3 class="v1-card-h">${escapeHtml(part.title)}</h3>
                                            ${part.is_preview ? '<span class="v1-badge v1-badge-info">Превью</span>' : ''}
                                        </div>
                                        <p class="v1-muted">${escapeHtml(part.description || 'Без описания')}</p>
                                        ${showPartPrice ? `<p class="v1-price-inline">${formatPrice(partPrice)}</p>` : ''}
                                    </div>
                                    <div class="v1-actions">
                                        ${renderPartAction(part)}
                                        ${isAdmin() ? `
                                            <button class="v1-btn v1-btn-sm edit-part-btn" data-part-id="${escapeHtml(part.id)}">
                                                Редактировать
                                            </button>
                                            <button class="v1-btn v1-btn-danger v1-btn-sm delete-part-btn" data-part-id="${escapeHtml(part.id)}">
                                                Удалить
                                            </button>
                                        ` : ''}
                                    </div>
                                </div>
                            </article>
                        `;
    }).join('')}
                </div>
            `).join('')}
        </div>
    `;
}

function renderCourse() {
    const view = activeView;
    const container = document.getElementById('course-content');
    if (!view?.isMounted || !container || !course) return;

    container.innerHTML = `
        <div class="fade-in">
            ${renderCover()}

            <div class="v1-breadcrumb-inline">
                <a href="/courses" class="v1-link">Курсы</a>
                <span>→</span>
                <span>${escapeHtml(course.title)}</span>
            </div>

            <h1 class="v1-page-title v1-detail-title">${escapeHtml(course.title)}</h1>

            <div class="markdown-content v1-card v1-markdown-card" id="course-description-markdown">
                ${renderMarkdown(course.description || '')}
            </div>

            ${renderCoursePurchaseBlock()}

            <div class="v1-page-header v1-section-header">
                <h2 class="v1-section-title">Разделы курса</h2>
                ${isAdmin() ? `
                    <button class="v1-btn v1-btn-primary" id="add-part-btn">
                        <i class="fas fa-plus"></i>
                        Добавить раздел
                    </button>
                ` : ''}
            </div>

            ${renderPartsList()}
        </div>
    `;

    const cover = container.querySelector('[data-course-cover]');
    if (cover) {
        const showFallback = () => {
            cover.classList.add('hidden');
            cover.parentElement?.querySelector('.course-detail-cover-fallback')?.classList.remove('hidden');
        };
        cover.addEventListener('error', showFallback, { once: true });
        if (cover.complete && cover.naturalWidth === 0) showFallback();
    }

    setPurchasing(view, view.isPurchasing);

    const purchaseCourseBtn = document.getElementById('purchase-course-btn');
    if (purchaseCourseBtn) {
        purchaseCourseBtn.addEventListener('click', () => handlePurchase(purchaseCourseBtn));
    }

    const purchaseCourseRetryBtn = document.getElementById('purchase-course-retry-btn');
    if (purchaseCourseRetryBtn) {
        purchaseCourseRetryBtn.addEventListener('click', () => handlePurchase(purchaseCourseRetryBtn));
    }

    const copyCourseCommentBtn = document.getElementById('copy-course-comment-btn');
    if (copyCourseCommentBtn) {
        copyCourseCommentBtn.addEventListener('click', async () => {
            const comment = copyCourseCommentBtn.dataset.comment || '';
            await copyToClipboard(comment);
        });
    }

    container.querySelectorAll('.read-part-btn').forEach((button) => {
        button.addEventListener('click', () => {
            const partId = button.dataset.partId;
            if (partId) {
                router.navigate(`/courses/${encodeURIComponent(view.courseId)}/parts/${encodeURIComponent(partId)}`);
            }
        });
    });

    container.querySelectorAll('.purchase-part-btn').forEach((button) => {
        button.addEventListener('click', () => {
            const partId = button.dataset.partId;
            if (partId) {
                handlePurchase(button, partId);
            }
        });
    });

    if (isAdmin()) {
        const addPartBtn = document.getElementById('add-part-btn');
        if (addPartBtn) {
            addPartBtn.addEventListener('click', () => showPartModal(view));
        }

        container.querySelectorAll('.edit-part-btn').forEach((button) => {
            button.addEventListener('click', async () => {
                const partId = button.dataset.partId;
                if (!view.isMounted || view.isSavingPart || !partId) return;

                const partRequestId = ++view.partRequestId;
                const loadId = view.loadId;
                const isCurrent = () => view.isMounted && partRequestId === view.partRequestId && loadId === view.loadId;
                try {
                    const fullPart = await coursesApi.getPartContent(view.courseId, partId);
                    if (isCurrent()) showPartModal(view, fullPart);
                } catch (error) {
                    if (isCurrent()) showToast(error?.message || 'Не удалось загрузить раздел', 'error');
                }
            });
        });

        container.querySelectorAll('.delete-part-btn').forEach((button) => {
            button.addEventListener('click', () => {
                const partId = button.dataset.partId;
                if (partId) {
                    deletePart(view, partId);
                }
            });
        });
    }

    if (window.Prism) {
        Prism.highlightAll();
    }

    renderMarkdownMath(document.querySelector('.markdown-content'));
}

function renderNotFound(message = 'Курс не найден') {
    const container = document.getElementById('course-content');
    if (!container) return;

    container.innerHTML = `
        <div class="v1-empty">
            <i class="fas fa-exclamation-circle v1-empty-icon" style="color:var(--v1-red)" aria-hidden="true"></i>
            <div class="v1-empty-h">${escapeHtml(message)}</div>
            <button class="v1-btn v1-btn-primary" style="margin-top:var(--v1-space-4)" id="back-to-courses-btn">
                ← Вернуться к курсам
            </button>
        </div>
    `;

    const backBtn = document.getElementById('back-to-courses-btn');
    if (backBtn) {
        backBtn.addEventListener('click', () => router.navigate('/courses'));
    }
}

async function loadCourseData(view) {
    if (!view.isMounted || !view.courseId) return;
    const loadId = ++view.loadId;
    const isCurrent = () => view.isMounted && view.loadId === loadId;
    let loadedCourse;
    let loadedPurchases = [];
    try {
        loadedCourse = await coursesApi.getById(view.courseId);
    } catch (error) {
        if (!isCurrent()) return;
        if (error?.status === 404 || error?.status === 403) {
            renderNotFound(error.status === 404 ? 'Курс не найден' : 'Нет доступа к курсу');
        } else {
            showToast(error?.message || 'Ошибка загрузки курса', 'error');
            renderNotFound('Ошибка загрузки курса');
        }
        return;
    }
    if (!isCurrent()) return;

    if (isAuthenticated()) {
        try {
            loadedPurchases = await coursesApi.getMyPurchases();
        } catch (error) {
            if (!isCurrent()) return;
            if (error?.status === 403) {
                showToast('Нет доступа к истории покупок', 'warning');
            } else if (error?.status !== 404) {
                showToast(error?.message || 'Не удалось загрузить покупки', 'error');
            }
        }
    }

    if (!isCurrent()) return;
    course = loadedCourse;
    purchases = loadedPurchases;
    renderCourse();
}

async function copyToClipboard(text) {
    const view = activeView;
    if (!view?.isMounted) return;
    if (!text) {
        showToast('Комментарий не найден', 'error');
        return;
    }

    try {
        await navigator.clipboard.writeText(text);
        if (view.isMounted) showToast('Комментарий скопирован', 'success');
    } catch {
        if (!view.isMounted) return;
        const area = document.createElement('textarea');
        area.value = text;
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        document.body.removeChild(area);
        showToast('Комментарий скопирован', 'success');
    }
}

function showSbpModal(sbp, onClosed) {
    if (!sbp) {
        if (onClosed) onClosed();
        return;
    }

    const modalId = showModal({
        title: 'Оплата через СБП',
        content: `
            <div class="v1-vstack">
                <p class="v1-muted">Переведите <strong>${formatPrice(sbp.amount)}</strong> на ${escapeHtml(sbp.phone)} (${escapeHtml(sbp.bank)}) с комментарием:</p>
                <div class="v1-code-box">
                    <code>${escapeHtml(sbp.comment)}</code>
                </div>
                <p class="v1-muted">Получатель: ${escapeHtml(sbp.recipient)}</p>
            </div>
        `,
        footer: `
            <button class="v1-btn" id="close-sbp-modal-btn">Закрыть</button>
            <button class="v1-btn v1-btn-primary" id="copy-sbp-comment-btn" data-comment="${escapeHtml(sbp.comment)}">
                Скопировать комментарий
            </button>
        `,
        onClose: () => {
            if (onClosed) onClosed();
        },
    });

    const overlay = document.getElementById(`modal-${modalId}`);
    overlay?.querySelector('#close-sbp-modal-btn')?.addEventListener('click', closeModal);
    const copy = overlay?.querySelector('#copy-sbp-comment-btn');
    copy?.addEventListener('click', () => copyToClipboard(copy.dataset.comment));
    return modalId;
}

function setPurchasing(view, isPurchasing) {
    view.isPurchasing = isPurchasing;
    document.getElementById('course-content')?.querySelectorAll(PURCHASE_BUTTONS).forEach((button) => {
        button.disabled = isPurchasing;
    });
}

async function handlePurchase(button, partId = null) {
    const view = activeView;
    if (!view?.isMounted || view.isPurchasing || !button.isConnected) return;
    if (!isAuthenticated()) {
        await router.navigate('/login');
        return;
    }

    const courseId = view.courseId;
    const initialContent = [...button.childNodes];
    setPurchasing(view, true);
    button.textContent = 'Загрузка…';
    let redirecting = false;
    try {
        const response = partId === null
            ? await coursesApi.purchaseCourse(courseId)
            : await coursesApi.purchasePart(courseId, partId);
        if (!view.isMounted) return;

        if (response?.confirmation_url) {
            safeRedirect(response.confirmation_url);
            redirecting = true;
            showToast('Переходим к оплате…', 'info');
            return;
        }
        if (response?.sbp) {
            view.modalId = showSbpModal(response.sbp, () => {
                if (view.isMounted) return loadCourseData(view);
            });
        } else {
            showToast(partId === null ? 'Полный доступ открыт' : 'Доступ к разделу открыт', 'success');
            await loadCourseData(view);
        }
    } catch (error) {
        if (view.isMounted) {
            showToast(error?.message || (partId === null ? 'Ошибка покупки курса' : 'Ошибка покупки раздела'), 'error');
        }
    } finally {
        if (view.isMounted && !redirecting) {
            if (button.isConnected) button.replaceChildren(...initialContent);
            setPurchasing(view, false);
        }
    }
}

function showPartModal(view, part = null) {
    if (!view.isMounted || view.isSavingPart) return;
    ++view.partRequestId;
    const isEdit = Boolean(part);

    view.modalId = showModal({
        title: isEdit ? 'Редактировать раздел' : 'Новый раздел',
        content: `
            <form id="part-form" class="v1-form">
                <div class="v1-field">
                    <label class="v1-label" for="part-module">Модуль (необязательно)</label>
                    <input id="part-module" type="text" class="v1-input" maxlength="255" 
                           placeholder="Например: Модуль 1. Введение"
                           value="${isEdit ? escapeHtml(part.module_title || '') : ''}">
                </div>
                <div class="v1-field">
                    <label class="v1-label" for="part-title">Название</label>
                    <input id="part-title" type="text" class="v1-input" maxlength="255" value="${isEdit ? escapeHtml(part.title) : ''}" required>
                </div>
                <div class="v1-field">
                    <label class="v1-label" for="part-description">Короткое описание</label>
                    <input id="part-description" type="text" class="v1-input" maxlength="512" value="${isEdit ? escapeHtml(part.description || '') : ''}">
                </div>
                <div class="v1-field">
                    <label class="v1-label" for="part-content">Контент (Markdown)</label>
                    <textarea id="part-content" class="v1-input v1-code-input" rows="15">${isEdit ? escapeHtml(part.content || '') : ''}</textarea>
                </div>
                <div class="v1-form-row">
                    <div class="v1-field">
                        <label class="v1-label" for="part-price">Цена (₽)</label>
                        <input id="part-price" type="number" class="v1-input" min="0" step="1" value="${isEdit ? Number(part.price || 0) : 0}">
                    </div>
                    <div class="v1-field">
                        <label class="v1-label" for="part-order">Порядок</label>
                        <input id="part-order" type="number" class="v1-input" min="0" step="1" value="${isEdit ? Number(part.order || 0) : 0}">
                    </div>
                </div>
                <label class="v1-check-row">
                    <input id="part-is-preview" type="checkbox" ${isEdit && part.is_preview ? 'checked' : ''}>
                    Превью-раздел
                </label>
            </form>
        `,
        footer: `
            <button class="v1-btn" id="cancel-part-btn" type="button">Отмена</button>
            <button class="v1-btn v1-btn-primary" id="save-part-btn" type="submit">
                <i class="fas fa-save"></i>
                Сохранить
            </button>
        `,
        size: 'full',
    });

    const overlay = document.getElementById(`modal-${view.modalId}`);
    const form = overlay?.querySelector('#part-form');
    const saveBtn = overlay?.querySelector('#save-part-btn');
    overlay?.querySelector('#cancel-part-btn')?.addEventListener('click', closeModal);
    if (!form || !saveBtn) return;
    saveBtn.setAttribute('form', form.id);
    form.addEventListener('submit', (event) => {
        event.preventDefault();
        savePart(view, form, saveBtn, part?.id ?? null);
    });

    const contentArea = form.querySelector('#part-content');
    contentArea?.addEventListener('keydown', (event) => {
        if (event.key !== 'Tab') return;
        event.preventDefault();
        const start = contentArea.selectionStart;
        const end = contentArea.selectionEnd;
        contentArea.value = `${contentArea.value.slice(0, start)}    ${contentArea.value.slice(end)}`;
        contentArea.selectionStart = contentArea.selectionEnd = start + 4;
    });
}

async function savePart(view, form, saveBtn, partId) {
    if (!view.isMounted || view.isSavingPart || !form.isConnected) return;

    const initialContent = [...saveBtn.childNodes];
    const titleInput = form.querySelector('#part-title');
    const descriptionInput = form.querySelector('#part-description');
    const contentInput = form.querySelector('#part-content');
    const priceInput = form.querySelector('#part-price');
    const orderInput = form.querySelector('#part-order');
    const previewInput = form.querySelector('#part-is-preview');

    const title = titleInput?.value.trim() || '';
    if (!title) {
        showToast('Введите название раздела', 'error');
        return;
    }

    const parsedPrice = Number.parseInt(priceInput?.value || '0', 10);
    const parsedOrder = Number.parseInt(orderInput?.value || '0', 10);

    const payload = {
        module_title: form.querySelector('#part-module')?.value.trim() || '',
        title,
        description: descriptionInput?.value.trim() || '',
        content: contentInput?.value || '',
        price: Number.isNaN(parsedPrice) || parsedPrice < 0 ? 0 : parsedPrice,
        order: Number.isNaN(parsedOrder) || parsedOrder < 0 ? 0 : parsedOrder,
        is_preview: Boolean(previewInput?.checked),
    };

    view.isSavingPart = true;
    saveBtn.disabled = true;
    saveBtn.textContent = 'Сохранение…';

    try {
        if (partId !== null) {
            await coursesApi.updatePart(view.courseId, partId, payload);
        } else {
            await coursesApi.createPart(view.courseId, payload);
        }

        if (!view.isMounted) return;
        showToast(partId === null ? 'Раздел добавлен' : 'Раздел обновлён', 'success');
        if (form.isConnected) closeModal();
        await loadCourseData(view);
    } catch (error) {
        if (view.isMounted) showToast(error?.message || 'Ошибка сохранения раздела', 'error');
    } finally {
        view.isSavingPart = false;
        if (view.isMounted && saveBtn.isConnected) {
            saveBtn.disabled = false;
            saveBtn.replaceChildren(...initialContent);
        }
    }
}

function deletePart(view, partId) {
    if (!view.isMounted || view.isSavingPart) return;
    ++view.partRequestId;
    view.modalId = confirmModal('Удалить раздел?', async () => {
        if (!view.isMounted) return;
        try {
            await coursesApi.deletePart(view.courseId, partId);
            if (!view.isMounted) return;
            showToast('Раздел удалён', 'success');
            await loadCourseData(view);
        } catch (error) {
            if (view.isMounted) showToast(error?.message || 'Ошибка удаления раздела', 'error');
        }
    });
}

export function render() {
    return `
        <div class="v1-doc">
            <div id="course-content">
                <div class="v1-loading">Загрузка…</div>
            </div>
        </div>
    `;
}

export async function mount(params) {
    const view = {
        isMounted: true, isPurchasing: false, isSavingPart: false,
        modalId: null, courseId: params?.id, loadId: 0, partRequestId: 0,
    };
    activeView = view;
    if (!view.courseId) {
        renderNotFound();
        return;
    }

    await loadCourseData(view);
}

export function unmount() {
    const view = activeView;
    activeView = null;
    if (view) {
        view.isMounted = false;
        if (view.modalId && document.getElementById(`modal-${view.modalId}`)) closeModal();
    }
    course = null;
    purchases = [];
}
