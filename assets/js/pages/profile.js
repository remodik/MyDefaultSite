import { automuteApi, meApi, resolveApiUrl } from '../api.js';
import { closeModal, showModal } from '../components/modal.js';
import { applyUserAccentColor, escapeHtml, formatDateTime, safeRedirect, showToast } from '../utils.js';

let profile = null;
let subscription = null;
let activeView = null;
let logs = null;
let activeTab = 'profile';
let automuteLoaded = false;

const AUTOMUTE_PLANS = [
    { id: '1d', label: '1 день', price: 19, badge: 'Попробовать' },
    { id: '7d', label: '7 дней', price: 119, badge: 'Популярный' },
    { id: '30d', label: '30 дней', price: 529, badge: 'Выгодный' },
];

function getInitialLetter(data) {
    const source = data?.display_name || data?.username || '?';
    return source.charAt(0).toUpperCase();
}

function renderAvatar(data) {
    if (data?.avatar_url) {
        const safeUrl = escapeHtml(resolveApiUrl(data.avatar_url));
        return `<img src="${safeUrl}" alt="Avatar" class="profile-avatar-image">`;
    }

    return `
        <div class="profile-avatar-fallback" aria-hidden="true">
            ${escapeHtml(getInitialLetter(data))}
        </div>
    `;
}

function renderTabs() {
    return `
        <div class="v1-subtabs" role="tablist">
            <button class="v1-subtab ${activeTab === 'profile' ? 'active' : ''}" data-tab="profile" role="tab" aria-selected="${activeTab === 'profile'}">
                <i class="fas fa-user"></i> Профиль
            </button>
            <button class="v1-subtab ${activeTab === 'automute' ? 'active' : ''}" data-tab="automute" role="tab" aria-selected="${activeTab === 'automute'}">
                <i class="fas fa-volume-mute"></i> AutoMute
            </button>
        </div>
    `;
}

function renderProfileTab() {
    if (!profile) return '<div class="v1-loading">Загрузка…</div>';

    const displayName = profile.display_name || profile.username;
    const hasBio = Boolean(profile.bio?.trim());
    const bio = hasBio ? profile.bio : '«Пользователь пока ничего не написал о себе»';
    const status = profile.status?.trim() ? profile.status : 'Не указан';

    return `
        <div class="profile-page-grid fade-in">
            <section class="profile-main-card v1-card">
                <div class="profile-avatar-wrap">
                    ${renderAvatar(profile)}
                </div>

                <div class="profile-main-meta">
                    <h1 class="profile-display-name">${escapeHtml(displayName)}</h1>
                    <p class="profile-username">@${escapeHtml(profile.username)}</p>

                    <div class="profile-badges-row">
                        <span class="v1-badge v1-badge-info">
                            <i class="fas fa-circle"></i>${escapeHtml(status)}
                        </span>
                        <span class="v1-badge">
                            <i class="fas fa-shield-halved"></i>Аккаунт активен
                        </span>
                    </div>
                </div>
            </section>

            <section class="profile-info-card v1-card">
                <h2 class="profile-card-title">
                    <i class="fas fa-user v1-title-icon"></i>
                    О себе
                </h2>
                <p class="profile-bio ${hasBio ? '' : 'is-placeholder'}">${escapeHtml(bio)}</p>
            </section>

            <section class="profile-info-card v1-card">
                <h2 class="profile-card-title">
                    <i class="fas fa-gear v1-title-icon"></i>
                    Настройки приватности
                </h2>
                <div class="profile-meta-row">
                    <span class="profile-meta-label">Личные сообщения</span>
                    <span class="profile-meta-value">
                        ${profile.privacy_dm === 'none' ? 'Никто' : 'Все'}
                    </span>
                </div>
                <a href="/settings" class="v1-btn v1-btn-primary v1-btn-sm" style="margin-top:var(--v1-space-4)">
                    <i class="fas fa-pen"></i>
                    Редактировать профиль
                </a>
            </section>
        </div>
    `;
}

function renderTariffCards() {
    return `
        <div class="v1-plan-grid">
            ${AUTOMUTE_PLANS.map((p) => `
                <div class="v1-card v1-plan-card">
                    <div class="v1-actions v1-actions-between">
                        <h4 class="v1-card-h">${escapeHtml(String(p.label))}</h4>
                        <span class="v1-badge v1-badge-info">${escapeHtml(String(p.badge))}</span>
                    </div>
                    <div class="v1-price">${escapeHtml(String(p.price))} <span>₽</span></div>
                    <button class="v1-btn v1-btn-primary v1-btn-sm automute-buy-btn" data-plan="${escapeHtml(String(p.id))}" ${activeView?.isPurchasing ? 'disabled' : ''}>
                        <i class="fas fa-shopping-cart"></i> Купить
                    </button>
                </div>
            `).join('')}
        </div>
    `;
}

