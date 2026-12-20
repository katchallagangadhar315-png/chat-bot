/* Main Chat Application Controller */

import {
  API_BASE_URL,
  apiRequest,
  clearAuthSession,
  getToken,
  initTheme,
  showToast,
  streamChatRequest,
  toggleTheme,
} from "./api.js";
import {
  buildGeneratedImageCard,
  buildGeneratingImageSkeleton,
  createImageController,
  loadAuthenticatedImage,
  openLightbox,
} from "./image.js";
import { bindCopyCodeButtons, escapeHtml, renderMarkdown } from "./markdown.js";
import { createVoiceInputController, toggleSpeakText } from "./voice.js";

initTheme();

if (!getToken()) {
  window.location.href = "/login.html";
}

// DOM Elements
const sidebar = document.getElementById("sidebar");
const sidebarOverlay = document.getElementById("sidebarOverlay");
const toggleSidebarBtn = document.getElementById("toggleSidebarBtn");
const closeSidebarBtn = document.getElementById("closeSidebarBtn");
const newChatBtn = document.getElementById("newChatBtn");
const convSearchInput = document.getElementById("convSearchInput");
const convList = document.getElementById("convList");
const userNameLabel = document.getElementById("userNameLabel");
const userRoleLabel = document.getElementById("userRoleLabel");
const logoutBtn = document.getElementById("logoutBtn");
const adminLink = document.getElementById("adminLink");
const openKbBtn = document.getElementById("openKbBtn");
const activeChatTitle = document.getElementById("activeChatTitle");
const guestQuotaPill = document.getElementById("guestQuotaPill");
const exportTxtBtn = document.getElementById("exportTxtBtn");
const exportPdfBtn = document.getElementById("exportPdfBtn");
const themeBtn = document.getElementById("themeBtn");
const chatScroll = document.getElementById("chatScroll");
const chatColumn = document.getElementById("chatColumn");
const jumpLatestBtn = document.getElementById("jumpLatestBtn");
const chatForm = document.getElementById("chatForm");
const messageInput = document.getElementById("messageInput");
const charCounter = document.getElementById("charCounter");
const useRagToggle = document.getElementById("useRagToggle");
const micBtn = document.getElementById("micBtn");
const attachImageBtn = document.getElementById("attachImageBtn");
const imageFileInput = document.getElementById("imageFileInput");
const imagePreviewStrip = document.getElementById("imagePreviewStrip");
const mainAreaEl = document.querySelector(".main-area");
const sendBtn = document.getElementById("sendBtn");
const stopBtn = document.getElementById("stopBtn");

// KB Modal Elements
const kbModal = document.getElementById("kbModal");
const closeKbBtn = document.getElementById("closeKbBtn");
const uploadForm = document.getElementById("uploadForm");
const fileInput = document.getElementById("fileInput");
const uploadSubmitBtn = document.getElementById("uploadSubmitBtn");
const docList = document.getElementById("docList");

const STARTER_PROMPTS = [
  "Explain how photosynthesis works in simple terms.",
  "Help me write a clean REST API pagination pattern in Python.",
  "Brainstorm 5 creative weekend hobby ideas or draft a polite email.",
  "Suggest practical daily habits for better sleep, energy, and focus.",
];

const state = {
  user: null,
  botName: "Chat-Gpt",
  botScope: "coding, general knowledge, lifestyle, wellness, creative writing, brainstorming, math, productivity, and uploaded documents",
  maxImageMb: 10,
  conversations: [],
  activeConversationId: null,
  messages: [],
  isStreaming: false,
  abortController: null,
};

const imageController = createImageController({
  textareaEl: messageInput,
  dropZoneEl: mainAreaEl,
  attachBtn: attachImageBtn,
  fileInputEl: imageFileInput,
  previewStripEl: imagePreviewStrip,
  getMaxImageMb: () => state.maxImageMb,
});

