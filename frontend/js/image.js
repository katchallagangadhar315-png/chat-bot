/* Image attachments, drag-and-drop, clipboard paste, authenticated loader, lightbox, and generation UI */

import { getToken, resolveApiUrl, showToast } from "./api.js";

export const MAX_IMAGES_PER_MESSAGE = 4;
const ALLOWED_MIME_TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
const ALLOWED_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif"]);

const blobUrlCache = new Map();

export async function fetchAuthenticatedImageBlobUrl(url) {
  if (!url) return "";
  const resolvedUrl = resolveApiUrl(url);
  if (resolvedUrl.startsWith("blob:") || resolvedUrl.startsWith("data:")) return resolvedUrl;
  if (blobUrlCache.has(resolvedUrl)) return blobUrlCache.get(resolvedUrl);

  const token = getToken();
  const res = await fetch(resolvedUrl, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    throw new Error("Could not load image.");
  }
  const blob = await res.blob();
  const objectUrl = URL.createObjectURL(blob);
  blobUrlCache.set(resolvedUrl, objectUrl);
  return objectUrl;
}

export function loadAuthenticatedImage(url, imgEl) {
  if (!url || !imgEl) return;
  if (url.startsWith("blob:") || url.startsWith("data:")) {
    imgEl.src = url;
    return;
  }
  imgEl.alt = imgEl.alt || "Image";
  fetchAuthenticatedImageBlobUrl(url)
    .then((objectUrl) => {
      imgEl.src = objectUrl;
    })
    .catch(() => {
      imgEl.classList.add("image-load-error");
    });
}

export async function downloadAuthenticatedImage(url, filename = "generated-image.png") {
  try {
    const objectUrl = await fetchAuthenticatedImageBlobUrl(url);
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (err) {
    showToast(err.message || "Could not download image.", "error");
  }
}

/* ---------- Lightbox Viewer ---------- */
let lightboxKeyBound = false;

export function closeLightbox() {
  const modal = document.getElementById("imageLightbox");
  if (!modal) return;
  modal.classList.add("hidden");
  const img = document.getElementById("lightboxImg");
  if (img) img.classList.remove("zoomed");
}

export function openLightbox(url, title = "Image Preview") {
  const modal = document.getElementById("imageLightbox");
  const img = document.getElementById("lightboxImg");
  const caption = document.getElementById("lightboxCaption");
  const downloadBtn = document.getElementById("lightboxDownloadBtn");
  const zoomBtn = document.getElementById("lightboxZoomBtn");
  const closeBtn = document.getElementById("lightboxCloseBtn");
  if (!modal || !img) return;

  img.classList.remove("zoomed");
  img.src = "";
  loadAuthenticatedImage(url, img);
  if (caption) caption.textContent = title;

  if (downloadBtn) {
    downloadBtn.onclick = () => downloadAuthenticatedImage(url, "nova-image.png");
  }
  if (zoomBtn) {
    zoomBtn.onclick = () => img.classList.toggle("zoomed");
  }
  img.onclick = () => img.classList.toggle("zoomed");

  if (closeBtn) {
    closeBtn.onclick = closeLightbox;
  }
  modal.onclick = (e) => {
    if (e.target === modal) closeLightbox();
  };

  if (!lightboxKeyBound) {
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeLightbox();
    });
    lightboxKeyBound = true;
  }

  modal.classList.remove("hidden");
}