function renderSubscriptionStatusCard() {
    if (!subscription || (!subscription.active && !subscription.pending_purchase && !subscription.license_key)) {
        return `
            <div class="v1-card v1-callout">
                <h3 class="v1-card-h">
                    <i class="fas fa-circle-info v1-title-icon"></i>
                    Купите подписку, чтобы пользоваться модом
                </h3>
                <p class="v1-muted">
                    После оплаты администратор подтвердит покупку — здесь появится ваш лицензионный ключ.
                </p>
            </div>
            ${renderTariffCards()}
        `;
    }

    if (subscription.active) {
        const days = subscription.seconds_left ? Math.floor(subscription.seconds_left / 86400) : 0;
        const hours = subscription.seconds_left
            ? Math.floor((subscription.seconds_left % 86400) / 3600) : 0;
        return `
            <div class="v1-card v1-callout success">
                <div class="v1-actions v1-actions-between">
                    <div>
                        <h3 class="v1-card-h">
                            <i class="fas fa-circle-check" aria-hidden="true"></i>
                            Подписка активна
                        </h3>
                        <p class="v1-muted">
                            Тариф: <strong>${escapeHtml(subscription.plan || '?')}</strong>
                            · истекает ${escapeHtml(formatDateTime(subscription.expires_at))}
                            (осталось ${escapeHtml(String(days))}д ${escapeHtml(String(hours))}ч)
                        </p>
                    </div>
                    <div class="v1-key-block">
                        <p class="v1-meta-l">Лицензионный ключ:</p>
                        <code>${escapeHtml(subscription.license_key || '—')}</code>
                    </div>
                </div>
            </div>
        `;
    }

    if (subscription.pending_purchase) {
        const p = subscription.pending_purchase;
        return `
            <div class="v1-card v1-callout warning">
                <h3 class="v1-card-h">
                    <i class="fas fa-hourglass-half" aria-hidden="true"></i>
                    Покупка ожидает подтверждения
                </h3>
                <p class="v1-muted">
                    Тариф ${escapeHtml(p.plan)} на ${escapeHtml(String(p.amount))} ₽,
                    комментарий <code>${escapeHtml(p.sbp_comment || '')}</code>
                </p>
            </div>
        `;
    }

    return `
        <div class="v1-card v1-callout danger">
            <h3 class="v1-card-h">
                <i class="fas fa-circle-exclamation" aria-hidden="true"></i>
                Подписка истекла
            </h3>
            <p class="v1-muted">Выберите новый тариф, чтобы продлить.</p>
        </div>
        ${renderTariffCards()}
    `;
}

function showSbpModal(sbp) {
    const modalId = showModal({
        title: 'Оплата через СБП',
        size: 'md',
        content: `
            <div class="v1-vstack">
                <p class="v1-muted">
                    Переведите <strong>${escapeHtml(String(sbp.amount))} ₽</strong>
                    на <strong>${escapeHtml(sbp.phone)}</strong>
                    (${escapeHtml(sbp.bank)}) с комментарием:
                </p>
                <div class="v1-code-box">
                    <code>${escapeHtml(sbp.comment)}</code>
                </div>
                <p class="v1-muted">Получатель: ${escapeHtml(sbp.recipient)}</p>
                <p class="v1-muted">
                    После того как вы переведёте деньги — администратор подтвердит покупку,
                    и здесь появится лицензионный ключ для активации мода.
                </p>
            </div>
        `,
        footer: `
            <button class="v1-btn" id="automute-close-sbp">Закрыть</button>
            <button class="v1-btn v1-btn-primary" id="automute-copy-sbp" data-comment="${escapeHtml(sbp.comment)}">
                <i class="fas fa-copy"></i> Скопировать комментарий
            </button>
        `,
    });

    const overlay = document.getElementById(`modal-${modalId}`);
    const close = overlay?.querySelector('#automute-close-sbp');
    const copy = overlay?.querySelector('#automute-copy-sbp');
    close?.addEventListener('click', closeModal);
    copy?.addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(copy.dataset.comment);
            if (copy.isConnected) showToast('Комментарий скопирован', 'success');
        } catch {
            if (copy.isConnected) showToast('Не удалось скопировать', 'error');
        }
    });
    return modalId;
}

