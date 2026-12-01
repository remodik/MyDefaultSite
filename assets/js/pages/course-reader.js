import { coursesApi } from '../api.js';
import { isAuthenticated } from '../auth.js';
import { router } from '../router.js';
import { showToast, escapeHtml, renderMarkdown, renderMarkdownMath, safeRedirect } from '../utils.js';
import { showModal, closeModal } from '../components/modal.js';

let course = null;
let part = null;
let activeView = null;

const PURCHASE_BUTTONS = '#reader-buy-part-btn, #reader-buy-course-btn';

function formatPrice(amount) {
    return `${escapeHtml(String(Number(amount || 0).toLocaleString('ru-RU')))} ₽`;
}

function sortedParts() {
    return [...(course?.parts || [])].sort((a, b) => {
        const left = Number(a.order || 0);
        const right = Number(b.order || 0);
        return left - right;
    });
}

function getPrevNext(partId) {
    const parts = sortedParts();
    const index = parts.findIndex((item) => item.id === partId);

    return {
        prev: index > 0 ? parts[index - 1] : null,
        next: index >= 0 && index < parts.length - 1 ? parts[index + 1] : null,
    };
}

function renderNavButtons(prev, next, containerClass = '') {
    return `
        <div class="v1-actions v1-actions-between ${containerClass}">
            <div>
                ${prev ? `
                    <button class="v1-btn v1-btn-sm reader-nav-btn" data-part-id="${escapeHtml(prev.id)}">
                        ← ${escapeHtml(prev.title)}
                    </button>
                ` : ''}
            </div>
            <div>
                ${next ? `
                    <button class="v1-btn v1-btn-sm reader-nav-btn" data-part-id="${escapeHtml(next.id)}">
                        ${escapeHtml(next.title)} →
                    </button>
                ` : ''}
            </div>
        </div>
    `;
}

function renderReader() {
    const container = document.getElementById('reader-content');
    if (!container || !course || !part) return;

    const { prev, next } = getPrevNext(part.id);

    container.innerHTML = `
        <div class="fade-in">
            <div class="v1-breadcrumb-inline">
                <a href="/courses" class="v1-link">Курсы</a>
                <span>/</span>
                <a href="/courses/${escapeHtml(course.id)}" class="v1-link">${escapeHtml(course.title)}</a>
                <span>/</span>
                <span>${escapeHtml(part.title)}</span>
            </div>

            ${renderNavButtons(prev, next, 'v1-reader-nav')}

            <div class="v1-reader-heading">
                <div class="v1-actions">
                    <h1 class="v1-page-title">${escapeHtml(part.title)}</h1>
                    ${part.is_preview ? '<span class="v1-badge v1-badge-info">Превью</span>' : ''}
                </div>
                <p class="v1-page-sub">${escapeHtml(part.description || '')}</p>
            </div>

            <div class="markdown-content v1-card v1-markdown-card" id="reader-markdown-content">
                ${renderMarkdown(part.content || '')}
            </div>

            ${renderNavButtons(prev, next, 'v1-reader-nav')}
        </div>
    `;

    container.querySelectorAll('.reader-nav-btn').forEach((button) => {
        button.addEventListener('click', () => {
            const targetPartId = button.dataset.partId;
            if (targetPartId) {
                router.navigate(`/courses/${course.id}/parts/${targetPartId}`);
            }
        });
    });

    if (window.Prism) {
        Prism.highlightAll();
    }

    renderMarkdownMath(document.getElementById('reader-markdown-content'));
}

function renderNotFound(message = 'Раздел не найден') {
    const container = document.getElementById('reader-content');
    if (!container) return;

    container.innerHTML = `
        <div class="v1-empty">
            <i class="fas fa-exclamation-circle v1-empty-icon" style="color:var(--v1-red)" aria-hidden="true"></i>
            <div class="v1-empty-h">${escapeHtml(message)}</div>
            <button class="v1-btn v1-btn-primary" style="margin-top:var(--v1-space-4)" id="reader-back-course-btn">← Вернуться к курсу</button>
        </div>
    `;

    const backBtn = document.getElementById('reader-back-course-btn');
    const courseId = activeView?.courseId;
    if (backBtn) {
        backBtn.addEventListener('click', () => {
            if (courseId) {
                router.navigate(`/courses/${encodeURIComponent(courseId)}`);
            } else {
                router.navigate('/courses');
            }
        });
    }
}

