/* Safe Markdown renderer with XSS sanitization, syntax highlighting, and Copy Code buttons */

export function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function highlightCode(escapedCode) {
  // Highlight comments, strings, numbers, and common keywords on already-escaped text
  return escapedCode
    .replace(/(\/\/[^\n]*|#[^\n]*)/g, '<span class="hl-com">$1</span>')
    .replace(/(&quot;[^&\n]*?&quot;|&#39;[^&\n]*?&#39;)/g, '<span class="hl-str">$1</span>')
    .replace(
      /\b(const|let|var|function|return|if|else|for|while|import|from|export|class|def|async|await|try|except|finally|raise|True|False|None|true|false|null|SELECT|FROM|WHERE|INSERT|UPDATE|DELETE)\b/g,
      '<span class="hl-kw">$1</span>'
    )
    .replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="hl-num">$1</span>');
}

function renderInline(escapedLine) {
  let out = escapedLine;
  // Inline code
  out = out.replace(/`([^`\n]+)`/g, '<code class="inline-code">$1</code>');
  // Bold & italic
  out = out.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  // Safe links (http, https, or relative / only)
  out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, url) => {
    const cleanUrl = url.trim();
    if (/^(https?:\/\/|\/)/i.test(cleanUrl)) {
      return `<a href="${cleanUrl}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    }
    return label;
  });
  return out;
}

export function renderMarkdown(rawText) {
  if (!rawText) return "";

  // 1. Extract fenced code blocks before escaping the rest
  const codeBlocks = [];
  const withPlaceholders = String(rawText).replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_m, lang, code) => {
    const idx = codeBlocks.length;
    const safeLang = escapeHtml(lang || "code");
    const safeCode = escapeHtml(code.replace(/\n$/, ""));
    const highlighted = highlightCode(safeCode);
    codeBlocks.push(
      `<div class="code-block-wrap">` +
        `<div class="code-block-header"><span>${safeLang}</span>` +
        `<button type="button" class="copy-code-btn" aria-label="Copy code">Copy code</button></div>` +
        `<pre><code>${highlighted}</code></pre>` +
      `</div>`
    );
    return `\n@@CODE_BLOCK_${idx}@@\n`;
  });

  // 2. Escape remaining HTML strictly
  const escaped = escapeHtml(withPlaceholders);
  const lines = escaped.split("\n");
  const htmlParts = [];
  let inUl = false;
  let inOl = false;

  const closeLists = () => {
    if (inUl) {
      htmlParts.push("</ul>");
      inUl = false;
    }
    if (inOl) {
      htmlParts.push("</ol>");
      inOl = false;
    }
  };

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    const trimmed = line.trim();

    const codeMatch = trimmed.match(/^@@CODE_BLOCK_(\d+)@@$/);
    if (codeMatch) {
      closeLists();
      htmlParts.push(codeBlocks[Number(codeMatch[1])]);
      continue;
    }

    if (!trimmed) {
      closeLists();
      continue;
    }

    // Headings
    const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      closeLists();
      const level = headingMatch[1].length;
      htmlParts.push(`<h${level}>${renderInline(headingMatch[2])}</h${level}>`);
      continue;
    }

    // Blockquote
    if (trimmed.startsWith("&gt; ")) {
      closeLists();
      htmlParts.push(`<blockquote>${renderInline(trimmed.slice(5))}</blockquote>`);
      continue;
    }

    // Unordered list
    const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
    if (ulMatch) {
      if (inOl) {
        htmlParts.push("</ol>");
        inOl = false;
      }
      if (!inUl) {
        htmlParts.push("<ul>");
        inUl = true;
      }
      htmlParts.push(`<li>${renderInline(ulMatch[1])}</li>`);
      continue;
    }

    // Ordered list
    const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
    if (olMatch) {
      if (inUl) {
        htmlParts.push("</ul>");
        inUl = true;
        inUl = false;
      }
      if (!inOl) {
        htmlParts.push("<ol>");
        inOl = true;
      }
      htmlParts.push(`<li>${renderInline(olMatch[1])}</li>`);
      continue;
    }

    // Markdown table
    if (trimmed.startsWith("|") && trimmed.endsWith("|") && i + 1 < lines.length && /^\|[\s:|-]+\|$/.test(lines[i + 1].trim())) {
      closeLists();
      const headers = trimmed
        .slice(1, -1)
        .split("|")
        .map((c) => `<th>${renderInline(c.trim())}</th>`)
        .join("");
      i += 1; // skip separator
      const rows = [];
      while (i + 1 < lines.length && lines[i + 1].trim().startsWith("|") && lines[i + 1].trim().endsWith("|")) {
        i += 1;
        const cells = lines[i]
          .trim()
          .slice(1, -1)
          .split("|")
          .map((c) => `<td>${renderInline(c.trim())}</td>`)
          .join("");
        rows.push(`<tr>${cells}</tr>`);
      }
      htmlParts.push(`<table><thead><tr>${headers}</tr></thead><tbody>${rows.join("")}</tbody></table>`);
      continue;
    }

    closeLists();
    htmlParts.push(`<p>${renderInline(trimmed)}</p>`);
  }

  closeLists();
  return htmlParts.join("");
}

export function bindCopyCodeButtons(container) {
  container.querySelectorAll(".copy-code-btn").forEach((btn) => {
    if (btn.dataset.bound) return;
    btn.dataset.bound = "1";
    btn.addEventListener("click", async () => {
      const pre = btn.closest(".code-block-wrap")?.querySelector("pre");
      if (!pre) return;
      try {
        await navigator.clipboard.writeText(pre.innerText);
        btn.textContent = "Copied!";
        setTimeout(() => {
          btn.textContent = "Copy code";
        }, 1600);
      } catch {
        btn.textContent = "Copy failed";
      }
    });
  });
}
