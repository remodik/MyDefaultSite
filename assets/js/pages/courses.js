import { coursesApi, resolveApiUrl } from '../api.js';
import { isAdmin } from '../auth.js';
import { router } from '../router.js';
import { showToast, escapeHtml, debounce } from '../utils.js';
import { showModal, closeModal, confirmModal } from '../components/modal.js';
import { t } from '../i18n.js';

let courses = [];
let activeView = null;

function formatPrice(price) {
    const amount = Number(price || 0);
    if (amount === 0) {
        return `<span class="v1-price-free">${escapeHtml(t('price_free'))}</span>`;
    }
    return `<span class="v1-price-inline">${amount.toLocaleString('ru-RU')} ₽</span>`;
}

function renderCover(course) {
    const coverUrl = resolveApiUrl(course.cover_url);
    if (coverUrl) {
        return `
            <div class="course-card-cover-frame">
                <img
                    src="${escapeHtml(coverUrl)}"
                    alt="${escapeHtml(course.title)}"
                    class="course-card-cover-image"
                    referrerpolicy="no-referrer"
                    data-course-cover
                >
                <div class="course-card-cover-fallback hidden">
                    <i class="fas fa-graduation-cap" aria-hidden="true"></i>
                </div>
            </div>
        `;
    }

    return `
        <div class="course-card-cover-frame course-card-cover-fallback">
            <i class="fas fa-graduation-cap" aria-hidden="true"></i>
        </div>
    `;
}

export function render() {
    return `
        <div class="v1-doc">
            <div class="v1-page-header">
                <div class="v1-page-header-main">
                    <div class="v1-sec-kicker">// courses.md</div>
                    <h1 class="v1-page-title">
                        <i class="fas fa-graduation-cap v1-page-title-icon" aria-hidden="true"></i>${escapeHtml(t('page_courses_title'))}
                    </h1>
                    <p class="v1-page-sub">${escapeHtml(t('page_courses_sub'))}</p>
                </div>
                ${isAdmin() ? `
                    <button class="v1-btn v1-btn-primary" id="add-course-btn">
                        <i class="fas fa-plus"></i>
                        ${escapeHtml(t('page_projects_add'))}
                    </button>
                ` : ''}
            </div>

            <div id="courses-content">
                <div class="v1-loading">${escapeHtml(t('loading'))}</div>
            </div>
        </div>
    `;
}

function renderCourses() {
    const container = document.getElementById('courses-content');
    if (!container) return;

    if (!courses.length) {
        container.innerHTML = `
            <div class="v1-empty">
                <i class="fas fa-graduation-cap v1-empty-icon" aria-hidden="true"></i>
                <div class="v1-empty-h">${escapeHtml(t('courses_empty'))}</div>
                <p>${escapeHtml(t('page_courses_sub'))}</p>
            </div>
        `;
        return;
    }

    container.innerHTML = `
        <div class="v1-card-grid">
            ${courses.map(course => `
                <article
                    class="course-card v1-scard fade-in"
                    data-course-id="${escapeHtml(course.id)}"
                >
                    ${renderCover(course)}

                    <div class="course-card-body">
                        <div class="v1-scard-head">
                            <h3 class="v1-scard-title">${escapeHtml(course.title)}</h3>
                            ${isAdmin() && !course.is_published ? `<span class="v1-badge v1-badge-warn">${escapeHtml(t('work_draft'))}</span>` : ''}
                        </div>

                        <p class="v1-scard-desc course-card-desc">${escapeHtml(course.short_description || t('work_no_desc'))}</p>

                        <div class="course-card-footer">
                            <div class="v1-card-actions">
                                <div>${formatPrice(course.price)}</div>
                                <button class="v1-btn v1-btn-sm course-open-btn" data-course-id="${escapeHtml(course.id)}">
                                    ${escapeHtml(t('learn_more'))} →
                                </button>
                            </div>

                            ${isAdmin() ? `
                                <div class="v1-card-actions v1-card-actions-admin">
                                    <button class="v1-btn v1-btn-sm edit-course" data-course-id="${escapeHtml(course.id)}">
                                        <i class="fas fa-edit"></i>
                                        ${escapeHtml(t('common_edit'))}
                                    </button>
                                    <button class="v1-btn v1-btn-danger v1-btn-sm delete-course" data-course-id="${escapeHtml(course.id)}">
                                        <i class="fas fa-trash"></i>
                                        Удалить
                                    </button>
                                </div>
                            ` : ''}
                        </div>
                    </div>
                </article>
            `).join('')}
        </div>
    `;

    container.querySelectorAll('[data-course-cover]').forEach((img) => {
        const showFallback = () => {
            img.classList.add('hidden');
            img.parentElement?.querySelector('.course-card-cover-fallback')?.classList.remove('hidden');
        };
        img.addEventListener('error', showFallback, { once: true });
        if (img.complete && img.naturalWidth === 0) showFallback();
    });

    container.querySelectorAll('.course-card').forEach((card) => {
        card.addEventListener('click', () => {
            const id = card.dataset.courseId;
            if (id) {
                router.navigate(`/courses/${encodeURIComponent(id)}`);
            }
        });
    });

    container.querySelectorAll('.course-open-btn').forEach((button) => {
        button.addEventListener('click', (event) => {
            event.stopPropagation();
            const id = button.dataset.courseId;
            if (id) {
                router.navigate(`/courses/${encodeURIComponent(id)}`);
            }
        });
    });

    if (isAdmin()) {
        container.querySelectorAll('.edit-course').forEach((button) => {
            button.addEventListener('click', (event) => {
                event.stopPropagation();
                const id = button.dataset.courseId;
                const targetCourse = courses.find((item) => String(item.id) === String(id));
                if (targetCourse) {
                    showCourseModal(targetCourse);
                }
            });
        });

        container.querySelectorAll('.delete-course').forEach((button) => {
            button.addEventListener('click', (event) => {
                event.stopPropagation();
                const id = button.dataset.courseId;
                if (id) {
                    deleteCourse(id);
                }
            });
        });
    }
}