function renderNoAccessBlock() {
    const view = activeView;
    const container = document.getElementById('reader-content');
    if (!view?.isMounted || !container || !course) return;

    const fallbackPart = (course.parts || []).find((item) => String(item.id) === String(view.partId)) || null;
    const partPrice = Number(fallbackPart?.price || 0);

    container.innerHTML = `
        <div class="v1-empty">
            <i class="fas fa-lock v1-empty-icon" style="color:var(--v1-amber)" aria-hidden="true"></i>
            <div class="v1-empty-h">Нет доступа</div>
            <p>Для просмотра этого раздела необходима покупка</p>
            <div class="v1-actions" style="justify-content:center;margin-top:var(--v1-space-5)">
                ${partPrice > 0 ? `
                    <button class="v1-btn v1-btn-primary" id="reader-buy-part-btn">
                        Купить раздел за ${formatPrice(partPrice)}
                    </button>
                ` : ''}
                <button class="v1-btn v1-btn-primary" id="reader-buy-course-btn">
                    Купить курс целиком за ${formatPrice(course.price)}
                </button>
                <button class="v1-btn" id="reader-back-btn">
                    ← Вернуться к курсу
                </button>
            </div>
        </div>
    `;

    const buyPartBtn = document.getElementById('reader-buy-part-btn');
    if (buyPartBtn) {
        buyPartBtn.addEventListener('click', () => handlePurchase(buyPartBtn, view.partId));
    }

    const buyCourseBtn = document.getElementById('reader-buy-course-btn');
    if (buyCourseBtn) {
        buyCourseBtn.addEventListener('click', () => handlePurchase(buyCourseBtn));
    }

    setPurchasing(view, view.isPurchasing);

    const backBtn = document.getElementById('reader-back-btn');
    if (backBtn) {
        backBtn.addEventListener('click', () => router.navigate(`/courses/${course.id}`));
    }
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
            <button class="v1-btn" id="reader-close-sbp-btn">Закрыть</button>
            <button class="v1-btn v1-btn-primary" id="reader-copy-sbp-btn" data-comment="${escapeHtml(sbp.comment)}">
                Скопировать комментарий
            </button>
        `,
        onClose: () => {
            if (onClosed) onClosed();
        },
    });

    const overlay = document.getElementById(`modal-${modalId}`);
    overlay?.querySelector('#reader-close-sbp-btn')?.addEventListener('click', closeModal);
    const copy = overlay?.querySelector('#reader-copy-sbp-btn');
    copy?.addEventListener('click', () => copyToClipboard(copy.dataset.comment));
    return modalId;
}

async function refreshReader(view) {
    const { courseId, partId } = view;
    if (!view.isMounted || !courseId || !partId) return;
    const loadId = ++view.loadId;
    const isCurrent = () => view.isMounted && view.loadId === loadId;
    try {
        const loadedCourse = await coursesApi.getById(courseId);
        if (!isCurrent()) return;
        course = loadedCourse;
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

    try {
        const loadedPart = await coursesApi.getPartContent(courseId, partId);
        if (!isCurrent()) return;
        part = loadedPart;
        renderReader();
    } catch (error) {
        if (!isCurrent()) return;

        if (error?.status === 403) {
            renderNoAccessBlock();
            return;
        }

        if (error?.status === 404) {
            renderNotFound('Раздел не найден');
            return;
        }

        showToast(error?.message || 'Ошибка загрузки раздела', 'error');
        renderNotFound('Ошибка загрузки раздела');
    }
}

function setPurchasing(view, isPurchasing) {
    view.isPurchasing = isPurchasing;
    document.getElementById('reader-content')?.querySelectorAll(PURCHASE_BUTTONS).forEach((button) => {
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
            view.sbpModalId = showSbpModal(response.sbp, () => {
                if (view.isMounted) return refreshReader(view);
            });
        } else {
            await refreshReader(view);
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

export function render() {
    return `
        <div class="v1-doc">
            <div id="reader-content">
                <div class="v1-loading">Загрузка…</div>
            </div>
        </div>
    `;
}

export async function mount(params) {
    const view = {
        isMounted: true, isPurchasing: false, sbpModalId: null, loadId: 0,
        courseId: params?.courseId, partId: params?.partId,
    };
    activeView = view;

    if (!view.courseId || !view.partId) {
        renderNotFound('Раздел не найден');
        return;
    }

    await refreshReader(view);
}

export function unmount() {
    const view = activeView;
    activeView = null;
    if (view) {
        view.isMounted = false;
        if (view.sbpModalId && document.getElementById(`modal-${view.sbpModalId}`)) closeModal();
    }
    course = null;
    part = null;
}