function updateThemeIcon() {
  themeBtn.textContent = document.documentElement.getAttribute("data-theme") === "dark" ? "☀️" : "🌙";
}
updateThemeIcon();

themeBtn.addEventListener("click", () => {
  toggleTheme();
  updateThemeIcon();
});

// Sidebar mobile/desktop toggle
function toggleSidebar(forceClose = false) {
  const isMobile = window.innerWidth <= 820;
  if (isMobile) {
    const open = forceClose ? false : !sidebar.classList.contains("mobile-open");
    sidebar.classList.toggle("mobile-open", open);
    sidebarOverlay.classList.toggle("active", open);
  } else {
    sidebar.classList.toggle("collapsed", forceClose ? true : !sidebar.classList.contains("collapsed"));
  }
}

toggleSidebarBtn.addEventListener("click", () => toggleSidebar(false));
closeSidebarBtn.addEventListener("click", () => toggleSidebar(true));
sidebarOverlay.addEventListener("click", () => toggleSidebar(true));

// Auto-scroll & Jump to Latest
function isNearBottom() {
  return chatScroll.scrollHeight - chatScroll.scrollTop - chatScroll.clientHeight < 100;
}

function scrollToBottom(force = false) {
  if (force || isNearBottom()) {
    chatScroll.scrollTop = chatScroll.scrollHeight;
    jumpLatestBtn.classList.add("hidden");
  }
}

chatScroll.addEventListener("scroll", () => {
  jumpLatestBtn.classList.toggle("hidden", isNearBottom() || state.messages.length === 0);
});

jumpLatestBtn.addEventListener("click", () => scrollToBottom(true));

// Voice input
createVoiceInputController({
  button: micBtn,
  textarea: messageInput,
  onTranscript: () => updateCharCounter(),
});

function updateCharCounter() {
  charCounter.textContent = `${messageInput.value.length} / 8000`;
  messageInput.style.height = "auto";
  messageInput.style.height = `${Math.min(messageInput.scrollHeight, 180)}px`;
}

messageInput.addEventListener("input", updateCharCounter);
messageInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    chatForm.requestSubmit();
  }
});

logoutBtn.addEventListener("click", () => {
  clearAuthSession();
  window.location.href = "/login.html";
});

function updateGuestPill() {
  if (!state.user || state.user.role !== "guest") {
    guestQuotaPill.classList.add("hidden");
    return;
  }
  const limit = state.user.guest_message_limit || 5;
  const remaining = Math.max(0, limit - (state.user.guest_message_count || 0));
  guestQuotaPill.textContent = `Guest: ${remaining} left`;
  guestQuotaPill.classList.remove("hidden");
}

function setExportButtonsVisible(visible) {
  exportTxtBtn.classList.toggle("hidden", !visible);
  exportPdfBtn.classList.toggle("hidden", !visible);
}