function setPurchasing(view, isPurchasing) {
    view.isPurchasing = isPurchasing;
    document.getElementById('profile-content')?.querySelectorAll('.automute-buy-btn').forEach((button) => {
        button.disabled = isPurchasing;
    });
}

async function handleBuy(view, plan) {
    if (!view?.isMounted || view.isPurchasing) return;
    setPurchasing(view, true);
    let redirecting = false;
    try {
        const res = await automuteApi.subscribe(plan);
        if (!view.isMounted) return;
        if (res?.confirmation_url) {
            safeRedirect(res.confirmation_url);
            redirecting = true;
            showToast('Переходим к оплате…', 'info');
            return;
        }
        if (res?.sbp) {
            view.modalId = showSbpModal(res.sbp);
        } else {
            showToast('Покупка создана', 'success');
        }
        await loadAutomuteData(view);
    } catch (error) {
        if (view.isMounted) showToast(error?.message || 'Ошибка покупки', 'error');
    } finally {
        if (view.isMounted && !redirecting) setPurchasing(view, false);
    }
}

function renderLogsList() {
    if (!logs?.items?.length) {
        return `
            <div class="v1-empty">
                <i class="fas fa-list-alt v1-empty-icon" aria-hidden="true"></i>
                <p>Логов пока нет — мод ничего не отправлял.</p>
            </div>
        `;
    }

    return `
        <div class="v1-table-wrap">
                <table class="v1-table">
                    <thead>
                        <tr>
                            <th>Время</th>
                            <th>Игрок</th>
                            <th>Категория</th>
                            <th>Слово</th>
                            <th>Сервер</th>
                            <th>Скрин</th>
                        </tr>
                    </thead>
                    <tbody>
                        ${logs.items.map((log) => `
                            <tr>
                                <td>${escapeHtml(formatDateTime(log.triggered_at))}</td>
                                <td><code>${escapeHtml(log.player_name)}</code></td>
                                <td>${escapeHtml(log.category_name)}</td>
                                <td>${escapeHtml(log.word || '')}</td>
                                <td>${escapeHtml(log.server_address || '—')}</td>
                                <td>
                                    ${log.screenshot_url
                                        ? `<button type="button" class="v1-btn v1-btn-sm" data-screenshot-id="${escapeHtml(String(log.id))}" aria-label="Открыть скриншот">📷</button>`
                                        : '—'}
                                </td>
                            </tr>
                            ${log.triggered_message ? `
                                <tr>
                                    <td colspan="6" class="v1-table-note">
                                        <i class="fas fa-quote-right"></i>${escapeHtml(log.triggered_message)}
                                    </td>
                                </tr>
                            ` : ''}
                        `).join('')}
                    </tbody>
                </table>
        </div>
    `;
}

function renderAutomuteTab(view) {
    if (view.automuteError) {
        return `
            <div class="v1-empty" role="alert">
                <div class="v1-empty-h">Не удалось загрузить данные AutoMute</div>
                <p>${escapeHtml(view.automuteError)}</p>
                <button type="button" class="v1-btn" data-retry-automute>Повторить</button>
            </div>
        `;
    }
    if (!automuteLoaded) return '<div class="v1-loading" role="status">Загрузка…</div>';
    return `
        <div class="fade-in">
            ${renderSubscriptionStatusCard()}

            <h2 class="v1-section-title">
                <i class="fas fa-list-check v1-title-icon"></i>
                Логи нарушений
                <span>
                    (отправлены модом и хранятся на сервере)
                </span>
            </h2>
            ${renderLogsList()}
        </div>
    `;
}

async function showScreenshot(view, button) {
    if (!view.isMounted || !button.isConnected || button.disabled) return;
    button.disabled = true;
    let url = null;
    try {
        const screenshot = await automuteApi.getScreenshot(button.dataset.screenshotId);
        const screenshotUrl = URL.createObjectURL(screenshot);
        url = screenshotUrl;
        if (!view.isMounted || activeTab !== 'automute' || !button.isConnected) return;
        const image = document.createElement('img');
        image.src = screenshotUrl;
        image.alt = 'Скриншот нарушения';
        image.style.cssText = 'display:block;max-width:100%;height:auto;margin:auto';
        const modalId = showModal({
            title: 'Скриншот нарушения',
            size: 'lg',
            content: image,
            onClose: () => URL.revokeObjectURL(screenshotUrl),
        });
        if (modalId) {
            view.modalId = modalId;
            url = null;
        }
    } catch (error) {
        if (view.isMounted && activeTab === 'automute' && button.isConnected) {
            showToast(error?.message || 'Не удалось открыть скриншот', 'error');
        }
    } finally {
        if (url) URL.revokeObjectURL(url);
        if (view.isMounted && button.isConnected) button.disabled = false;
    }
}