async function loadCourses(view) {
    const container = document.getElementById('courses-content');
    if (!view.isMounted || !container) return;
    const loadId = ++view.loadId;

    container.innerHTML = `
        <div class="v1-loading">${escapeHtml(t('loading'))}</div>
    `;

    try {
        const data = isAdmin() ? await coursesApi.getAllAdmin() : await coursesApi.getAll();
        if (!view.isMounted || loadId !== view.loadId) return;
        courses = data;
        renderCourses();
    } catch (error) {
        if (!view.isMounted || loadId !== view.loadId) return;
        showToast(error?.message || 'Ошибка загрузки курсов', 'error');
        container.innerHTML = `
            <div class="v1-empty">
                <i class="fas fa-exclamation-triangle v1-empty-icon" style="color:var(--v1-red)" aria-hidden="true"></i>
                <div class="v1-empty-h">Ошибка загрузки</div>
                <p>${escapeHtml(error?.message || 'Не удалось загрузить список курсов')}</p>
            </div>
        `;
    }
}

function showCourseModal(course = null) {
    const view = activeView;
    if (!view?.isMounted || view.isSaving) return;
    const isEdit = Boolean(course);

    view.modalId = showModal({
        title: isEdit ? 'Редактировать курс' : 'Новый курс',
        content: `
            <form id="course-form" class="v1-form">
                <div class="v1-field">
                    <label class="v1-label" for="course-title">Название</label>
                    <input id="course-title" type="text" class="v1-input" value="${isEdit ? escapeHtml(course.title) : ''}" maxlength="255" required>
                </div>
                <div class="v1-field">
                    <label class="v1-label" for="course-short-description">Краткое описание (для карточки)</label>
                    <textarea id="course-short-description" class="v1-input" rows="2" maxlength="512">${isEdit ? escapeHtml(course.short_description || '') : ''}</textarea>
                    <div class="v1-hint-row">
                        <span>Пара предложений для карточки. Полный текст курса — в поле ниже.</span>
                        <span id="short-description-counter"></span>
                    </div>
                </div>
                <div class="v1-field">
                    <label class="v1-label" for="course-description">Полное описание (Markdown)</label>
                    <textarea id="course-description" class="v1-input" rows="8" maxlength="50000">${isEdit ? escapeHtml(course.description || '') : ''}</textarea>
                    <p class="v1-muted">Здесь пишите длинный текст курса — поддерживается Markdown, до 50 000 символов.</p>
                </div>
                <div class="v1-form-row">
                    <div class="v1-field">
                        <label class="v1-label" for="course-price">Цена (₽)</label>
                        <input id="course-price" type="number" class="v1-input" min="0" step="1" value="${isEdit ? Number(course.price || 0) : 0}">
                    </div>
                    <div class="v1-field">
                        <label class="v1-label" for="course-cover-url">URL обложки</label>
                        <input id="course-cover-url" type="text" class="v1-input" maxlength="512" value="${isEdit ? escapeHtml(course.cover_url || '') : ''}" placeholder="https://...">
                        <div id="cover-preview-wrap" class="hidden">
                            <img id="cover-preview-img" alt="Предпросмотр обложки" referrerpolicy="no-referrer" class="course-card-cover-image" style="max-height:120px;width:auto;border-radius:8px;border:1px solid rgba(64,66,73,0.8);">
                            <p id="cover-preview-error" class="v1-msg error hidden">Не удалось загрузить изображение по этому URL (проверьте ссылку или защиту хостинга от hotlink).</p>
                        </div>
                    </div>
                </div>
                <label class="v1-check-row">
                    <input id="course-is-published" type="checkbox" ${isEdit && course.is_published ? 'checked' : ''}>
                    Опубликован
                </label>
            </form>
        `,
        footer: `
            <button class="v1-btn" id="cancel-course-btn" type="button">Отмена</button>
            <button class="v1-btn v1-btn-primary" id="save-course-btn" type="submit">
                <i class="fas fa-save"></i>
                Сохранить
            </button>
        `,
        size: 'xl',
    });

    const overlay = document.getElementById(`modal-${view.modalId}`);
    const form = overlay?.querySelector('#course-form');
    const saveBtn = overlay?.querySelector('#save-course-btn');
    overlay?.querySelector('#cancel-course-btn')?.addEventListener('click', closeModal);
    if (!form || !saveBtn) return;
    saveBtn.setAttribute('form', form.id);
    form.addEventListener('submit', (event) => {
        event.preventDefault();
        saveCourse(view, form, saveBtn, course?.id ?? null);
    });

    const shortInput = form.querySelector('#course-short-description');
    const counter = form.querySelector('#short-description-counter');
    if (shortInput && counter) {
        const updateCounter = () => {
            counter.textContent = `${shortInput.value.length} / 512`;
        };
        shortInput.addEventListener('input', updateCounter);
        updateCounter();
    }

    const coverInput = form.querySelector('#course-cover-url');
    const previewWrap = form.querySelector('#cover-preview-wrap');
    const previewImg = form.querySelector('#cover-preview-img');
    const previewError = form.querySelector('#cover-preview-error');
    if (coverInput && previewWrap && previewImg && previewError) {
        const updatePreview = () => {
            if (!previewImg.isConnected) return;
            const url = coverInput.value.trim();
            const src = resolveApiUrl(url);
            const href = src ? new URL(src, document.baseURI).href : '';
            previewWrap.classList.toggle('hidden', !url);
            if (href.startsWith('https://') || href.startsWith('http://')) {
                previewError.classList.add('hidden');
                previewImg.classList.remove('hidden');
                previewImg.src = href;
            } else {
                previewError.classList.toggle('hidden', !url);
                previewImg.classList.add('hidden');
                previewImg.removeAttribute('src');
            }
        };
        previewImg.addEventListener('error', () => {
            if (!previewImg.isConnected || !previewImg.hasAttribute('src')) return;
            previewImg.classList.add('hidden');
            previewError.classList.remove('hidden');
        });
        previewImg.addEventListener('load', () => {
            if (!previewImg.isConnected || !previewImg.hasAttribute('src')) return;
            previewImg.classList.remove('hidden');
            previewError.classList.add('hidden');
        });
        coverInput.addEventListener('input', debounce(updatePreview, 400));
        updatePreview();
    }
}

