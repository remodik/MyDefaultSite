import { clearChatWebSocketStatus, authApi, conversationsApi, createChatWebSocket, meApi, resolveApiUrl, usersApi } from '../api.js';
import { getUser, isAuthenticated } from '../auth.js';
import { hideUserPopup, showUserPopup } from '../components/user-popup.js';
import { escapeHtml, formatRelativeTime, formatTime, renderMarkdown, renderMarkdownMath, showToast } from '../utils.js';
import { t } from '../i18n.js';

const MAX_RECONNECT_ATTEMPTS = 5;
const DM_POLL_INTERVAL_MS = 2500;
const DM_PAGE_SIZE = 50;
const SCROLL_BOTTOM_THRESHOLD = 72;

let ws = null;
let dmPollTimer = null;
let reconnectTimer = null;
let searchDebounceTimer = null;
let reconnectAttempts = 0;
let mounted = false;
let mountVersion = 0;
let conversationVersion = 0;
let conversationsRequestId = 0;
let searchRequestId = 0;
let pendingConversation = null;

let mode = 'global';
let activeConversationId = null;

let globalConnectionState = 'connecting';
let dmConnectionState = 'connected';

let globalMessages = [];
let dmMessages = [];
let conversations = [];
let searchResults = [];
let shouldStickToBottom = true;
let isSending = false;
let dmHasMoreHistory = true;
let isLoadingOlderDm = false;

let messagesEl = null;
let messagesInnerEl = null;
let formEl = null;
let inputEl = null;
let scrollBottomBtnEl = null;
let roomAvatarTriggerEl = null;
let roomAvatarEl = null;
let roomTitleTriggerEl = null;
let roomTitleEl = null;
let roomSubtitleEl = null;
let connectionStatusEl = null;
let conversationsListEl = null;
let searchInputEl = null;
let searchResultsEl = null;
let popupWriteHandler = null;