async function downloadExport(format) {
  if (!state.activeConversationId) return;
  try {
    const res = await fetch(`${API_BASE_URL}/api/conversations/${state.activeConversationId}/export?format=${format}`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    });
    if (!res.ok) throw new Error("Export failed.");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `conversation-${state.activeConversationId}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  } catch (err) {
    showToast(err.message || "Could not export conversation.", "error");
  }
}

exportTxtBtn.addEventListener("click", () => downloadExport("txt"));
exportPdfBtn.addEventListener("click", () => downloadExport("pdf"));

// Render Conversations Sidebar
function renderConversationSkeletons() {
  convList.innerHTML = '<div class="skeleton"></div><div class="skeleton"></div><div class="skeleton"></div>';
}

function getConversationDateGroup(conv) {
  if (conv.is_pinned) return "Pinned";
  const dt = new Date(conv.updated_at || conv.created_at);
  if (Number.isNaN(dt.getTime())) return "Older";
  const now = new Date();
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const startOfItemDay = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate());
  const diffDays = Math.round((startOfToday - startOfItemDay) / 86400000);
  if (diffDays <= 0) return "Today";
  if (diffDays === 1) return "Yesterday";
  if (diffDays <= 7) return "Previous 7 Days";
  return "Older";
}

function renderConversations() {
  if (!state.conversations.length) {
    convList.innerHTML =
      '<div style="padding:12px; font-size:0.84rem; color:var(--text-muted); text-align:center;">No conversations yet.</div>';
    return;
  }
  convList.innerHTML = "";
  const groupOrder = ["Pinned", "Today", "Yesterday", "Previous 7 Days", "Older"];
  const grouped = new Map(groupOrder.map((g) => [g, []]));
  state.conversations.forEach((conv) => {
    const label = getConversationDateGroup(conv);
    grouped.get(label).push(conv);
  });

  groupOrder.forEach((groupLabel) => {
    const items = grouped.get(groupLabel);
    if (!items || !items.length) return;

    const header = document.createElement("div");
    header.className = "conv-group-label";
    header.textContent = groupLabel;
    convList.appendChild(header);

    items.forEach((conv) => {
      const item = document.createElement("div");
      item.className = `conv-item ${conv.id === state.activeConversationId ? "active" : ""}`;
      item.setAttribute("role", "button");
      item.setAttribute("tabindex", "0");

      const titleSpan = document.createElement("span");
      titleSpan.className = "conv-title";
      titleSpan.textContent = `${conv.is_pinned ? "📌 " : ""}${conv.title}`;
      item.appendChild(titleSpan);

      const actions = document.createElement("div");
      actions.className = "conv-item-actions";

      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.className = `conv-action-btn ${conv.is_pinned ? "pinned" : ""}`;
      pinBtn.title = conv.is_pinned ? "Unpin" : "Pin";
      pinBtn.setAttribute("aria-label", pinBtn.title);
      pinBtn.textContent = "📌";
      pinBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        togglePinConversation(conv);
      });

      const renameBtn = document.createElement("button");
      renameBtn.type = "button";
      renameBtn.className = "conv-action-btn";
      renameBtn.title = "Rename";
      renameBtn.setAttribute("aria-label", "Rename conversation");
      renameBtn.textContent = "✎";
      renameBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        renameConversation(conv);
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "conv-action-btn";
      delBtn.title = "Delete";
      delBtn.setAttribute("aria-label", "Delete conversation");
      delBtn.textContent = "🗑";
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteConversation(conv);
      });

      actions.append(pinBtn, renameBtn, delBtn);
      item.appendChild(actions);

      item.addEventListener("click", () => selectConversation(conv.id));
      item.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          selectConversation(conv.id);
        }
      });

      convList.appendChild(item);
    });
  });
}

async function loadConversations(searchQuery = "") {
  renderConversationSkeletons();
  try {
    const qs = searchQuery ? `?q=${encodeURIComponent(searchQuery)}` : "";
    state.conversations = await apiRequest(`/api/conversations${qs}`);
    renderConversations();
  } catch (err) {
    convList.innerHTML = "";
    showToast(err.message, "error");
  }
}

let searchTimer = null;
convSearchInput.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadConversations(convSearchInput.value.trim()), 250);
});

async function selectConversation(conversationId) {
  if (state.isStreaming) return;
  try {
    chatColumn.innerHTML = '<div class="skeleton" style="height:64px;"></div><div class="skeleton" style="height:96px;"></div>';
    const detail = await apiRequest(`/api/conversations/${conversationId}`);
    state.activeConversationId = detail.id;
    state.messages = detail.messages || [];
    activeChatTitle.textContent = detail.title;
    setExportButtonsVisible(state.messages.length > 0);
    renderConversations();
    renderMessages();
    scrollToBottom(true);
    if (window.innerWidth <= 820) toggleSidebar(true);
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function togglePinConversation(conv) {
  try {
    await apiRequest(`/api/conversations/${conv.id}`, {
      method: "PATCH",
      body: JSON.stringify({ is_pinned: !conv.is_pinned }),
    });
    await loadConversations(convSearchInput.value.trim());
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function renameConversation(conv) {
  const newTitle = window.prompt("Rename conversation:", conv.title);
  if (!newTitle || !newTitle.trim() || newTitle.trim() === conv.title) return;
  try {
    const updated = await apiRequest(`/api/conversations/${conv.id}`, {
      method: "PATCH",
      body: JSON.stringify({ title: newTitle.trim() }),
    });
    if (state.activeConversationId === conv.id) {
      activeChatTitle.textContent = updated.title;
    }
    await loadConversations(convSearchInput.value.trim());
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function deleteConversation(conv) {
  if (!window.confirm(`Delete "${conv.title}"?`)) return;
  try {
    await apiRequest(`/api/conversations/${conv.id}`, { method: "DELETE" });
    if (state.activeConversationId === conv.id) {
      startNewChat();
    }
    await loadConversations(convSearchInput.value.trim());
    showToast("Conversation deleted.", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function startNewChat() {
  if (state.isStreaming) return;
  state.activeConversationId = null;
  state.messages = [];
  activeChatTitle.textContent = "New Chat";
  setExportButtonsVisible(false);
  renderConversations();
  renderMessages();
  messageInput.focus();
  if (window.innerWidth <= 820) toggleSidebar(true);
}

newChatBtn.addEventListener("click", startNewChat);

// Render Chat Messages or Empty State
function renderEmptyState() {
  const cards = STARTER_PROMPTS.map(
    (prompt) =>
      `<button type="button" class="starter-card" data-prompt="${escapeHtml(prompt)}">${escapeHtml(prompt)}</button>`
  ).join("");

  chatColumn.innerHTML = `
    <div class="empty-state">
      <img src="/assets/logo.svg" alt="${escapeHtml(state.botName)}" />
      <h1>How can ${escapeHtml(state.botName)} help today?</h1>
      <p>Ask anything across ${escapeHtml(state.botScope)}. Upload documents to your Knowledge Base for cited answers.</p>
      <div class="starter-grid">${cards}</div>
    </div>
  `;

  chatColumn.querySelectorAll(".starter-card").forEach((card) => {
    card.addEventListener("click", () => {
      messageInput.value = card.dataset.prompt;
      updateCharCounter();
      chatForm.requestSubmit();
    });
  });
}

function createMessageElement(msg, index) {
  const row = document.createElement("article");
  row.className = `msg-row ${msg.role}`;
  if (msg.id) row.dataset.msgId = String(msg.id);

  const wrap = document.createElement("div");
  wrap.className = "msg-bubble-wrap";

  const avatar = document.createElement("div");
  avatar.className = "msg-avatar";
  avatar.textContent = msg.role === "user" ? "You" : "AI";

  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";

  if (msg.role === "user") {
    const attachments = msg.attachments || [];
    if (attachments.length) {
      const grid = document.createElement("div");
      grid.className = "msg-attachments";
      attachments.forEach((att) => {
        const img = document.createElement("img");
        img.className = "msg-attachment-thumb";
        img.alt = att.filename || "Attached image";
        img.title = "Click to view full size";
        loadAuthenticatedImage(att.url, img);
        img.addEventListener("click", () => openLightbox(att.url, att.filename || "Attached Image"));
        grid.appendChild(img);
      });
      bubble.appendChild(grid);
    }
    if (msg.content) {
      const textEl = document.createElement("div");
      textEl.className = "msg-user-text";
      textEl.textContent = msg.content;
      bubble.appendChild(textEl);
    }
  } else {
    bubble.classList.add("markdown-body");
    if (msg.isStreaming) {
      bubble.classList.add("streaming-cursor");
    }
    if (msg.isGeneratingImage) {
      bubble.appendChild(buildGeneratingImageSkeleton());
    } else if (msg.image_url) {
      const canRegen = index === state.messages.length - 1 && !state.isStreaming;
      bubble.appendChild(
        buildGeneratedImageCard({
          imageUrl: msg.image_url,
          imagePrompt: msg.image_prompt,
          imageProvider: msg.image_provider,
          caption: msg.content,
          onRegenerate: canRegen ? () => regenerateLastReply() : null,
        })
      );
    } else if (msg.isLoading && !msg.content) {
      bubble.innerHTML = '<div class="typing-indicator" aria-label="Assistant is typing"><span></span><span></span><span></span></div>';
    } else {
      bubble.innerHTML = renderMarkdown(msg.content);
      bindCopyCodeButtons(bubble);
    }

    if (msg.citations && msg.citations.length) {
      const citBox = document.createElement("div");
      citBox.className = "citations-box";
      citBox.innerHTML = `<span class="citations-label">Sources cited:</span>`;
      msg.citations.forEach((cit) => {
        const chip = document.createElement("div");
        chip.className = "citation-chip";
        chip.innerHTML = `<strong>${escapeHtml(cit.filename)}</strong> — ${escapeHtml(cit.snippet)}`;
        citBox.appendChild(chip);
      });
      bubble.appendChild(citBox);
    }
  }

  wrap.append(avatar, bubble);
  row.appendChild(wrap);

  // Message actions (skip while actively empty-loading or generating image)
  if (!msg.isLoading && !msg.isGeneratingImage) {
    const actions = document.createElement("div");
    actions.className = "msg-actions";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "msg-action-btn";
    copyBtn.textContent = "Copy";
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(msg.content);
        showToast("Copied to clipboard.", "success", 1800);
      } catch {
        showToast("Clipboard permission denied.", "error");
      }
    });
    actions.appendChild(copyBtn);

    if (msg.role === "assistant") {
      const listenBtn = document.createElement("button");
      listenBtn.type = "button";
      listenBtn.className = "msg-action-btn";
      listenBtn.textContent = "Listen";
      listenBtn.addEventListener("click", () => toggleSpeakText(msg.content, listenBtn));
      actions.appendChild(listenBtn);

      if (msg.id) {
        const upBtn = document.createElement("button");
        upBtn.type = "button";
        upBtn.className = `msg-action-btn ${msg.feedback_rating === 1 ? "active-up" : ""}`;
        upBtn.setAttribute("aria-label", "Thumbs up");
        upBtn.textContent = "👍";

        const downBtn = document.createElement("button");
        downBtn.type = "button";
        downBtn.className = `msg-action-btn ${msg.feedback_rating === -1 ? "active-down" : ""}`;
        downBtn.setAttribute("aria-label", "Thumbs down");
        downBtn.textContent = "👎";

        const submitRating = async (rating) => {
          try {
            await apiRequest("/api/feedback", {
              method: "POST",
              body: JSON.stringify({ message_id: msg.id, rating }),
            });
            msg.feedback_rating = rating;
            upBtn.classList.toggle("active-up", rating === 1);
            downBtn.classList.toggle("active-down", rating === -1);
            showToast("Feedback saved. Thank you!", "success", 1800);
          } catch (err) {
            showToast(err.message, "error");
          }
        };

        upBtn.addEventListener("click", () => submitRating(1));
        downBtn.addEventListener("click", () => submitRating(-1));
        actions.append(upBtn, downBtn);
      }

      if (index === state.messages.length - 1 && !state.isStreaming) {
        const regenBtn = document.createElement("button");
        regenBtn.type = "button";
        regenBtn.className = "msg-action-btn";
        regenBtn.textContent = "↻ Regenerate";
        regenBtn.addEventListener("click", () => regenerateLastReply());
        actions.appendChild(regenBtn);
      }
    }

    // Edit last user message
    const lastUserIndex = state.messages.map((m) => m.role).lastIndexOf("user");
    if (msg.role === "user" && index === lastUserIndex && msg.id && !state.isStreaming) {
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "msg-action-btn";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => editUserMessage(msg));
      actions.appendChild(editBtn);
    }

    if (msg.id && !state.isStreaming) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "msg-action-btn";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => deleteMessageItem(msg.id));
      actions.appendChild(delBtn);
    }

    row.appendChild(actions);
  }

  return row;
}

function renderMessages() {
  if (!state.messages.length) {
    renderEmptyState();
    return;
  }
  chatColumn.innerHTML = "";
  state.messages.forEach((msg, idx) => {
    chatColumn.appendChild(createMessageElement(msg, idx));
  });
}

function setStreamingUI(streaming) {
  state.isStreaming = streaming;
  sendBtn.classList.toggle("hidden", streaming);
  stopBtn.classList.toggle("hidden", !streaming);
  messageInput.disabled = streaming;
}

stopBtn.addEventListener("click", () => {
  if (state.abortController) {
    state.abortController.abort();
  }
});

async function runStream({ text, files = [], previews = [], regenerate = false }) {
  setStreamingUI(true);
  state.abortController = new AbortController();

  if (regenerate) {
    if (state.messages.length && state.messages[state.messages.length - 1].role === "assistant") {
      state.messages.pop();
    }
  } else {
    state.messages.push({
      id: null,
      role: "user",
      content: text,
      attachments: previews,
    });
  }

  const assistantPlaceholder = {
    id: null,
    role: "assistant",
    content: "",
    citations: [],
    image_url: null,
    image_prompt: null,
    image_provider: null,
    message_type: "text",
    isLoading: true,
    isGeneratingImage: false,
    isStreaming: true,
  };
  state.messages.push(assistantPlaceholder);
  renderMessages();
  scrollToBottom(true);

  const lastRow = chatColumn.lastElementChild;
  const bubbleEl = lastRow ? lastRow.querySelector(".msg-bubble") : null;

  let requestPayload;
  if (files && files.length) {
    const fd = new FormData();
    if (state.activeConversationId !== null) {
      fd.append("conversation_id", String(state.activeConversationId));
    }
    fd.append("message", text);
    fd.append("use_rag", String(useRagToggle.checked));
    fd.append("regenerate", String(regenerate));
    files.forEach((file) => fd.append("files", file));
    requestPayload = fd;
  } else {
    requestPayload = {
      conversation_id: state.activeConversationId,
      message: text,
      use_rag: useRagToggle.checked,
      regenerate,
    };
  }

  try {
    await streamChatRequest(
      requestPayload,
      {
        onMeta: (meta) => {
          state.activeConversationId = meta.conversation_id;
          if (!regenerate && state.messages.length >= 2) {
            const userEntry = state.messages[state.messages.length - 2];
            if (meta.user_message_id) userEntry.id = meta.user_message_id;
            if (meta.attachments && meta.attachments.length) {
              userEntry.attachments = meta.attachments;
            }
          }
          if (meta.title) activeChatTitle.textContent = meta.title;
          if (meta.citations) assistantPlaceholder.citations = meta.citations;
          if (typeof meta.guest_remaining === "number" && state.user) {
            const limit = state.user.guest_message_limit || 5;
            state.user.guest_message_count = limit - meta.guest_remaining;
            updateGuestPill();
          }
        },
        onStatus: () => {
          assistantPlaceholder.isLoading = false;
          assistantPlaceholder.isGeneratingImage = true;
          if (bubbleEl) {
            bubbleEl.classList.remove("streaming-cursor");
            bubbleEl.innerHTML = "";
            bubbleEl.appendChild(buildGeneratingImageSkeleton());
            scrollToBottom(false);
          }
        },
        onImageResult: (evt) => {
          assistantPlaceholder.isLoading = false;
          assistantPlaceholder.isGeneratingImage = false;
          assistantPlaceholder.isStreaming = false;
          assistantPlaceholder.id = evt.message_id || null;
          assistantPlaceholder.content = evt.caption || "";
          assistantPlaceholder.image_url = evt.image_url || (evt.image_urls && evt.image_urls[0]) || null;
          assistantPlaceholder.image_prompt = evt.image_prompt || null;
          assistantPlaceholder.image_provider = evt.image_provider || null;
          assistantPlaceholder.message_type = evt.message_type || "image_generation";
        },
        onToken: (chunk) => {
          assistantPlaceholder.isLoading = false;
          assistantPlaceholder.isGeneratingImage = false;
          assistantPlaceholder.content += chunk;
          if (bubbleEl) {
            bubbleEl.innerHTML = renderMarkdown(assistantPlaceholder.content);
            bindCopyCodeButtons(bubbleEl);
            scrollToBottom(false);
          }
        },
        onDone: (done) => {
          assistantPlaceholder.isLoading = false;
          assistantPlaceholder.isGeneratingImage = false;
          assistantPlaceholder.isStreaming = false;
          assistantPlaceholder.id = done.message_id || assistantPlaceholder.id || null;
          if (done.citations) assistantPlaceholder.citations = done.citations;
          if (done.image_url && !assistantPlaceholder.image_url) {
            assistantPlaceholder.image_url = done.image_url;
            assistantPlaceholder.image_prompt = done.image_prompt || null;
            assistantPlaceholder.image_provider = done.image_provider || null;
            assistantPlaceholder.message_type = done.message_type || "image_generation";
          }
        },
        onError: (errEvt) => {
          assistantPlaceholder.isLoading = false;
          assistantPlaceholder.isGeneratingImage = false;
          assistantPlaceholder.isStreaming = false;
          const msgText = errEvt.message || "Error generating response.";
          assistantPlaceholder.content = `**Notice:** ${msgText}`;
          showToast(msgText, "error", 5500);
        },
      },
      state.abortController.signal
    );
  } catch (err) {
    assistantPlaceholder.isLoading = false;
    assistantPlaceholder.isGeneratingImage = false;
    assistantPlaceholder.isStreaming = false;
    if (err.name === "AbortError") {
      if (!assistantPlaceholder.content && !assistantPlaceholder.image_url) {
        assistantPlaceholder.content = "_Generation stopped._";
      }
      showToast("Generation stopped.", "info", 2000);
    } else {
      const errMsg = err.message || "Failed to send message.";
      if (!assistantPlaceholder.content && !assistantPlaceholder.image_url) {
        assistantPlaceholder.content = `**Notice:** ${errMsg}`;
      }
      showToast(errMsg, "error", 5500);
    }
  } finally {
    state.abortController = null;
    setStreamingUI(false);
    setExportButtonsVisible(state.messages.length > 0 && Boolean(state.activeConversationId));
    renderMessages();
    scrollToBottom(false);
    loadConversations(convSearchInput.value.trim());
  }
}

chatForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (state.isStreaming) return;
  const files = imageController.getFiles();
  const previews = imageController.getPreviewSnapshots();
  let text = messageInput.value.trim();

  if (!text && !files.length) {
    showToast("Please type a message or attach an image before sending.", "warning", 2500);
    messageInput.focus();
    return;
  }
  if (!text && files.length) {
    text = "Describe this image and mention anything important.";
  }

  messageInput.value = "";
  updateCharCounter();
  imageController.clear(false);
  await runStream({ text, files, previews, regenerate: false });
});

async function regenerateLastReply() {
  if (state.isStreaming || !state.activeConversationId) return;
  const lastUser = [...state.messages].reverse().find((m) => m.role === "user");
  if (!lastUser) return;
  await runStream({ text: lastUser.content, regenerate: true });
}

async function editUserMessage(msg) {
  const updated = window.prompt("Edit your message:", msg.content);
  if (!updated || !updated.trim() || updated.trim() === msg.content) return;
  try {
    const saved = await apiRequest(`/api/messages/${msg.id}`, {
      method: "PATCH",
      body: JSON.stringify({ content: updated.trim() }),
    });
    msg.content = saved.content;
    renderMessages();
    if (state.messages[state.messages.length - 1]?.role === "assistant") {
      await runStream({ text: msg.content, regenerate: true });
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function deleteMessageItem(messageId) {
  try {
    await apiRequest(`/api/messages/${messageId}`, { method: "DELETE" });
    state.messages = state.messages.filter((m) => m.id !== messageId);
    renderMessages();
    showToast("Message removed.", "success", 2000);
  } catch (err) {
    showToast(err.message, "error");
  }
}

// Knowledge Base Modal
async function loadDocuments() {
  docList.innerHTML = '<div class="skeleton"></div>';
  try {
    const docs = await apiRequest("/api/documents");
    if (!docs.length) {
      docList.innerHTML = '<p style="margin:0; font-size:0.85rem; color:var(--text-muted);">No documents uploaded yet.</p>';
      return;
    }
    docList.innerHTML = "";
    docs.forEach((doc) => {
      const row = document.createElement("div");
      row.className = "doc-item";
      row.innerHTML = `
        <div class="doc-info">
          <div class="doc-name">${escapeHtml(doc.filename)}</div>
          <div class="doc-meta">${escapeHtml(doc.file_type.toUpperCase())} • ${Math.max(1, Math.round(doc.file_size / 1024))} KB • ${doc.chunk_count} chunks</div>
        </div>
      `;
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-secondary";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", async () => {
        try {
          await apiRequest(`/api/documents/${doc.id}`, { method: "DELETE" });
          showToast("Document removed.", "success");
          await loadDocuments();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
      row.appendChild(delBtn);
      docList.appendChild(row);
    });
  } catch (err) {
    docList.innerHTML = "";
    showToast(err.message, "error");
  }
}

openKbBtn.addEventListener("click", () => {
  kbModal.classList.remove("hidden");
  loadDocuments();
});

closeKbBtn.addEventListener("click", () => kbModal.classList.add("hidden"));
kbModal.addEventListener("click", (e) => {
  if (e.target === kbModal) kbModal.classList.add("hidden");
});

uploadForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const file = fileInput.files[0];
  if (!file) {
    showToast("Choose a PDF, TXT, or DOCX file first.", "warning");
    return;
  }
  const formData = new FormData();
  formData.append("file", file);
  uploadSubmitBtn.disabled = true;
  uploadSubmitBtn.textContent = "Indexing...";
  try {
    await apiRequest("/api/upload", { method: "POST", body: formData, retries: 0 });
    fileInput.value = "";
    showToast("Document uploaded and indexed!", "success");
    await loadDocuments();
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    uploadSubmitBtn.disabled = false;
    uploadSubmitBtn.textContent = "Upload";
  }
});

// Initialize App
async function bootstrap() {
  try {
    const [user, publicCfg] = await Promise.all([
      apiRequest("/api/auth/me"),
      apiRequest("/api/config/public", { skipAuthRedirect: true }).catch(() => null),
    ]);
    state.user = user;
    userNameLabel.textContent = user.username;
    userRoleLabel.textContent = user.role === "admin" ? "Administrator" : user.role === "guest" ? "Guest Session" : "Member";
    if (user.role === "admin") {
      adminLink.classList.remove("hidden");
    }
    if (publicCfg) {
      state.botName = publicCfg.bot_name || state.botName;
      state.botScope = publicCfg.bot_scope || state.botScope;
      state.maxImageMb = publicCfg.max_image_mb || state.maxImageMb;
      document.getElementById("brandName").textContent = state.botName;
      document.title = state.botName;
    }
    updateGuestPill();
    renderEmptyState();
    await loadConversations();
  } catch (err) {
    showToast(err.message || "Failed to initialize session.", "error");
  }
}

bootstrap();