function renderProfileContent() {
    const view = activeView;
    const container = document.getElementById('profile-content');
    if (!view?.isMounted || !container) return;

    container.innerHTML = `
        ${renderTabs()}
        <div id="profile-tab-content">
            ${activeTab === 'profile' ? renderProfileTab() : renderAutomuteTab(view)}
        </div>
    `;

    container.querySelectorAll('.v1-subtab').forEach((btn) => {
        btn.addEventListener('click', () => {
            if (!view.isMounted || activeTab === btn.dataset.tab) return;
            activeTab = btn.dataset.tab;
            if (activeTab === 'automute' && !automuteLoaded && !view.automuteError && !view.isLoadingAutomute) {
                loadAutomuteData(view);
            } else {
                renderProfileContent();
            }
        });
    });

    container.querySelector('[data-retry-automute]')?.addEventListener('click', () => loadAutomuteData(view));
    container.querySelectorAll('.automute-buy-btn').forEach((btn) => {
        btn.addEventListener('click', () => handleBuy(view, btn.dataset.plan));
    });
    container.querySelectorAll('[data-screenshot-id]').forEach((btn) => {
        btn.addEventListener('click', () => showScreenshot(view, btn));
    });
}

async function loadProfile(view) {
    const container = document.getElementById('profile-content');
    if (!container) return;

    try {
        const data = await meApi.getProfile();
        if (!view.isMounted) return;
        profile = data;
        applyUserAccentColor(profile?.accent_color || null);
        renderProfileContent();
    } catch (error) {
        if (!view.isMounted) return;
        container.innerHTML = `
            <div class="v1-empty">
                <i class="fas fa-exclamation-triangle v1-empty-icon" style="color:var(--v1-red)" aria-hidden="true"></i>
                <div class="v1-empty-h">Не удалось загрузить профиль</div>
                <p>${escapeHtml(error?.message || 'Ошибка запроса')}</p>
            </div>
        `;
        showToast(error?.message || 'Ошибка загрузки профиля', 'error');
    }
}

async function loadAutomuteData(view) {
    if (!view.isMounted || view.isLoadingAutomute) return;
    view.isLoadingAutomute = true;
    view.automuteError = null;
    if (activeTab === 'automute' && !automuteLoaded) renderProfileContent();
    const [newSubscription, newLogs] = await Promise.allSettled([
        automuteApi.getMySubscription(),
        automuteApi.getMyLogs(100, 0),
    ]);
    if (!view.isMounted) return;
    view.isLoadingAutomute = false;
    if (newSubscription.status === 'fulfilled' && newLogs.status === 'fulfilled') {
        subscription = newSubscription.value;
        logs = newLogs.value;
        automuteLoaded = true;
    } else {
        const failure = newSubscription.status === 'rejected' ? newSubscription : newLogs;
        view.automuteError = failure.reason?.message || 'Попробуйте загрузить данные ещё раз.';
        automuteLoaded = false;
    }
    if (activeTab === 'automute') renderProfileContent();
}

export function render() {
    return `
        <div class="v1-doc v1-doc-narrow">
            <div class="v1-page-header">
                <div class="v1-page-header-main">
                    <div class="v1-sec-kicker">// profile.js</div>
                    <h1 class="v1-page-title">
                        <i class="fas fa-user-circle v1-page-title-icon" aria-hidden="true"></i>Профиль
                    </h1>
                    <p class="v1-page-sub">Публичная карточка вашего аккаунта</p>
                </div>
                <a href="/settings" class="v1-btn v1-btn-sm">
                    <i class="fas fa-sliders"></i>
                    Настройки
                </a>
            </div>

            <div id="profile-content">
                <div class="v1-loading">Загрузка…</div>
            </div>
        </div>
    `;
}

export function mount() {
    const view = {
        isMounted: true, isPurchasing: false, isLoadingAutomute: false, automuteError: null, modalId: null,
    };
    activeView = view;
    activeTab = 'profile';
    return loadProfile(view);
}

export function unmount() {
    const view = activeView;
    activeView = null;
    if (view) {
        view.isMounted = false;
        if (view.modalId && document.getElementById(`modal-${view.modalId}`)) closeModal();
    }
    profile = null;
    subscription = null;
    logs = null;
    automuteLoaded = false;
    activeTab = 'profile';
}