/* ---------- Attachment Queue (Attach button, Drag & Drop, Ctrl+V Paste) ---------- */
export function createImageController({
  textareaEl,
  dropZoneEl,
  attachBtn,
  fileInputEl,
  previewStripEl,
  getMaxImageMb = () => 10,
}) {
  let pending = [];

  function hasAllowedExtension(name = "") {
    const idx = name.lastIndexOf(".");
    if (idx === -1) return false;
    return ALLOWED_EXTENSIONS.has(name.slice(idx).toLowerCase());
  }

  function renderPreviews() {
    if (!previewStripEl) return;
    previewStripEl.innerHTML = "";
    previewStripEl.classList.toggle("hidden", pending.length === 0);

    pending.forEach((item) => {
      const card = document.createElement("div");
      card.className = "preview-thumb-card";

      const img = document.createElement("img");
      img.src = item.previewUrl;
      img.alt = item.name;
      img.title = item.name;
      img.addEventListener("click", () => openLightbox(item.previewUrl, item.name));

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "preview-remove-btn";
      removeBtn.setAttribute("aria-label", `Remove ${item.name}`);
      removeBtn.textContent = "×";
      removeBtn.addEventListener("click", () => {
        URL.revokeObjectURL(item.previewUrl);
        pending = pending.filter((p) => p.id !== item.id);
        renderPreviews();
      });

      card.append(img, removeBtn);
      previewStripEl.appendChild(card);
    });
  }

  function addFiles(fileList) {
    const incoming = Array.from(fileList || []);
    if (!incoming.length) return;
    const maxMb = getMaxImageMb();
    const maxBytes = maxMb * 1024 * 1024;

    for (const file of incoming) {
      if (pending.length >= MAX_IMAGES_PER_MESSAGE) {
        showToast(`You can attach up to ${MAX_IMAGES_PER_MESSAGE} images per message.`, "warning");
        break;
      }
      const mimeOk = file.type && ALLOWED_MIME_TYPES.has(file.type.toLowerCase());
      const extOk = hasAllowedExtension(file.name);
      if (!mimeOk && !extOk) {
        showToast(`Unsupported file "${file.name}". Only PNG, JPG, WEBP, and GIF images are allowed.`, "error");
        continue;
      }
      if (file.type && !ALLOWED_MIME_TYPES.has(file.type.toLowerCase())) {
        showToast(`Unsupported file type "${file.type}". Allowed: PNG, JPG, WEBP, GIF.`, "error");
        continue;
      }
      if (file.size <= 0) {
        showToast(`"${file.name}" is empty.`, "error");
        continue;
      }
      if (file.size > maxBytes) {
        showToast(`"${file.name}" exceeds the ${maxMb} MB image limit.`, "error");
        continue;
      }

      const previewUrl = URL.createObjectURL(file);
      pending.push({
        id: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
        file,
        previewUrl,
        name: file.name || "pasted-image.png",
      });
    }
    renderPreviews();
  }

  if (attachBtn && fileInputEl) {
    attachBtn.addEventListener("click", () => fileInputEl.click());
    fileInputEl.addEventListener("change", () => {
      if (fileInputEl.files && fileInputEl.files.length) {
        addFiles(fileInputEl.files);
        fileInputEl.value = "";
      }
    });
  }

  if (textareaEl) {
    textareaEl.addEventListener("paste", (e) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      const imageFiles = [];
      for (const item of items) {
        if (item.kind === "file" && item.type.startsWith("image/")) {
          const file = item.getAsFile();
          if (file) {
            const ext = item.type.split("/")[1]?.replace("jpeg", "jpg") || "png";
            const named = file.name && file.name !== "image.png" ? file : new File([file], `clipboard-${Date.now()}.${ext}`, { type: file.type });
            imageFiles.push(named);
          }
        }
      }
      if (imageFiles.length) {
        e.preventDefault();
        addFiles(imageFiles);
      }
    });
  }

  if (dropZoneEl) {
    let dragCounter = 0;
    dropZoneEl.addEventListener("dragenter", (e) => {
      if (e.dataTransfer?.types?.includes("Files")) {
        e.preventDefault();
        dragCounter += 1;
        dropZoneEl.classList.add("drag-over");
      }
    });
    dropZoneEl.addEventListener("dragover", (e) => {
      if (e.dataTransfer?.types?.includes("Files")) {
        e.preventDefault();
      }
    });
    dropZoneEl.addEventListener("dragleave", () => {
      dragCounter = Math.max(0, dragCounter - 1);
      if (dragCounter === 0) dropZoneEl.classList.remove("drag-over");
    });
    dropZoneEl.addEventListener("drop", (e) => {
      dragCounter = 0;
      dropZoneEl.classList.remove("drag-over");
      if (e.dataTransfer?.files?.length) {
        e.preventDefault();
        addFiles(e.dataTransfer.files);
      }
    });
  }

  return {
    hasFiles: () => pending.length > 0,
    getFiles: () => pending.map((p) => p.file),
    getPreviewSnapshots: () => pending.map((p) => ({ url: p.previewUrl, filename: p.name })),
    clear: (revoke = false) => {
      if (revoke) {
        pending.forEach((p) => URL.revokeObjectURL(p.previewUrl));
      }
      pending = [];
      renderPreviews();
    },
  };
}