async function saveCourse(view, form, saveBtn, courseId) {
    if (!view.isMounted || view.isSaving || !form.isConnected) return;

    const initialContent = [...saveBtn.childNodes];

    const titleInput = form.querySelector('#course-title');
    const shortDescriptionInput = form.querySelector('#course-short-description');
    const descriptionInput = form.querySelector('#course-description');
    const priceInput = form.querySelector('#course-price');
    const coverInput = form.querySelector('#course-cover-url');
    const publishedInput = form.querySelector('#course-is-published');

    const title = titleInput?.value.trim() || '';
    if (!title) {
        showToast('Введите название курса', 'error');
        return;
    }

    const parsedPrice = Number.parseInt(priceInput?.value || '0', 10);
    const data = {
        title,
        short_description: shortDescriptionInput?.value.trim() || '',
        description: descriptionInput?.value || '',
        price: Number.isNaN(parsedPrice) || parsedPrice < 0 ? 0 : parsedPrice,
        cover_url: (coverInput?.value || '').trim() || null,
        is_published: Boolean(publishedInput?.checked),
    };

    view.isSaving = true;
    saveBtn.disabled = true;
    saveBtn.textContent = 'Сохранение…';

    try {
        if (courseId !== null) {
            await coursesApi.update(courseId, data);
        } else {
            await coursesApi.create(data);
        }

        if (!view.isMounted) return;
        showToast(courseId === null ? 'Курс создан' : 'Курс обновлён', 'success');
        if (form.isConnected) closeModal();
        await loadCourses(view);
    } catch (error) {
        if (view.isMounted) showToast(error?.message || 'Ошибка сохранения курса', 'error');
    } finally {
        view.isSaving = false;
        if (saveBtn.isConnected) {
            saveBtn.disabled = false;
            saveBtn.replaceChildren(...initialContent);
        }
    }
}

function deleteCourse(id) {
    const view = activeView;
    if (!view?.isMounted) return;
    view.modalId = confirmModal('Удалить курс и все его разделы?', async () => {
        if (!view.isMounted) return;
        try {
            await coursesApi.delete(id);
            if (!view.isMounted) return;
            showToast('Курс удалён', 'success');
            await loadCourses(view);
        } catch (error) {
            if (view.isMounted) showToast(error?.message || 'Ошибка удаления курса', 'error');
        }
    });
}

export function mount() {
    const view = { isMounted: true, isSaving: false, loadId: 0, modalId: null };
    activeView = view;
    const addBtn = document.getElementById('add-course-btn');
    if (addBtn) {
        addBtn.addEventListener('click', () => showCourseModal());
    }
    return loadCourses(view);
}

export function unmount() {
    const view = activeView;
    activeView = null;
    if (view) {
        view.isMounted = false;
        if (document.getElementById(`modal-${view.modalId}`)) closeModal();
    }
    courses = [];
}
