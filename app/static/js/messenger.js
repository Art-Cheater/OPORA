(() => {
  const app = document.getElementById("messengerApp");
  if (!app) return;

  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const currentUserName = app.dataset.currentUserName || "Вы";

  const conversationList = document.getElementById("conversationList");
  const userList = document.getElementById("userList");
  const searchResults = document.getElementById("searchResults");
  const globalSearch = document.getElementById("globalSearch");
  const chatsPanel = document.getElementById("chatsPanel");
  const usersPanel = document.getElementById("usersPanel");
  const searchPanel = document.getElementById("searchPanel");
  const emptyState = document.getElementById("emptyState");
  const chatView = document.getElementById("chatView");
  const messagesContainer = document.getElementById("messagesContainer");
  const messageInput = document.getElementById("messageInput");
  const sendBtn = document.getElementById("sendBtn");
  const fileInput = document.getElementById("fileInput");
  const chatPeerName = document.getElementById("chatPeerName");
  const chatPeerStatus = document.getElementById("chatPeerStatus");
  const chatPeerAvatar = document.getElementById("chatPeerAvatar");
  const chatBackBtn = document.getElementById("chatBackBtn");
  const replyBar = document.getElementById("replyBar");
  const replyBarLabel = document.getElementById("replyBarLabel");
  const replyBarText = document.getElementById("replyBarText");
  const replyBarClose = document.getElementById("replyBarClose");
  const attachPreview = document.getElementById("attachPreview");
  const cardPicker = document.getElementById("cardPicker");
  const cardPickerTabs = document.getElementById("cardPickerTabs");
  const cardPickerSearch = document.getElementById("cardPickerSearch");
  const cardPickerResults = document.getElementById("cardPickerResults");
  const cardPickerClose = document.getElementById("cardPickerClose");
  const cardAttachBtn = document.getElementById("cardAttachBtn");
  const chatSearchBtn = document.getElementById("chatSearchBtn");
  const chatSearchBox = document.getElementById("chatSearchBox");
  const chatSearchInput = document.getElementById("chatSearchInput");
  const chatSearchResults = document.getElementById("chatSearchResults");
  const chatSearchClose = document.getElementById("chatSearchClose");
  const chatGalleryBtn = document.getElementById("chatGalleryBtn");
  const chatGallery = document.getElementById("chatGallery");
  const galleryClose = document.getElementById("galleryClose");
  const galleryPhotos = document.getElementById("galleryPhotos");
  const galleryFiles = document.getElementById("galleryFiles");
  const chatBgBtn = document.getElementById("chatBgBtn");
  const bgPicker = document.getElementById("bgPicker");
  const bgPickerClose = document.getElementById("bgPickerClose");
  const bgPickerGrid = document.getElementById("bgPickerGrid");
  const bgApplyAll = document.getElementById("bgApplyAll");
  const pinBar = document.getElementById("pinBar");
  const pinBarMain = document.getElementById("pinBarMain");
  const pinBarText = document.getElementById("pinBarText");
  const pinBarUnpin = document.getElementById("pinBarUnpin");
  const pinList = document.getElementById("pinList");
  const imageLightbox = document.getElementById("imageLightbox");
  const lightboxImage = document.getElementById("lightboxImage");
  const lightboxClose = document.getElementById("lightboxClose");

  let activeConversationId = null;
  let activePeer = null;
  let lastMessageId = null;
  let pollTimer = null;
  let heartbeatTimer = null;
  let searchTimer = null;
  let chatSearchTimer = null;
  let editingMessage = null;
  let viewingHistory = false;
  let pinnedMessages = [];
  let pinIndex = 0;
  let selectedBackground = "default";
  const backgroundPresets = [
    { id: "default", label: "Стандарт" },
    { id: "dots", label: "Точки" },
    { id: "grid", label: "Сетка" },
    { id: "paper", label: "Бумага" },
    { id: "mint", label: "Мята" },
    { id: "sky", label: "Небо" },
    { id: "sand", label: "Песок" },
    { id: "night", label: "Ночь" },
  ];
  let unreadEtag = null;
  let replyTarget = null;
  let pendingFiles = [];
  let cardTypes = [];
  let activeCardType = null;
  let cardSearchTimer = null;
  let knownUnreadTotal = null;
  let unreadPollTimer = null;
  let conversationsRequest = null;
  let unreadRequest = null;
  let sending = false;
  let messagesAbort = null;
  const drafts = new Map();
  const pollIntervalMs = Number(app.dataset.pollInterval || 8000);
  const unreadIntervalMs = Number(app.dataset.unreadInterval || 15000);
  const notify = window.OporaMessengerNotify;

  function api(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !(options.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
    }
    if (csrfToken) headers["X-CSRFToken"] = csrfToken;
    return fetch(url, { ...options, headers });
  }

  const moscowZone = "Europe/Moscow";

  function moscowDay(date) {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone: moscowZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(date);
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const now = new Date();
    const time = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", timeZone: moscowZone });
    if (moscowDay(d) === moscowDay(now)) {
      return time;
    }
    const date = d.toLocaleDateString("ru-RU", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      timeZone: moscowZone,
    });
    return `${date} ${time}`;
  }

  function pluralRu(n, one, few, many) {
    const n10 = n % 10;
    const n100 = n % 100;
    if (n10 === 1 && n100 !== 11) return one;
    if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return few;
    return many;
  }

  function formatPresence(user) {
    if (!user) return "не в сети";
    if (user.is_online) return "в сети";
    if (!user.last_seen_at) return "не в сети";
    const d = new Date(user.last_seen_at);
    if (Number.isNaN(d.getTime())) return "не в сети";
    const now = new Date();
    const diff = now.getTime() - d.getTime();
    const time = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", timeZone: moscowZone });
    if (diff >= 0 && diff < 45000) return "был(а) только что";
    const minutes = Math.floor(diff / 60000);
    if (minutes > 0 && minutes < 60) {
      return `был(а) ${minutes} ${pluralRu(minutes, "минуту", "минуты", "минут")} назад`;
    }
    const hours = Math.floor(minutes / 60);
    if (hours > 0 && hours < 6) {
      return `был(а) ${hours} ${pluralRu(hours, "час", "часа", "часов")} назад`;
    }
    const sameDay = moscowDay(d) === moscowDay(now);
    const yesterday = new Date(now.getTime() - 86400000);
    if (sameDay) return `был(а) сегодня в ${time}`;
    if (moscowDay(d) === moscowDay(yesterday)) return `был(а) вчера в ${time}`;
    const date = d.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit", timeZone: moscowZone });
    return `был(а) ${date} в ${time}`;
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = text || "";
    return div.innerHTML;
  }

  function isNearBottom(el, threshold = 80) {
    return el.scrollHeight - el.scrollTop - el.clientHeight <= threshold;
  }

  function scrollMessagesToBottom() {
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  }

  function renderAvatar(el, user, online = false) {
    el.textContent = user.initial || "?";
    el.classList.toggle("tg-avatar--online", online);
  }

  function updatePeerStatus(peer) {
    if (!peer) return;
    chatPeerStatus.textContent = formatPresence(peer);
    chatPeerStatus.classList.toggle("online", !!peer.is_online);
    renderAvatar(chatPeerAvatar, peer, !!peer.is_online);
  }

  function showPanel(name) {
    chatsPanel.classList.toggle("d-none", name !== "chats");
    usersPanel.classList.toggle("d-none", name !== "users");
    searchPanel.classList.toggle("d-none", name !== "search");
    if (name !== "search") {
      document.querySelectorAll(".tg-tab").forEach((tab) => {
        tab.classList.toggle("active", tab.dataset.tab === name);
      });
    }
  }

  function saveDraft() {
    if (!activeConversationId) return;
    drafts.set(activeConversationId, {
      text: messageInput.value,
      reply: replyTarget,
    });
  }

  function restoreDraft(conversationId) {
    const draft = drafts.get(conversationId);
    messageInput.value = draft?.text || "";
    messageInput.style.height = "auto";
    if (messageInput.value) {
      messageInput.style.height = `${Math.min(messageInput.scrollHeight, 120)}px`;
    }
    if (draft?.reply) {
      setReplyTarget(draft.reply);
    } else {
      clearReplyTarget();
    }
  }

  function clearComposerState() {
    editingMessage = null;
    messageInput.value = "";
    messageInput.style.height = "auto";
    clearReplyTarget();
    clearPendingFiles();
    closeCardPicker();
    closeChatTools();
  }

  function cancelEdit(restoreDraftText = true) {
    editingMessage = null;
    if (restoreDraftText && activeConversationId) {
      restoreDraft(activeConversationId);
      return;
    }
    replyBar.classList.add("d-none");
    replyBarText.textContent = "";
  }

  function startEdit(msg) {
    if (!msg?.is_mine) return;
    saveDraft();
    replyTarget = null;
    editingMessage = { id: msg.id, body: msg.body || "" };
    replyBar.classList.remove("d-none");
    replyBarLabel.textContent = "Редактирование";
    replyBarText.textContent = messagePreviewText(msg);
    messageInput.value = msg.body || "";
    messageInput.style.height = "auto";
    messageInput.style.height = `${Math.min(messageInput.scrollHeight, 120)}px`;
    messageInput.focus();
  }

  function setReplyTarget(msg) {
    editingMessage = null;
    replyTarget = {
      id: msg.id,
      body: msg.body || msg.file?.name || msg.replyPreview || "",
      is_mine: !!msg.is_mine,
      sender_name: msg.is_mine
        ? currentUserName
        : msg.sender_name || activePeer?.full_name || "Собеседник",
    };
    replyBar.classList.remove("d-none");
    replyBarLabel.textContent = replyTarget.is_mine ? "Ответ себе" : `Ответ ${replyTarget.sender_name}`;
    replyBarText.textContent = replyTarget.body || "Вложение";
    messageInput.focus();
  }

  function clearReplyTarget() {
    replyTarget = null;
    replyBar.classList.add("d-none");
    replyBarText.textContent = "";
  }

  function messagePreviewText(msg) {
    if (msg.body && msg.body.trim()) return msg.body.trim();
    if (msg.card?.title) return msg.card.title;
    if (msg.file?.name) return msg.file.name;
    if (msg.has_attachment) return "Вложение";
    return "Сообщение";
  }

  function clearPendingFiles() {
    pendingFiles.forEach((item) => {
      if (item.url) URL.revokeObjectURL(item.url);
    });
    pendingFiles = [];
    renderAttachPreview();
  }

  function renderAttachPreview() {
    attachPreview.innerHTML = "";
    if (!pendingFiles.length) {
      attachPreview.classList.add("d-none");
      return;
    }
    attachPreview.classList.remove("d-none");
    pendingFiles.forEach((item, index) => {
      const wrap = document.createElement("div");
      wrap.className = "tg-attach-preview__item";
      if (item.url) {
        const img = document.createElement("img");
        img.src = item.url;
        img.alt = item.file.name;
        wrap.appendChild(img);
      } else {
        const icon = document.createElement("div");
        icon.className = "tg-attach-preview__file";
        icon.innerHTML = '<i class="bi bi-file-earmark"></i>';
        wrap.appendChild(icon);
      }
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "tg-attach-preview__remove";
      remove.title = "Убрать";
      remove.innerHTML = '<i class="bi bi-x"></i>';
      remove.addEventListener("click", () => {
        const removed = pendingFiles.splice(index, 1)[0];
        if (removed?.url) URL.revokeObjectURL(removed.url);
        renderAttachPreview();
      });
      wrap.appendChild(remove);
      attachPreview.appendChild(wrap);
    });
  }

  function queueFiles(fileList) {
    Array.from(fileList || []).forEach((file, index) => {
      let ready = file;
      if (file.type.startsWith("image/") && (!file.name || file.name === "image.png")) {
        const ext = (file.type.split("/")[1] || "png").replace("jpeg", "jpg");
        ready = new File([file], `screenshot-${Date.now()}-${index}.${ext}`, {
          type: file.type,
          lastModified: file.lastModified || Date.now(),
        });
      }
      const isImage = ready.type.startsWith("image/");
      pendingFiles.push({
        file: ready,
        url: isImage ? URL.createObjectURL(ready) : null,
      });
    });
    renderAttachPreview();
  }

  function handlePaste(e) {
    if (!activeConversationId) return;
    const clipboard = e.clipboardData;
    if (!clipboard) return;

    const files = [];
    if (clipboard.files?.length) {
      Array.from(clipboard.files).forEach((f) => files.push(f));
    } else if (clipboard.items?.length) {
      Array.from(clipboard.items).forEach((item) => {
        if (item.kind === "file") {
          const file = item.getAsFile();
          if (file) files.push(file);
        }
      });
    }

    if (!files.length) return;
    e.preventDefault();
    queueFiles(files);
    messageInput.focus();
  }

  function closeChat() {
    if (!activeConversationId && chatView.classList.contains("d-none")) return;
    saveDraft();
    app.classList.remove("chat-open");
    chatView.classList.add("d-none");
    emptyState.classList.remove("d-none");
    activeConversationId = null;
    activePeer = null;
    messagesContainer.innerHTML = "";
    pinnedMessages = [];
    renderPins([]);
    clearComposerState();
    stopPolling();
    document.querySelectorAll(".tg-list-item.active").forEach((el) => {
      el.classList.remove("active");
    });
  }

  function handleEscape() {
    if (!imageLightbox.classList.contains("d-none")) {
      closeLightbox();
      return;
    }
    if (chatGallery && !chatGallery.classList.contains("d-none")) {
      closeGallery();
      return;
    }
    if (bgPicker && !bgPicker.classList.contains("d-none")) {
      closeBackgroundPicker();
      return;
    }
    if (chatSearchBox && !chatSearchBox.classList.contains("d-none")) {
      closeChatSearch();
      return;
    }
    if (editingMessage) {
      cancelEdit(true);
      return;
    }
    if (replyTarget) {
      clearReplyTarget();
      return;
    }
    if (!cardPicker.classList.contains("d-none")) {
      closeCardPicker();
      return;
    }
    if (pendingFiles.length) {
      clearPendingFiles();
      return;
    }
    if (activeConversationId) {
      closeChat();
    }
  }

  function notifyIncomingMessage(msg, conversationId) {
    if (!notify || !msg || msg.is_mine) return;
    const viewingThis =
      !document.hidden &&
      activeConversationId &&
      String(activeConversationId) === String(conversationId);
    notify.notifyNewMessage({
      title: activePeer?.full_name || "Новое сообщение",
      body: messagePreviewText(msg),
      url: "/messenger/",
      messageId: msg.id,
      conversationId,
      skipSound: viewingThis,
      skipBrowser: viewingThis,
    });
  }

  function openLightbox(url, alt = "") {
    lightboxImage.src = url;
    lightboxImage.alt = alt;
    imageLightbox.classList.remove("d-none");
  }

  function closeLightbox() {
    imageLightbox.classList.add("d-none");
    lightboxImage.src = "";
  }

  function renderConversationItem(conv) {
    const item = document.createElement("div");
    item.className = "tg-list-item";
    item.dataset.conversationId = conv.id;
    if (conv.id === activeConversationId) item.classList.add("active");

    const avatar = document.createElement("div");
    avatar.className = "tg-avatar tg-avatar--sm";
    if (conv.peer.is_online) avatar.classList.add("tg-avatar--online");
    avatar.textContent = conv.peer.initial;

    const body = document.createElement("div");
    body.className = "tg-list-item__body";
    const statusHint = conv.peer.is_online ? "в сети" : formatPresence(conv.peer);
    body.innerHTML = `
      <div class="tg-list-item__top">
        <span class="tg-list-item__name">${escapeHtml(conv.peer.full_name)}</span>
        <span class="tg-list-item__time">${formatTime(conv.last_message_at)}</span>
      </div>
      <div class="tg-list-item__top">
        <span class="tg-list-item__preview ${conv.peer.is_online ? "is-online" : ""}">${escapeHtml(
          conv.last_message_preview || statusHint
        )}</span>
        ${conv.unread_count ? `<span class="tg-badge">${conv.unread_count}</span>` : ""}
      </div>
    `;

    item.appendChild(avatar);
    item.appendChild(body);
    item.addEventListener("click", () => openConversation(conv.id, conv.peer));
    return item;
  }

  function renderUserItem(user) {
    const item = document.createElement("div");
    item.className = "tg-list-item";
    const avatar = document.createElement("div");
    avatar.className = "tg-avatar tg-avatar--sm";
    if (user.is_online) avatar.classList.add("tg-avatar--online");
    avatar.textContent = user.initial;

    const body = document.createElement("div");
    body.className = "tg-list-item__body";
    const meta = [user.position, user.department].filter(Boolean).join(" · ") || user.email;
    body.innerHTML = `
      <div class="tg-list-item__name">${escapeHtml(user.full_name)}</div>
      <div class="tg-list-item__preview ${user.is_online ? "is-online" : ""}">${escapeHtml(
        formatPresence(user)
      )} · ${escapeHtml(meta)}${
        user.is_blocked ? ' <span class="text-danger">(заблокирован)</span>' : ""
      }${!user.is_active ? ' <span class="text-muted">(неактивен)</span>' : ""}</div>
    `;

    item.appendChild(avatar);
    item.appendChild(body);
    item.addEventListener("click", () => startChatWithUser(user.id));
    return item;
  }

  async function loadConversations() {
    if (conversationsRequest) return conversationsRequest;
    conversationsRequest = (async () => {
      const res = await api("/messenger/api/conversations");
      if (!res.ok) return;
      const data = await res.json();
      conversationList.innerHTML = "";
      updateGlobalUnread(data.total_unread);
      if (!data.conversations.length) {
        conversationList.innerHTML =
          '<div class="tg-list-empty">Нет диалогов. Начните переписку во вкладке «Контакты».</div>';
        return;
      }
      data.conversations.forEach((conv) => {
        conversationList.appendChild(renderConversationItem(conv));
      });
    })();
    try {
      return await conversationsRequest;
    } finally {
      conversationsRequest = null;
    }
  }

  async function loadUsers(query = "") {
    const res = await api(`/messenger/api/users?q=${encodeURIComponent(query)}`);
    if (!res.ok) return;
    const data = await res.json();
    userList.innerHTML = "";
    if (!data.users.length) {
      userList.innerHTML = '<div class="tg-list-empty">Сотрудники не найдены</div>';
      return;
    }
    data.users.forEach((user) => userList.appendChild(renderUserItem(user)));
  }

  async function startChatWithUser(peerId) {
    const res = await api(`/messenger/api/conversations/open/${peerId}`, { method: "POST" });
    if (!res.ok) return;
    const conv = await res.json();
    showPanel("chats");
    await openConversation(conv.id, conv.peer);
  }

  async function openConversationFromQuery() {
    const conversationId = new URLSearchParams(location.search).get("c");
    if (!conversationId) return;
    const res = await api("/messenger/api/conversations");
    if (!res.ok) return;
    const data = await res.json();
    const conv = (data.conversations || []).find((item) => item.id === conversationId);
    if (conv) await openConversation(conv.id, conv.peer);
  }

  async function openConversation(conversationId, peer) {
    if (activeConversationId && activeConversationId !== conversationId) {
      if (!editingMessage) saveDraft();
      editingMessage = null;
    }

    activeConversationId = conversationId;
    activePeer = peer;
    lastMessageId = null;
    viewingHistory = false;

    emptyState.classList.add("d-none");
    chatView.classList.remove("d-none");
    app.classList.add("chat-open");

    chatPeerName.textContent = peer.full_name;
    updatePeerStatus(peer);

    document.querySelectorAll(".tg-list-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.conversationId === conversationId);
    });

    messagesContainer.innerHTML = "";
    closeChatTools();
    clearPendingFiles();
    restoreDraft(conversationId);

    await loadMessages(true);
    startPolling();
  }

  function renderMessage(msg) {
    const wrap = document.createElement("div");
    wrap.className = `tg-msg ${msg.is_mine ? "tg-msg--out" : "tg-msg--in"}`;
    wrap.dataset.messageId = msg.id;

    const actions = document.createElement("div");
    actions.className = "tg-msg__actions";
    const replyBtn = document.createElement("button");
    replyBtn.type = "button";
    replyBtn.className = "tg-msg__reply-btn";
    replyBtn.title = "Ответить";
    replyBtn.innerHTML = '<i class="bi bi-reply"></i>';
    replyBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setReplyTarget({
        id: msg.id,
        body: messagePreviewText(msg),
        is_mine: msg.is_mine,
        sender_name: msg.is_mine ? currentUserName : activePeer?.full_name,
      });
    });
    actions.appendChild(replyBtn);
    if (msg.is_mine) {
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "tg-msg__reply-btn";
      editBtn.title = "Изменить";
      editBtn.innerHTML = '<i class="bi bi-pencil"></i>';
      editBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        startEdit(msg);
      });
      actions.appendChild(editBtn);
    }
    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = "tg-msg__reply-btn";
    pinBtn.title = msg.is_pinned ? "Открепить" : "Закрепить";
    pinBtn.innerHTML = `<i class="bi ${msg.is_pinned ? "bi-pin-angle-fill" : "bi-pin-angle"}"></i>`;
    pinBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      togglePin(msg);
    });
    actions.appendChild(pinBtn);
    wrap.appendChild(actions);
    wrap.dataset.rev = messageRev(msg);

    const bubble = document.createElement("div");
    bubble.className = "tg-bubble";

    if (msg.reply_to) {
      const replyBlock = document.createElement("div");
      replyBlock.className = "tg-bubble__reply";
      const author = msg.reply_to.is_mine
        ? currentUserName
        : msg.reply_to.sender_name || activePeer?.full_name || "Собеседник";
      replyBlock.innerHTML = `
        <div>
          <div class="tg-bubble__reply-author">${escapeHtml(author)}</div>
          <div class="tg-bubble__reply-text">${escapeHtml(msg.reply_to.body || "Вложение")}</div>
        </div>
      `;
      replyBlock.addEventListener("click", () => {
        const target = messagesContainer.querySelector(
          `.tg-msg[data-message-id="${msg.reply_to.id}"]`
        );
        if (!target) return;
        target.classList.add("tg-msg--highlight");
        target.scrollIntoView({ behavior: "smooth", block: "center" });
        setTimeout(() => target.classList.remove("tg-msg--highlight"), 1200);
      });
      bubble.appendChild(replyBlock);
    }

    if (msg.card) {
      const card = document.createElement("a");
      card.className = "tg-msg-card";
      card.href = msg.card.url;
      card.target = "_blank";
      card.rel = "noopener";
      card.innerHTML = `
        <div class="tg-msg-card__label"><i class="bi bi-${escapeHtml(msg.card.icon || "link-45deg")}"></i> ${escapeHtml(msg.card.label || "Карточка")}</div>
        <div class="tg-msg-card__title">${escapeHtml(msg.card.title || "")}</div>
        ${msg.card.subtitle ? `<div class="tg-msg-card__sub">${escapeHtml(msg.card.subtitle)}</div>` : ""}
      `;
      bubble.appendChild(card);
    }

    if (msg.has_attachment && msg.file) {
      if (msg.file.is_image) {
        const img = document.createElement("img");
        img.className = "tg-image-preview";
        img.src = msg.file.url;
        img.alt = msg.file.name || "Фото";
        img.loading = "lazy";
        img.addEventListener("click", () => openLightbox(msg.file.url, msg.file.name || "Фото"));
        bubble.appendChild(img);
      } else {
        const link = document.createElement("a");
        link.className = "tg-file-link";
        link.href = `${msg.file.url}?download=1`;
        link.target = "_blank";
        link.innerHTML = `<i class="bi bi-paperclip"></i> ${escapeHtml(msg.file.name)}`;
        bubble.appendChild(link);
      }
      if (msg.body) {
        const text = document.createElement("div");
        text.className = msg.card || msg.has_attachment ? "mt-2" : "";
        text.textContent = msg.body;
        bubble.appendChild(text);
      }
    } else if (msg.body) {
      const text = document.createElement("div");
      text.className = msg.card ? "mt-2" : "";
      text.textContent = msg.body;
      bubble.appendChild(text);
    }

    const meta = document.createElement("div");
    meta.className = "tg-bubble__meta";
    meta.innerHTML = `
      ${msg.is_edited ? '<span class="tg-bubble__edited">изменено</span>' : ""}
      ${msg.is_pinned ? '<span><i class="bi bi-pin-angle-fill"></i></span>' : ""}
      <span>${formatTime(msg.created_at)}</span>
      ${msg.is_mine ? `<span class="tg-bubble__read">${msg.is_read ? "✓✓" : "✓"}</span>` : ""}
    `;
    bubble.appendChild(meta);
    wrap.appendChild(bubble);
    return wrap;
  }

  function closeCardPicker() {
    cardPicker?.classList.add("d-none");
    if (cardPickerSearch) cardPickerSearch.value = "";
    if (cardPickerResults) cardPickerResults.innerHTML = "";
  }

  async function openCardPicker() {
    if (!activeConversationId || !cardPicker) return;
    if (!cardTypes.length) {
      const res = await api("/messenger/api/card-types");
      if (res.ok) {
        const data = await res.json();
        cardTypes = data.types || [];
      }
    }
    if (!cardTypes.length) return;
    if (!activeCardType || !cardTypes.some((item) => item.type === activeCardType)) {
      activeCardType = cardTypes[0].type;
    }
    cardPickerTabs.innerHTML = "";
    cardTypes.forEach((item) => {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = `tg-card-picker__tab${item.type === activeCardType ? " is-active" : ""}`;
      tab.textContent = item.label;
      tab.addEventListener("click", () => {
        activeCardType = item.type;
        openCardPicker();
      });
      cardPickerTabs.appendChild(tab);
    });
    cardPicker.classList.remove("d-none");
    cardPickerSearch.focus();
    loadCardResults();
  }

  async function loadCardResults() {
    if (!activeCardType) return;
    const q = cardPickerSearch.value.trim();
    const res = await api(
      `/messenger/api/cards?type=${encodeURIComponent(activeCardType)}&q=${encodeURIComponent(q)}`
    );
    if (!res.ok) return;
    const data = await res.json();
    cardPickerResults.innerHTML = "";
    if (!data.cards?.length) {
      cardPickerResults.innerHTML = '<div class="tg-list-empty">Ничего не найдено</div>';
      return;
    }
    data.cards.forEach((card) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tg-card-picker__item";
      btn.innerHTML = `
        <div class="tg-card-picker__item-title">${escapeHtml(card.title)}</div>
        ${card.subtitle ? `<div class="tg-card-picker__item-sub">${escapeHtml(card.subtitle)}</div>` : ""}
      `;
      btn.addEventListener("click", () => sendEntityCard(card));
      cardPickerResults.appendChild(btn);
    });
  }

  async function sendEntityCard(card) {
    if (!activeConversationId) return;
    const payload = { type: card.type, id: card.id };
    const body = messageInput.value.trim();
    if (body) payload.body = body;
    if (replyTarget?.id) payload.reply_to_id = replyTarget.id;
    const res = await api(`/messenger/api/conversations/${activeConversationId}/cards`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (!res.ok) return;
    const data = await res.json();
    appendMessage(data.message);
    messageInput.value = "";
    messageInput.style.height = "auto";
    clearReplyTarget();
    closeCardPicker();
    drafts.delete(activeConversationId);
    scrollMessagesToBottom();
    await loadConversations();
  }

  function messageRev(msg) {
    return [msg.body || "", msg.edited_at || "", msg.is_read ? "1" : "0", msg.pinned_at || ""].join("\u001f");
  }

  function appendMessage(msg) {
    if (!msg?.id) return false;
    const existing = messagesContainer.querySelector(`.tg-msg[data-message-id="${msg.id}"]`);
    if (existing) {
      if (existing.dataset.rev !== messageRev(msg)) {
        existing.replaceWith(renderMessage(msg));
      }
      return false;
    }
    messagesContainer.appendChild(renderMessage(msg));
    lastMessageId = msg.id;
    return true;
  }

  async function loadMessages(scrollBottom = false, focusId = null) {
    if (!activeConversationId) return;
    const conversationId = activeConversationId;
    if (messagesAbort) messagesAbort.abort();
    messagesAbort = new AbortController();
    let res;
    const focusQuery = focusId ? `?focus_id=${encodeURIComponent(focusId)}` : "";
    try {
      res = await api(`/messenger/api/conversations/${conversationId}/messages${focusQuery}`, {
        signal: messagesAbort.signal,
      });
    } catch (err) {
      if (err?.name === "AbortError") return;
      throw err;
    }
    if (!res.ok) return;
    const data = await res.json();
    if (conversationId !== activeConversationId) return;

    if (data.conversation?.peer) {
      activePeer = data.conversation.peer;
      updatePeerStatus(activePeer);
    }
    applyChatChrome(data);
    if (focusId) {
      viewingHistory = true;
      messagesContainer.innerHTML = "";
      lastMessageId = null;
    } else if (scrollBottom) {
      viewingHistory = false;
    }

    if (viewingHistory && !focusId) {
      data.messages.forEach((msg) => {
        const existing = messagesContainer.querySelector(`.tg-msg[data-message-id="${msg.id}"]`);
        if (existing && existing.dataset.rev !== messageRev(msg)) {
          existing.replaceWith(renderMessage(msg));
        }
      });
      return;
    }

    const stickToBottom = scrollBottom || isNearBottom(messagesContainer);
    const isInitial = scrollBottom;
    let appended = 0;

    data.messages.forEach((msg) => {
      if (appendMessage(msg)) {
        appended += 1;
        if (!isInitial && !focusId) {
          notifyIncomingMessage(msg, conversationId);
        }
      }
    });

    if (focusId) {
      const target = messagesContainer.querySelector(`.tg-msg[data-message-id="${focusId}"]`);
      if (target) {
        target.classList.add("tg-msg--highlight");
        target.scrollIntoView({ behavior: "smooth", block: "center" });
        setTimeout(() => target.classList.remove("tg-msg--highlight"), 1400);
      }
    } else if (scrollBottom || isInitial || (appended && stickToBottom)) {
      scrollMessagesToBottom();
    }

    if (isInitial || appended) {
      await loadConversations();
    }
  }

  async function sendMessage() {
    if (editingMessage) {
      await saveEdit();
      return;
    }
    const body = messageInput.value.trim();
    const hasFiles = pendingFiles.length > 0;
    if (sending || (!body && !hasFiles) || !activeConversationId) return;

    sending = true;
    sendBtn.disabled = true;
    const conversationId = activeConversationId;
    const replyId = replyTarget?.id || null;

    try {
      if (hasFiles) {
        const files = pendingFiles.slice();
        clearPendingFiles();
        let replyUsed = false;
        for (const item of files) {
          await sendFile(item.file, replyUsed ? null : replyId);
          replyUsed = true;
        }
        if (body) {
          await postTextMessage(body, replyUsed ? null : replyId);
        }
      } else {
        await postTextMessage(body, replyId);
      }
      await loadConversations();

      if (conversationId === activeConversationId) {
        messageInput.value = "";
        messageInput.style.height = "auto";
        clearReplyTarget();
        drafts.delete(conversationId);
        if (viewingHistory) {
          viewingHistory = false;
          messagesContainer.innerHTML = "";
          lastMessageId = null;
          await loadMessages(true);
        } else {
          scrollMessagesToBottom();
        }
      }
    } finally {
      sending = false;
      sendBtn.disabled = false;
    }
  }

  async function postTextMessage(body, replyId) {
    const payload = { body };
    if (replyId) payload.reply_to_id = replyId;
    const res = await api(`/messenger/api/conversations/${activeConversationId}/messages`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (!res.ok) return;
    const data = await res.json();
    appendMessage(data.message);
  }

  async function sendFile(file, replyId = null) {
    if (!file || !activeConversationId) return;
    const form = new FormData();
    form.append("file", file);
    if (replyId) form.append("reply_to_id", replyId);
    const res = await api(`/messenger/api/conversations/${activeConversationId}/attachments`, {
      method: "POST",
      body: form,
    });
    if (!res.ok) return;
    const data = await res.json();
    appendMessage(data.message);
  }

  function appendSearchSection(title) {
    const heading = document.createElement("div");
    heading.className = "tg-search-section";
    heading.textContent = title;
    searchResults.appendChild(heading);
  }

  async function searchMessages(query) {
    if (query.length < 2) {
      showPanel(document.querySelector(".tg-tab.active")?.dataset.tab || "chats");
      return;
    }
    showPanel("search");
    const res = await api(`/messenger/api/search?q=${encodeURIComponent(query)}`);
    if (!res.ok) return;
    const data = await res.json();
    searchResults.innerHTML = "";

    const conversations = data.conversations || [];
    const users = data.users || [];
    const messages = data.messages || data.results || [];

    if (!conversations.length && !users.length && !messages.length) {
      searchResults.innerHTML = '<div class="tg-list-empty">Ничего не найдено</div>';
      return;
    }

    if (conversations.length) {
      appendSearchSection("Чаты");
      conversations.forEach((conv) => searchResults.appendChild(renderConversationItem(conv)));
    }

    if (messages.length) {
      appendSearchSection("Сообщения");
      messages.forEach((item) => {
        const row = document.createElement("div");
        row.className = "tg-search-result";
        const preview =
          item.message.body || item.message.card?.title || item.message.file?.name || "";
        row.innerHTML = `
          <div class="tg-search-result__top">
            <div class="tg-search-result__peer">${escapeHtml(item.peer.full_name)}</div>
            <div class="tg-search-result__time">${escapeHtml(formatTime(item.message.created_at))}</div>
          </div>
          <div class="tg-search-result__text">${escapeHtml(preview)}</div>
        `;
        row.addEventListener("click", () => openConversation(item.conversation_id, item.peer));
        searchResults.appendChild(row);
      });
    }

    if (users.length) {
      appendSearchSection("Сотрудники");
      users.forEach((user) => searchResults.appendChild(renderUserItem(user)));
    }
  }

  function closeChatTools() {
    closeChatSearch();
    closeGallery();
    closeBackgroundPicker();
    pinList?.classList.add("d-none");
  }

  function applyBackground(id) {
    selectedBackground = backgroundPresets.some((item) => item.id === id) ? id : "default";
    messagesContainer.dataset.bg = selectedBackground;
  }

  function applyChatChrome(data) {
    if (data?.background) applyBackground(data.background);
    if (Array.isArray(data?.pinned)) renderPins(data.pinned);
  }

  function renderPins(pins) {
    pinnedMessages = pins || [];
    if (!pinnedMessages.length) {
      pinBar?.classList.add("d-none");
      pinList?.classList.add("d-none");
      pinIndex = 0;
      return;
    }
    if (pinIndex >= pinnedMessages.length) pinIndex = 0;
    const current = pinnedMessages[pinIndex];
    const extra = pinnedMessages.length > 1 ? ` · ${pinIndex + 1}/${pinnedMessages.length}` : "";
    if (pinBarText) pinBarText.textContent = `${messagePreviewText(current)}${extra}`;
    pinBar?.classList.remove("d-none");
    if (!pinList) return;
    pinList.innerHTML = "";
    if (pinnedMessages.length < 2) {
      pinList.classList.add("d-none");
      return;
    }
    pinnedMessages.forEach((msg) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tg-pinlist__item";
      btn.textContent = messagePreviewText(msg);
      btn.addEventListener("click", () => {
        pinList.classList.add("d-none");
        loadMessages(false, msg.id);
      });
      pinList.appendChild(btn);
    });
  }

  async function togglePin(msg) {
    if (!msg?.id) return;
    const action = msg.is_pinned ? "unpin" : "pin";
    const res = await api(`/messenger/api/messages/${msg.id}/${action}`, { method: "POST" });
    if (!res.ok) return;
    const data = await res.json();
    appendMessage(data.message);
    renderPins(data.pinned || []);
  }

  async function saveEdit() {
    if (!editingMessage || sending) return;
    const body = messageInput.value.trim();
    sending = true;
    sendBtn.disabled = true;
    try {
      const res = await api(`/messenger/api/messages/${editingMessage.id}`, {
        method: "PATCH",
        body: JSON.stringify({ body }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        window.alert(err.error || "Не удалось изменить сообщение");
        return;
      }
      const data = await res.json();
      appendMessage(data.message);
      editingMessage = null;
      restoreDraft(activeConversationId);
      await loadConversations();
    } finally {
      sending = false;
      sendBtn.disabled = false;
    }
  }

  function closeChatSearch() {
    chatSearchBox?.classList.add("d-none");
    chatSearchBtn?.classList.remove("is-active");
    if (chatSearchResults) chatSearchResults.innerHTML = "";
  }

  function openChatSearch() {
    if (!activeConversationId) return;
    closeGallery();
    closeBackgroundPicker();
    chatSearchBox?.classList.remove("d-none");
    chatSearchBtn?.classList.add("is-active");
    chatSearchInput?.focus();
  }

  async function runChatSearch() {
    const q = chatSearchInput?.value.trim() || "";
    if (!chatSearchResults) return;
    if (q.length < 2 || !activeConversationId) {
      chatSearchResults.innerHTML = "";
      return;
    }
    const res = await api(
      `/messenger/api/conversations/${activeConversationId}/search?q=${encodeURIComponent(q)}`
    );
    if (!res.ok) return;
    const data = await res.json();
    chatSearchResults.innerHTML = "";
    if (!data.results?.length) {
      chatSearchResults.innerHTML = '<div class="tg-list-empty">В этом чате ничего не найдено</div>';
      return;
    }
    data.results.forEach((msg) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "tg-chat-search__hit";
      btn.innerHTML = `<span>${escapeHtml(messagePreviewText(msg))}</span><small>${escapeHtml(formatTime(msg.created_at))}</small>`;
      btn.addEventListener("click", () => {
        closeChatSearch();
        loadMessages(false, msg.id);
      });
      chatSearchResults.appendChild(btn);
    });
  }

  function closeGallery() {
    chatGallery?.classList.add("d-none");
    chatGalleryBtn?.classList.remove("is-active");
  }

  async function openGallery() {
    if (!activeConversationId || !chatGallery) return;
    closeChatSearch();
    closeBackgroundPicker();
    chatGallery.classList.remove("d-none");
    chatGalleryBtn?.classList.add("is-active");
    const res = await api(`/messenger/api/conversations/${activeConversationId}/media`);
    if (!res.ok) return;
    const data = await res.json();
    galleryPhotos.innerHTML = "";
    galleryFiles.innerHTML = "";
    (data.photos || []).forEach((msg) => {
      const img = document.createElement("img");
      img.src = msg.file.url;
      img.alt = msg.file.name || "Фото";
      img.addEventListener("click", () => openLightbox(msg.file.url, msg.file.name || "Фото"));
      galleryPhotos.appendChild(img);
    });
    (data.files || []).forEach((msg) => {
      const link = document.createElement("a");
      link.className = "tg-gallery__file";
      link.href = `${msg.file.url}?download=1`;
      link.target = "_blank";
      link.innerHTML = `<i class="bi bi-paperclip"></i> ${escapeHtml(msg.file.name || "Файл")}`;
      galleryFiles.appendChild(link);
    });
    if (!data.photos?.length) {
      galleryPhotos.innerHTML = '<div class="tg-list-empty">Фотографий пока нет</div>';
    }
    if (!data.files?.length) {
      galleryFiles.innerHTML = '<div class="tg-list-empty">Файлов пока нет</div>';
    }
  }

  function closeBackgroundPicker() {
    bgPicker?.classList.add("d-none");
    chatBgBtn?.classList.remove("is-active");
  }

  function renderBackgroundPicker() {
    if (!bgPickerGrid) return;
    bgPickerGrid.innerHTML = "";
    backgroundPresets.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `tg-bg-swatch${item.id === selectedBackground ? " is-active" : ""}`;
      btn.dataset.bg = item.id;
      btn.textContent = item.label;
      btn.style.background = backgroundPreview(item.id);
      if (item.id === "night") btn.style.color = "#f4f7fb";
      btn.addEventListener("click", () => saveBackground(item.id, "chat"));
      bgPickerGrid.appendChild(btn);
    });
  }

  function backgroundPreview(id) {
    const map = {
      default: "var(--tg-chat-bg)",
      dots: "#e7eef6",
      grid: "#eef2f6",
      paper: "#f4efe4",
      mint: "#e5f6ee",
      sky: "#e3f1fb",
      sand: "#f8ead3",
      night: "#1c2430",
    };
    return map[id] || "var(--tg-chat-bg)";
  }

  function openBackgroundPicker() {
    if (!activeConversationId) return;
    closeChatSearch();
    closeGallery();
    renderBackgroundPicker();
    bgPicker?.classList.remove("d-none");
    chatBgBtn?.classList.add("is-active");
  }

  async function saveBackground(id, scope) {
    if (!activeConversationId) return;
    applyBackground(id);
    renderBackgroundPicker();
    await api(`/messenger/api/conversations/${activeConversationId}/background`, {
      method: "PUT",
      body: JSON.stringify({ background: id, scope }),
    });
  }

  async function heartbeat() {
    await api("/messenger/api/heartbeat", {
      method: "POST",
      body: JSON.stringify({ client_id: window.OporaMessengerClientId?.() || "" }),
    });
  }

  async function updateGlobalUnread(count, preview = null) {
    let total = count;
    let previewData = preview;
    if (total === undefined) {
      if (unreadRequest) return unreadRequest;
      unreadRequest = (async () => {
      const headers = {};
      if (unreadEtag) headers["If-None-Match"] = unreadEtag;
      const res = await api("/messenger/api/unread-count", { headers });
      if (res.status === 304) return;
      if (res.ok) {
        unreadEtag = res.headers.get("ETag") || unreadEtag;
        const data = await res.json();
        total = data.total;
        previewData = data.preview || null;
      }
      })();
      try {
        await unreadRequest;
      } finally {
        unreadRequest = null;
      }
    }
    if (typeof total === "number") {
      if (
        knownUnreadTotal !== null &&
        total > knownUnreadTotal &&
        notify
      ) {
        notify.onUnreadIncrease(total, previewData, {
          activeConversationId,
        });
      }
      knownUnreadTotal = total;
    }
    const badge = document.getElementById("messengerUnreadBadge");
    const dot = document.getElementById("topbarMessengerDot");
    if (badge) {
      if (total > 0) {
        badge.textContent = total > 99 ? "99+" : String(total);
        badge.classList.remove("d-none");
      } else {
        badge.classList.add("d-none");
      }
    }
    dot?.classList.toggle("d-none", !(total > 0));
  }

  function startPolling() {
    clearInterval(pollTimer);
    const tick = () => {
      if (document.hidden) return;
      loadMessages(false);
    };
    pollTimer = setInterval(tick, pollIntervalMs);
  }

  function stopPolling() {
    clearInterval(pollTimer);
    pollTimer = null;
  }

  function startUnreadPolling() {
    clearInterval(unreadPollTimer);
    const tick = () => {
      updateGlobalUnread();
    };
    unreadPollTimer = setInterval(tick, unreadIntervalMs);
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && activeConversationId) {
      loadMessages(false);
    }
  });

  document.querySelectorAll(".tg-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      globalSearch.value = "";
      showPanel(tab.dataset.tab);
      if (tab.dataset.tab === "users") loadUsers();
      if (tab.dataset.tab === "chats") loadConversations();
    });
  });

  globalSearch.addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = globalSearch.value.trim();
    searchTimer = setTimeout(() => {
      if (q) {
        searchMessages(q);
      } else {
        showPanel(document.querySelector(".tg-tab.active")?.dataset.tab || "chats");
      }
    }, 300);
  });

  sendBtn.addEventListener("click", sendMessage);
  messageInput.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey) return;
    if (e.repeat || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    sendMessage();
  });
  messageInput.addEventListener("paste", handlePaste);
  app.addEventListener("paste", (e) => {
    if (e.target === messageInput) return;
    handlePaste(e);
  });
  messageInput.addEventListener("input", () => {
    messageInput.style.height = "auto";
    messageInput.style.height = `${Math.min(messageInput.scrollHeight, 120)}px`;
    if (activeConversationId) {
      drafts.set(activeConversationId, {
        text: messageInput.value,
        reply: replyTarget,
      });
    }
  });

  fileInput.addEventListener("change", () => {
    if (fileInput.files?.length) {
      queueFiles(fileInput.files);
      fileInput.value = "";
    }
  });

  // Drag & drop файлов в окно чата
  ["dragenter", "dragover"].forEach((evtName) => {
    chatView.addEventListener(evtName, (e) => {
      if (!activeConversationId) return;
      e.preventDefault();
      e.stopPropagation();
    });
  });
  chatView.addEventListener("drop", (e) => {
    if (!activeConversationId) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer?.files?.length) {
      queueFiles(e.dataTransfer.files);
    }
  });

  replyBarClose?.addEventListener("click", () => {
    if (editingMessage) cancelEdit(true);
    else clearReplyTarget();
  });
  chatSearchBtn?.addEventListener("click", () => {
    if (chatSearchBox?.classList.contains("d-none")) openChatSearch();
    else closeChatSearch();
  });
  chatSearchClose?.addEventListener("click", closeChatSearch);
  chatSearchInput?.addEventListener("input", () => {
    clearTimeout(chatSearchTimer);
    chatSearchTimer = setTimeout(runChatSearch, 250);
  });
  chatGalleryBtn?.addEventListener("click", () => {
    if (chatGallery?.classList.contains("d-none")) openGallery();
    else closeGallery();
  });
  galleryClose?.addEventListener("click", closeGallery);
  document.querySelectorAll("[data-gallery-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll("[data-gallery-tab]").forEach((item) => {
        item.classList.toggle("is-active", item === tab);
      });
      const photos = tab.dataset.galleryTab === "photos";
      galleryPhotos?.classList.toggle("d-none", !photos);
      galleryFiles?.classList.toggle("d-none", photos);
    });
  });
  chatBgBtn?.addEventListener("click", () => {
    if (bgPicker?.classList.contains("d-none")) openBackgroundPicker();
    else closeBackgroundPicker();
  });
  bgPickerClose?.addEventListener("click", closeBackgroundPicker);
  bgApplyAll?.addEventListener("click", () => saveBackground(selectedBackground, "all"));
  pinBarMain?.addEventListener("click", () => {
    if (pinnedMessages.length > 1) {
      pinList?.classList.toggle("d-none");
      return;
    }
    const current = pinnedMessages[pinIndex];
    if (current) loadMessages(false, current.id);
  });
  pinBarUnpin?.addEventListener("click", () => {
    const current = pinnedMessages[pinIndex];
    if (current) togglePin({ ...current, is_pinned: true });
  });
  cardAttachBtn?.addEventListener("click", openCardPicker);
  cardPickerClose?.addEventListener("click", closeCardPicker);
  cardPickerSearch?.addEventListener("input", () => {
    clearTimeout(cardSearchTimer);
    cardSearchTimer = setTimeout(loadCardResults, 250);
  });
  lightboxClose?.addEventListener("click", closeLightbox);
  imageLightbox?.addEventListener("click", (e) => {
    if (e.target === imageLightbox) closeLightbox();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      handleEscape();
    }
  });

  chatBackBtn?.addEventListener("click", closeChat);

  document.addEventListener(
    "pointerdown",
    () => {
      notify?.unlockAudio?.();
      notify?.requestPermission?.();
    },
    { once: true }
  );

  heartbeat();
  setInterval(() => {
    if (activePeer) updatePeerStatus(activePeer);
  }, 30000);
  loadConversations().then(openConversationFromQuery);
  startUnreadPolling();

  window.addEventListener("beforeunload", () => {
    clearInterval(pollTimer);
    clearInterval(heartbeatTimer);
    clearInterval(unreadPollTimer);
  });
})();