/* ---------- Generation Skeleton & Result Card ---------- */
export function buildGeneratingImageSkeleton() {
  const wrap = document.createElement("div");
  wrap.className = "image-gen-skeleton";
  wrap.innerHTML = `
    <div class="image-gen-shimmer"></div>
    <div class="image-gen-status">
      <span class="image-gen-spinner" aria-hidden="true"></span>
      <span>Creating image...</span>
    </div>
  `;
  return wrap;
}

export function buildGeneratedImageCard({ imageUrl, imagePrompt, imageProvider, caption, onRegenerate }) {
  const card = document.createElement("div");
  card.className = "generated-image-card";

  const frame = document.createElement("div");
  frame.className = "generated-image-frame";
  const img = document.createElement("img");
  img.alt = caption || imagePrompt || "Generated image";
  img.title = "Click to view full size";
  loadAuthenticatedImage(imageUrl, img);
  img.addEventListener("click", () => openLightbox(imageUrl, caption || "Generated Image"));
  frame.appendChild(img);
  card.appendChild(frame);

  if (caption) {
    const capEl = document.createElement("div");
    capEl.className = "generated-image-caption";
    capEl.textContent = caption;
    card.appendChild(capEl);
  }

  if (imageProvider) {
    const provEl = document.createElement("div");
    provEl.className = "generated-image-provider";
    provEl.textContent = `Provider: ${imageProvider}`;
    card.appendChild(provEl);
  }

  const toolbar = document.createElement("div");
  toolbar.className = "generated-image-toolbar";

  const dlBtn = document.createElement("button");
  dlBtn.type = "button";
  dlBtn.className = "img-card-btn";
  dlBtn.textContent = "Download";
  dlBtn.addEventListener("click", () => downloadAuthenticatedImage(imageUrl, "nova-generated.png"));
  toolbar.appendChild(dlBtn);

  if (onRegenerate) {
    const regenBtn = document.createElement("button");
    regenBtn.type = "button";
    regenBtn.className = "img-card-btn";
    regenBtn.textContent = "Regenerate";
    regenBtn.addEventListener("click", onRegenerate);
    toolbar.appendChild(regenBtn);
  }

  if (imagePrompt) {
    const copyPromptBtn = document.createElement("button");
    copyPromptBtn.type = "button";
    copyPromptBtn.className = "img-card-btn";
    copyPromptBtn.textContent = "Copy prompt";
    copyPromptBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(imagePrompt);
        showToast("Image prompt copied.", "success", 1800);
      } catch {
        showToast("Clipboard permission denied.", "error");
      }
    });
    toolbar.appendChild(copyPromptBtn);
  }

  const fullBtn = document.createElement("button");
  fullBtn.type = "button";
  fullBtn.className = "img-card-btn";
  fullBtn.textContent = "Open full size";
  fullBtn.addEventListener("click", () => openLightbox(imageUrl, caption || "Generated Image"));
  toolbar.appendChild(fullBtn);

  card.appendChild(toolbar);
  return card;
}