function normalizeMessage(raw) {
    return {
        id: raw?.id || `msg-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        type: raw?.type === 'system' ? 'system' : 'message',
        user_id: raw?.user_id || raw?.sender_id || '',
        username: raw?.display_name || raw?.username || 'Unknown',
        avatar_url: raw?.avatar_url || null,
        message: String(raw?.message ?? raw?.text ?? ''),
        timestamp: raw?.timestamp || raw?.created_at || new Date().toISOString(),
        systemType: raw?.systemType || 'info',
        systemIcon: raw?.systemIcon || 'info-circle',
    };
}

function activeMessages() {
    return mode === 'dm' ? dmMessages : globalMessages;
}

function isNearBottom(container) {
    if (!container) return true;
    const distance = container.scrollHeight - container.scrollTop - container.clientHeight;
    return distance <= SCROLL_BOTTOM_THRESHOLD;
}

function scrollToBottom(smooth = false) {
    if (!messagesEl) return;
    messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
}

function updateScrollButton() {
    if (!scrollBottomBtnEl) return;
    const hasRealMessages = activeMessages().some((item) => item.type === 'message');
    scrollBottomBtnEl.classList.toggle('is-visible', hasRealMessages && !shouldStickToBottom);
}

function setInputDisabled(disabled) {
    if (!inputEl || !formEl) return;
    const submit = formEl.querySelector('button[type="submit"]');
    inputEl.disabled = disabled;
    if (submit) submit.disabled = disabled || isSending;
}

function syncChannelDot() {
    const dot = document.getElementById('chat-channel-dot');
    if (!dot) return;
    const cls = globalConnectionState === 'connected'
        ? 'is-connected'
        : globalConnectionState === 'connecting' ? 'is-connecting' : 'is-disconnected';
    dot.className = `chat-channel-dot ${cls}`;
}

function renderConnectionStatus() {
    syncChannelDot();
    if (!connectionStatusEl) return;

    // Для личных диалогов справа показываем присутствие собеседника (partner.online),
    // основанное на его подключении к вебсокету общего чата.
    if (mode === 'dm') {
        const partner = currentConversation()?.partner || null;
        if (partner && typeof partner.online === 'boolean') {
            connectionStatusEl.innerHTML = partner.online
                ? `<span class="chat-status-dot is-connected"></span><span class="chat-status-text is-connected">в сети</span>`
                : `<span class="chat-status-dot is-offline"></span><span class="chat-status-text">не в сети</span>`;
        } else {
            connectionStatusEl.innerHTML = '';
        }
        return;
    }

    if (globalConnectionState === 'connected') {
        connectionStatusEl.innerHTML = `
            <span class="chat-status-dot is-connected"></span>
            <span class="chat-status-text is-connected">connected</span>
        `;
        return;
    }
    if (globalConnectionState === 'connecting') {
        connectionStatusEl.innerHTML = `
            <span class="chat-status-dot is-connecting pulse"></span>
            <span class="chat-status-text">connecting</span>
        `;
        return;
    }
    connectionStatusEl.innerHTML = `
        <span class="chat-status-dot is-disconnected pulse"></span>
        <span class="chat-status-text is-disconnected">disconnected</span>
    `;
}

function syncInputState() {
    if (mode === 'global') {
        setInputDisabled(globalConnectionState !== 'connected');
        return;
    }
    setInputDisabled(false);
}

function setGlobalConnectionState(nextState) {
    globalConnectionState = nextState;
    if (mode === 'global') {
        renderConnectionStatus();
        syncInputState();
    } else {
        syncChannelDot();
    }
}

function setDmConnectionState(nextState) {
    dmConnectionState = nextState;
    if (mode === 'dm') {
        renderConnectionStatus();
        syncInputState();
    }
}

function renderEmptyState() {
    if (mode === 'dm') {
        const label = dmConnectionState === 'connecting' ? t('loading')
            : dmConnectionState === 'disconnected' ? 'Не удалось загрузить сообщения' : 'Сообщений пока нет';
        return `
            <div class="chat-empty-state">
                <div class="chat-empty-icon"><i class="fas fa-comments"></i></div>
                <h3 role="status">${escapeHtml(label)}</h3>
            </div>
        `;
    }
    return `
        <div class="chat-empty-state">
            <div class="chat-empty-icon"><i class="fas fa-comment-dots"></i></div>
            <h3>${escapeHtml(t('chat_empty'))}</h3>
        </div>
    `;
}

function renderChatMessageContent(message) {
    const text = String(message ?? '');
    if (!window.marked) return escapeHtml(text).replace(/\n/g, '<br>');

    return String(renderMarkdown(text, { escapeMarkup: true }) || '');
}

function stripMarkdownToPlainText(value) {
    return String(value || '')
        .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
        .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
        .replace(/(^|\s)#{1,6}\s+/gm, '$1')
        .replace(/(^|\s)>\s?/gm, '$1')
        .replace(/\*\*([^*]+)\*\*/g, '$1')
        .replace(/__([^_]+)__/g, '$1')
        .replace(/\*([^*]+)\*/g, '$1')
        .replace(/_([^_]+)_/g, '$1')
        .replace(/~~([^~]+)~~/g, '$1')
        .replace(/`([^`]+)`/g, '$1')
        .replace(/\n+/g, ' ')
        .replace(/\s{2,}/g, ' ')
        .trim();
}

function getInitial(source) {
    return String(source || '?').charAt(0).toUpperCase();
}

// Детерминированный цвет ника из строки (для чужих сообщений в логе).
function colorFromString(source) {
    const value = String(source || '?');
    let hash = 0;
    for (let i = 0; i < value.length; i += 1) {
        hash = value.charCodeAt(i) + ((hash << 5) - hash);
        hash |= 0;
    }
    const hue = Math.abs(hash) % 360;
    return `hsl(${hue}, 62%, 68%)`;
}

function roomAvatarHtml(partner) {
    if (!partner) {
        return '<i class="fas fa-hashtag chat-room-icon-symbol"></i>';
    }
    if (partner.avatar_url) {
        return `<img src="${escapeHtml(resolveApiUrl(partner.avatar_url))}" alt="" class="chat-room-avatar-image">`;
    }
    const source = partner.display_name || partner.username || '?';
    return `<span class="chat-room-avatar-fallback">${escapeHtml(getInitial(source))}</span>`;
}

function applyRoomUserTrigger(userId) {
    const normalizedUserId = String(userId || '').trim();
    const canOpen = Boolean(normalizedUserId);

    if (roomAvatarTriggerEl) {
        roomAvatarTriggerEl.disabled = !canOpen;
        roomAvatarTriggerEl.classList.toggle('is-clickable', canOpen);
        if (canOpen) roomAvatarTriggerEl.dataset.userPopupId = normalizedUserId;
        else delete roomAvatarTriggerEl.dataset.userPopupId;
    }

    if (roomTitleTriggerEl) {
        roomTitleTriggerEl.disabled = !canOpen;
        roomTitleTriggerEl.classList.toggle('is-clickable', canOpen);
        if (canOpen) roomTitleTriggerEl.dataset.userPopupId = normalizedUserId;
        else delete roomTitleTriggerEl.dataset.userPopupId;
    }
}

function renderMessages(forceBottom = false, preserveScroll = false) {
    if (!messagesEl || !messagesInnerEl) return;
    const beforeHeight = messagesEl.scrollHeight;
    const beforeTop = messagesEl.scrollTop;
    const wasNearBottom = isNearBottom(messagesEl);
    const items = activeMessages();

    if (!items.length) {
        messagesInnerEl.innerHTML = renderEmptyState();
        shouldStickToBottom = true;
        updateScrollButton();
        return;
    }

    const currentUserId = getUser()?.id;
    messagesInnerEl.innerHTML = items.map((item) => {
        if (item.type === 'system') {
            return `<div class="chat-log-system">// ${escapeHtml(item.message)}</div>`;
        }

        const own = item.user_id === currentUserId;
        const renderedMessage = renderChatMessageContent(item.message);
        const popupDataAttr = item.user_id ? ` data-user-popup-id="${escapeHtml(item.user_id)}"` : '';
        const nameColor = own ? '#9cdcff' : colorFromString(item.user_id || item.username);
        const nameLabel = own ? 'Вы' : escapeHtml(item.username);
        return `
            <div class="chat-log-row ${own ? 'is-own' : ''}">
                <span class="chat-log-time">${escapeHtml(formatTime(item.timestamp))}</span>
                <span class="chat-log-name"${popupDataAttr} style="color:${nameColor}">${nameLabel}</span>
                <span class="chat-log-text">${renderedMessage}</span>
            </div>
        `;
    }).join('');
    renderMarkdownMath(messagesInnerEl);

    if (!preserveScroll && (forceBottom || shouldStickToBottom || wasNearBottom)) {
        scrollToBottom();
    } else {
        const delta = messagesEl.scrollHeight - beforeHeight;
        messagesEl.scrollTop = beforeTop + delta;
    }

    shouldStickToBottom = isNearBottom(messagesEl);
    updateScrollButton();
}

function currentConversation() {
    return conversations.find((item) => item.id === activeConversationId) || null;
}

function updateHeader() {
    if (!roomAvatarEl || !roomTitleEl || !roomSubtitleEl) return;

    if (mode === 'dm') {
        const partner = currentConversation()?.partner || null;
        const dialogName = partner?.display_name || partner?.username || 'Пользователь';
        roomAvatarEl.innerHTML = roomAvatarHtml(partner);
        roomTitleEl.textContent = dialogName;
        roomSubtitleEl.textContent = partner?.username ? `— @${partner.username}` : '';
        applyRoomUserTrigger(partner?.id || '');
    } else {
        roomAvatarEl.innerHTML = roomAvatarHtml(null);
        roomTitleEl.textContent = t('page_chat_title');
        roomSubtitleEl.textContent = `— ${t('page_chat_sub')}`;
        applyRoomUserTrigger('');
    }

    renderConnectionStatus();
    syncInputState();
}

function setDmInUrl(userId = null) {
    const url = new URL(window.location.href);
    if (userId) url.searchParams.set('dm', userId);
    else url.searchParams.delete('dm');
    const path = `${url.pathname}${url.search}${url.hash}`;
    history.replaceState({ path }, '', path);
}

function avatarHtml(partner) {
    if (partner?.avatar_url) {
        return `<img src="${escapeHtml(resolveApiUrl(partner.avatar_url))}" alt="" class="dm-item-avatar-image">`;
    }
    const source = partner?.display_name || partner?.username || '?';
    return `<span class="dm-item-avatar-fallback">${escapeHtml(getInitial(source))}</span>`;
}

function renderConversationsList() {
    if (!conversationsListEl) return;

    const dotState = globalConnectionState === 'connected'
        ? 'is-connected'
        : globalConnectionState === 'connecting' ? 'is-connecting' : 'is-disconnected';

    const rows = conversations.map((item) => {
        const active = mode === 'dm' && item.id === activeConversationId;
        const partner = item.partner || {};
        const name = partner.display_name || partner.username || 'Пользователь';
        const previewText = stripMarkdownToPlainText(item.last_message || '') || 'Нет сообщений';
        const time = item.last_message_at ? formatRelativeTime(item.last_message_at) : '';
        const partnerId = partner.id ? escapeHtml(partner.id) : '';
        const unread = Number(item.unread || 0);
        const online = partner.online === true;

        return `
            <button class="dm-row-compact ${active ? 'is-active' : ''} ${unread > 0 ? 'has-unread' : ''}" data-conversation-id="${escapeHtml(item.id)}">
                <span class="dm-row-avatar"${partnerId ? ` data-user-popup-id="${partnerId}"` : ''}>
                    ${avatarHtml(partner)}
                    <span class="dm-row-presence ${online ? 'is-online' : 'is-offline'}"></span>
                </span>
                <span class="dm-row-body">
                    <span class="dm-row-top">
                        <span class="dm-row-name">${escapeHtml(name)}</span>
                        <span class="dm-row-time">${escapeHtml(time)}</span>
                    </span>
                    <span class="dm-row-bottom">
                        <span class="dm-row-preview">${escapeHtml(previewText)}</span>
                        ${unread > 0 ? `<span class="dm-row-badge">${unread > 99 ? '99+' : unread}</span>` : ''}
                    </span>
                </span>
            </button>
        `;
    }).join('');

    conversationsListEl.innerHTML = `
        <div class="chat-sidebar-section-h">Канал</div>
        <button class="chat-channel-row ${mode === 'global' ? 'is-active' : ''}" data-action="global-room">
            <span class="chat-channel-icon">#</span>
            <span class="chat-channel-body">
                <span class="chat-channel-name">${escapeHtml(t('page_chat_title'))}</span>
                <span class="chat-channel-sub">все участники</span>
            </span>
            <span id="chat-channel-dot" class="chat-channel-dot ${dotState}"></span>
        </button>

        <div class="chat-sidebar-divider"></div>

        <div class="chat-sidebar-section-h chat-sidebar-section-personal">
            <span>Личные (${conversations.length})</span>
            <button type="button" class="chat-section-add" data-action="new-dialog" aria-label="Новый диалог"><i class="fas fa-plus"></i></button>
        </div>

        ${rows || `
            <div class="chat-sidebar-empty">
                <i class="fas fa-comments"></i>
                <p>Пока нет диалогов. Найдите пользователя через поиск.</p>
            </div>
        `}
    `;
}

function renderSearchResults() {
    if (!searchResultsEl || !searchInputEl) return;
    const query = searchInputEl.value.trim();
    if (!query) {
        searchResultsEl.classList.add('hidden');
        searchResultsEl.innerHTML = '';
        return;
    }
    if (!searchResults.length) {
        searchResultsEl.classList.remove('hidden');
        searchResultsEl.innerHTML = '<div class="dm-search-empty">Ничего не найдено</div>';
        return;
    }
    searchResultsEl.classList.remove('hidden');
    searchResultsEl.innerHTML = searchResults.map((item) => `
        <button class="dm-search-item ${item.can_receive_dm === false ? 'is-disabled' : ''}" data-user-id="${escapeHtml(item.id)}" ${item.can_receive_dm === false ? 'data-disabled="1"' : ''}>
            <span class="dm-search-name">${escapeHtml(item.display_name || item.username)}</span>
            <span class="dm-search-meta">@${escapeHtml(item.username)}</span>
            ${item.can_receive_dm === false ? '<span class="dm-search-badge">DM закрыты</span>' : ''}
        </button>
    `).join('');
}

async function loadConversations(silent = false) {
    const requestId = ++conversationsRequestId;
    try {
        const items = await meApi.getConversations();
        if (!mounted || requestId !== conversationsRequestId) return;
        conversations = items.sort((a, b) => (b.updated_at || '').localeCompare(a.updated_at || ''));
        renderConversationsList();
        updateHeader();
    } catch (error) {
        if (mounted && requestId === conversationsRequestId && !silent) {
            showToast(error.message || 'Не удалось загрузить диалоги', 'error');
        }
    }
}

function isCurrentConversation(id, version) {
    return mounted && id === activeConversationId && version === conversationVersion;
}

function mergeDmMessages(items) {
    const byId = new Map(dmMessages.map((message) => [message.id, message]));
    for (const raw of items) {
        const message = normalizeMessage(raw);
        if (!byId.has(message.id)) byId.set(message.id, message);
    }
    if (byId.size === dmMessages.length) return false;
    dmMessages = [...byId.values()].sort((a, b) => a.timestamp.localeCompare(b.timestamp));
    return true;
}

async function loadDmMessages(forceBottom = false, silent = false) {
    const targetConvId = activeConversationId;
    const targetVersion = conversationVersion;
    if (!targetConvId) return;
    try {
        const items = await conversationsApi.getMessages(targetConvId, { limit: DM_PAGE_SIZE });
        if (!isCurrentConversation(targetConvId, targetVersion)) return;
        const fresh = items || [];
        if (!silent) dmHasMoreHistory = fresh.length >= DM_PAGE_SIZE;
        const changed = mergeDmMessages(fresh);
        const wasDisconnected = dmConnectionState === 'disconnected';
        setDmConnectionState('connected');
        if (changed || !silent || wasDisconnected) renderMessages(forceBottom);
    } catch (error) {
        if (!isCurrentConversation(targetConvId, targetVersion)) return;
        setDmConnectionState('disconnected');
        if (!dmMessages.length) renderMessages();
        if (!silent) showToast(error.message || 'Не удалось загрузить DM сообщения', 'error');
    }
}

async function loadOlderDmMessages() {
    const targetConvId = activeConversationId;
    const targetVersion = conversationVersion;
    if (!targetConvId || !dmHasMoreHistory || isLoadingOlderDm) return;
    const oldest = dmMessages.find((item) => item.type !== 'system');
    if (!oldest) return;

    isLoadingOlderDm = true;
    try {
        const items = await conversationsApi.getMessages(targetConvId, {
            limit: DM_PAGE_SIZE, before: oldest.timestamp,
        });
        if (!isCurrentConversation(targetConvId, targetVersion)) return;
        const older = items || [];
        dmHasMoreHistory = older.length >= DM_PAGE_SIZE;
        if (mergeDmMessages(older)) renderMessages(false, true);
    } catch (error) {
        if (isCurrentConversation(targetConvId, targetVersion)) {
            showToast(error.message || 'Не удалось загрузить историю диалога', 'error');
        }
    } finally {
        if (isCurrentConversation(targetConvId, targetVersion)) isLoadingOlderDm = false;
    }
}

function stopDmPolling() {
    clearTimeout(dmPollTimer);
    dmPollTimer = null;
}

function startDmPolling(targetConvId, targetVersion) {
    stopDmPolling();
    const poll = async () => {
        if (!isCurrentConversation(targetConvId, targetVersion)) return;
        dmPollTimer = null;
        await loadDmMessages(false, true);
        if (isCurrentConversation(targetConvId, targetVersion)) {
            dmPollTimer = setTimeout(poll, DM_POLL_INTERVAL_MS);
        }
    };
    dmPollTimer = setTimeout(poll, DM_POLL_INTERVAL_MS);
}

function changeChannel(conversation = null, updateUrl = true) {
    hideUserPopup();
    pendingConversation = null;
    const version = ++conversationVersion;
    stopDmPolling();
    if (isSending && inputEl) {
        inputEl.value = '';
        inputEl.style.height = 'auto';
    }
    isSending = false;
    mode = conversation ? 'dm' : 'global';
    activeConversationId = conversation?.id ?? null;
    dmMessages = [];
    dmHasMoreHistory = true;
    isLoadingOlderDm = false;
    shouldStickToBottom = true;
    if (updateUrl) setDmInUrl(conversation?.partner?.id);
    if (conversation) setDmConnectionState('connecting');
    updateHeader();
    renderConversationsList();
    renderMessages(true);
    return version;
}

function activateGlobal(updateUrl = true) {
    changeChannel(null, updateUrl);
}

async function activateConversation(conversation, updateUrl = true) {
    if (!conversation?.id) return;
    if (conversation.id === activeConversationId) {
        pendingConversation = null;
        return;
    }
    const version = changeChannel(conversation, updateUrl);
    await loadDmMessages(true);
    if (isCurrentConversation(conversation.id, version)) startDmPolling(conversation.id, version);
}

async function startConversationWithUser(userId, updateUrl = true) {
    const normalizedUserId = String(userId || '').trim();
    if (!normalizedUserId || !mounted) return;

    const existing = conversations.find((item) => item.partner?.id === normalizedUserId);
    if (existing) {
        clearSearch();
        await activateConversation(existing, updateUrl);
        return;
    }

    if (pendingConversation?.userId === normalizedUserId) return;
    const request = { userId: normalizedUserId };
    pendingConversation = request;
    const currentMount = mountVersion;
    try {
        const conversation = await conversationsApi.createOrGet(normalizedUserId);
        if (!mounted || pendingConversation !== request) return;
        ++conversationsRequestId;
        conversations = [conversation, ...conversations.filter((item) => item.id !== conversation.id)];
        clearSearch();
        await activateConversation(conversation, updateUrl);
        if (mounted && mountVersion === currentMount) await loadConversations(true);
    } catch (error) {
        if (mounted && pendingConversation === request) {
            showToast(error.message || 'Не удалось создать диалог', 'error');
        }
    } finally {
        if (pendingConversation === request) pendingConversation = null;
    }
}

async function sendMessage(text) {
    const payload = text.trim();
    if (!payload) return false;

    if (mode === 'global') {
        if (!ws || ws.readyState !== WebSocket.OPEN) {
            showToast('Нет подключения к общему чату', 'error');
            return false;
        }
        ws.send(JSON.stringify({ message: payload }));
        return true;
    }

    const targetConvId = activeConversationId;
    const targetVersion = conversationVersion;
    const currentMount = mountVersion;
    if (!targetConvId) {
        showToast('Сначала выберите диалог', 'warning');
        return false;
    }

    try {
        const message = await conversationsApi.sendMessage(targetConvId, payload);
        if (isCurrentConversation(targetConvId, targetVersion)) {
            mergeDmMessages([message]);
            setDmConnectionState('connected');
            renderMessages(true);
        }
        if (mounted && mountVersion === currentMount) void loadConversations(true);
        return true;
    } catch (error) {
        if (isCurrentConversation(targetConvId, targetVersion)) {
            setDmConnectionState('disconnected');
            showToast(error.message || 'Не удалось отправить сообщение', 'error');
        }
        return false;
    }
}

function detachWebSocket() {
    const socket = ws;
    if (socket) socket.onopen = socket.onmessage = socket.onclose = socket.onerror = null;
    ws = null;
    return socket;
}

function connectWebSocket() {
    if (!mounted || ws || !isAuthenticated()) return;

    clearTimeout(reconnectTimer);
    reconnectTimer = null;
    const currentMount = mountVersion;
    setGlobalConnectionState('connecting');
    const socket = createChatWebSocket(
        (data) => {
            if (!mounted || ws !== socket) return;
            if (data.type === 'history') {
                globalMessages = (data.messages || []).map(normalizeMessage);
                if (mode === 'global') renderMessages(true);
                return;
            }
            if (data.type === 'message') {
                globalMessages.push(normalizeMessage(data.data));
                if (mode === 'global') renderMessages();
                return;
            }
            if (data.type === 'user_joined') {
                globalMessages.push(normalizeMessage({
                    type: 'system',
                    message: `${data.username} присоединился к чату`,
                    systemType: 'join',
                    systemIcon: 'user-plus',
                }));
                if (mode === 'global') renderMessages();
                return;
            }
            if (data.type === 'user_left') {
                globalMessages.push(normalizeMessage({
                    type: 'system',
                    message: `${data.username} покинул чат`,
                    systemType: 'leave',
                    systemIcon: 'user-minus',
                }));
                if (mode === 'global') renderMessages();
            }
        },
        () => {
            if (!mounted || ws !== socket) return;
            reconnectAttempts = 0;
            setGlobalConnectionState('connected');
        },
        () => {
            if (!mounted || ws !== socket) return;
            detachWebSocket();
            setGlobalConnectionState('disconnected');
            if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) return;
            reconnectAttempts += 1;
            clearTimeout(reconnectTimer);
            reconnectTimer = setTimeout(() => {
                if (!mounted || mountVersion !== currentMount) return;
                reconnectTimer = null;
                connectWebSocket();
            }, 2000 * reconnectAttempts);
            authApi.getMe().catch(() => {});
        },
        () => {
            if (mounted && ws === socket) setGlobalConnectionState('disconnected');
        },
    );
    ws = socket;
}

async function applyModeFromUrl() {
    const dmUserId = (new URL(window.location.href).searchParams.get('dm') || '').trim();
    if (dmUserId) await startConversationWithUser(dmUserId, false);
}

function showPopupFromTrigger(triggerEl) {
    const userId = String(triggerEl?.dataset?.userPopupId || '').trim();
    if (!userId) return;
    showUserPopup(userId, triggerEl);
}

function stopSearch() {
    clearTimeout(searchDebounceTimer);
    searchDebounceTimer = null;
    ++searchRequestId;
}

function clearSearch() {
    stopSearch();
    searchResults = [];
    if (searchInputEl) searchInputEl.value = '';
    renderSearchResults();
}

function handleSearchInput() {
    if (!mounted || !searchInputEl) return;
    stopSearch();
    const requestId = searchRequestId;
    const query = searchInputEl.value.trim();
    if (!query) {
        clearSearch();
        return;
    }

    searchResultsEl?.classList.add('hidden');
    searchDebounceTimer = setTimeout(async () => {
        searchDebounceTimer = null;
        try {
            const results = await usersApi.search(query, 20);
            if (!mounted || requestId !== searchRequestId) return;
            searchResults = results;
        } catch (error) {
            if (!mounted || requestId !== searchRequestId) return;
            searchResults = [];
            showToast(error.message || 'Ошибка поиска пользователей', 'error');
        }
        renderSearchResults();
    }, 250);
}

export function render() {
    return `
        <div class="chat-shell">
            <div class="chat-topbar">
                <div class="chat-topbar-main">
                    <button type="button" id="chat-room-avatar-trigger" class="chat-room-avatar-trigger" aria-label="Открыть профиль пользователя">
                        <span id="chat-room-avatar" class="chat-room-icon">
                            <i class="fas fa-hashtag chat-room-icon-symbol"></i>
                        </span>
                    </button>
                    <div class="chat-room-header-meta">
                        <button type="button" id="chat-room-title-trigger" class="chat-room-title-trigger" aria-label="Открыть профиль пользователя">
                            <span id="chat-room-title" class="chat-room-title">${escapeHtml(t('page_chat_title'))}</span>
                        </button>
                        <p id="chat-room-subtitle" class="chat-room-subtitle">${escapeHtml(t('page_chat_sub'))}</p>
                    </div>
                </div>
                <div id="connection-status" class="chat-connection-status"></div>
            </div>

            <div class="chat-layout">
                <section class="chat-column">
                    <div class="chat-main">
                        <div class="chat-messages" id="chat-messages">
                            <div class="chat-messages-spacer"></div>
                            <div class="chat-messages-inner" id="chat-messages-inner"></div>
                        </div>
                        <button type="button" id="chat-scroll-bottom-btn" class="chat-scroll-bottom-btn" aria-label="Прокрутить вниз">
                            <i class="fas fa-chevron-down"></i><span>Вниз</span>
                        </button>
                    </div>
                    <div class="chat-input-container">
                        <form id="chat-form" class="chat-input">
                            <span class="chat-input-prompt">&gt;</span>
                            <textarea id="message-input" class="chat-input-field" placeholder="${escapeHtml(t('chat_input_ph'))}" maxlength="1000" rows="1" disabled></textarea>
                            <button type="submit" class="chat-send-btn" disabled>send <span class="chat-send-key">↵</span></button>
                        </form>
                    </div>
                </section>

                <aside class="chat-sidebar">
                    <div class="chat-sidebar-search">
                        <i class="fas fa-search chat-sidebar-search-icon"></i>
                        <input id="dm-search-input" type="text" class="chat-sidebar-search-input" placeholder="Поиск / новый диалог..." autocomplete="off">
                        <div id="dm-search-results" class="dm-search-results hidden"></div>
                    </div>
                    <div id="dm-conversations-list" class="chat-sidebar-scroll"></div>
                </aside>
            </div>
        </div>
    `;
}

export async function mount() {
    mounted = true;
    const currentMount = ++mountVersion;
    const initialChannel = ++conversationVersion;
    reconnectAttempts = 0;
    globalConnectionState = 'connecting';
    dmConnectionState = 'connected';
    shouldStickToBottom = true;
    mode = 'global';
    activeConversationId = null;

    messagesEl = document.getElementById('chat-messages');
    messagesInnerEl = document.getElementById('chat-messages-inner');
    formEl = document.getElementById('chat-form');
    inputEl = document.getElementById('message-input');
    scrollBottomBtnEl = document.getElementById('chat-scroll-bottom-btn');
    roomAvatarTriggerEl = document.getElementById('chat-room-avatar-trigger');
    roomAvatarEl = document.getElementById('chat-room-avatar');
    roomTitleTriggerEl = document.getElementById('chat-room-title-trigger');
    roomTitleEl = document.getElementById('chat-room-title');
    roomSubtitleEl = document.getElementById('chat-room-subtitle');
    connectionStatusEl = document.getElementById('connection-status');
    conversationsListEl = document.getElementById('dm-conversations-list');
    searchInputEl = document.getElementById('dm-search-input');
    searchResultsEl = document.getElementById('dm-search-results');

    if (formEl) {
        formEl.addEventListener('submit', async (event) => {
            event.preventDefault();
            if (!mounted || !inputEl || isSending) return;
            const composer = inputEl;
            const targetVersion = conversationVersion;
            const text = composer.value;
            if (!text.trim()) return;
            isSending = true;
            syncInputState();
            try {
                const sent = await sendMessage(text);
                if (sent && mounted && targetVersion === conversationVersion && composer.value === text) {
                    composer.value = '';
                    composer.style.height = 'auto';
                }
            } finally {
                if (mounted && targetVersion === conversationVersion) {
                    isSending = false;
                    syncInputState();
                }
            }
        });
    }

    if (inputEl) {
        inputEl.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                formEl?.requestSubmit();
            }
        });
        inputEl.addEventListener('input', () => {
            inputEl.style.height = 'auto';
            inputEl.style.height = `${Math.min(inputEl.scrollHeight, 160)}px`;
        });
        inputEl.style.height = 'auto';
    }

    messagesEl?.addEventListener('scroll', () => {
        shouldStickToBottom = isNearBottom(messagesEl);
        updateScrollButton();
        if (mode === 'dm' && messagesEl.scrollTop <= SCROLL_BOTTOM_THRESHOLD) {
            loadOlderDmMessages();
        }
    }, { passive: true });

    messagesEl?.addEventListener('click', (event) => {
        const trigger = event.target.closest('[data-user-popup-id]');
        if (!trigger) return;
        showPopupFromTrigger(trigger);
    });

    scrollBottomBtnEl?.addEventListener('click', () => {
        shouldStickToBottom = true;
        scrollToBottom(true);
        updateScrollButton();
    });

    conversationsListEl?.addEventListener('click', (event) => {
        const avatarTrigger = event.target.closest('.dm-row-avatar[data-user-popup-id]');
        if (avatarTrigger) {
            event.preventDefault();
            event.stopPropagation();
            showPopupFromTrigger(avatarTrigger);
            return;
        }

        const addBtn = event.target.closest('[data-action="new-dialog"]');
        if (addBtn) {
            event.preventDefault();
            searchInputEl?.focus();
            return;
        }

        const globalBtn = event.target.closest('[data-action="global-room"]');
        if (globalBtn) {
            activateGlobal();
            return;
        }

        const item = event.target.closest('[data-conversation-id]');
        if (!item) return;
        const conversation = conversations.find((entry) => entry.id === item.dataset.conversationId);
        if (conversation) activateConversation(conversation);
    });

    roomAvatarTriggerEl?.addEventListener('click', () => {
        showPopupFromTrigger(roomAvatarTriggerEl);
    });

    roomTitleTriggerEl?.addEventListener('click', () => {
        showPopupFromTrigger(roomTitleTriggerEl);
    });

    searchResultsEl?.addEventListener('click', (event) => {
        const item = event.target.closest('[data-user-id]');
        if (!item || item.dataset.disabled === '1') return;
        startConversationWithUser(item.dataset.userId || '');
    });

    searchInputEl?.addEventListener('input', handleSearchInput);

    popupWriteHandler = (event) => {
        const userId = String(event.detail?.userId || '').trim();
        if (!userId) return;
        startConversationWithUser(userId);
    };
    window.addEventListener('user-popup:write', popupWriteHandler);

    updateHeader();
    renderMessages();
    renderConversationsList();
    updateScrollButton();

    connectWebSocket();
    await loadConversations();
    if (mounted && mountVersion === currentMount && conversationVersion === initialChannel && !pendingConversation) {
        await applyModeFromUrl();
    }
}

export function unmount() {
    mounted = false;
    pendingConversation = null;
    ++conversationsRequestId;
    hideUserPopup();
    stopDmPolling();
    stopSearch();
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
    if (popupWriteHandler) {
        window.removeEventListener('user-popup:write', popupWriteHandler);
        popupWriteHandler = null;
    }
    detachWebSocket()?.close();
    clearChatWebSocketStatus();
    isSending = false;
    isLoadingOlderDm = false;
    globalMessages = [];
    dmMessages = [];
    conversations = [];
    searchResults = [];
    messagesEl = null;
    messagesInnerEl = null;
    formEl = null;
    inputEl = null;
    scrollBottomBtnEl = null;
    roomAvatarTriggerEl = null;
    roomAvatarEl = null;
    roomTitleTriggerEl = null;
    roomTitleEl = null;
    roomSubtitleEl = null;
    connectionStatusEl = null;
    conversationsListEl = null;
    searchInputEl = null;
    searchResultsEl = null;
}
