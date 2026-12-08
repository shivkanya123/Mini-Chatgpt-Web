const KEY = "mini_chatgpt_chats";
const MAX_IMAGES = 3;
const MAX_TEXT_CHARS = 30000;
const MAX_TEXT_FILE_BYTES = 500 * 1024;
const TEXT_EXTS = ["txt","md","csv","json","py","js","ts","html","css","xml","yaml","yml","log","java","c","cpp","sql","ini"];

let chats = [];
let currentId = null;
let busy = false;
let pending = []; // attachments waiting to be sent: {kind:"image"|"file", name, dataUrl?, text?}

const $ = (id) => document.getElementById(id);
const messagesEl = $("messages");
const inputEl = $("input");
const sendBtn = $("send");
const attachBtn = $("attach");
const fileInput = $("file-input");
const attachmentsEl = $("attachments");

// ---------- storage ----------
function load() {
  try { chats = JSON.parse(localStorage.getItem(KEY)) || []; } catch { chats = []; }
}
function save() {
  try {
    localStorage.setItem(KEY, JSON.stringify(chats));
  } catch {
    // Storage full (images are big): drop images from other chats first, then from all
    chats.forEach((c) => { if (c.id !== currentId) c.messages.forEach((m) => { if (m.images) m.images = []; }); });
    try {
      localStorage.setItem(KEY, JSON.stringify(chats));
    } catch {
      chats.forEach((c) => c.messages.forEach((m) => { if (m.images) m.images = []; }));
      try { localStorage.setItem(KEY, JSON.stringify(chats)); } catch {}
    }
  }
}
function current() { return chats.find((c) => c.id === currentId); }

// ---------- tiny markdown ----------
function escapeHtml(s) {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}
function render(text) {
  let html = escapeHtml(text);
  html = html.replace(/```(\w*)\n?([\s\S]*?)```/g, (_, lang, code) => `<pre><code>${code}</code></pre>`);
  html = html.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  return html;
}

// ---------- attachments ----------
function resizeImage(file, max = 1024) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const img = new Image();
      img.onload = () => {
        const scale = Math.min(1, max / Math.max(img.width, img.height));
        const canvas = document.createElement("canvas");
        canvas.width = Math.round(img.width * scale);
        canvas.height = Math.round(img.height * scale);
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = "#fff";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
        resolve(canvas.toDataURL("image/jpeg", 0.8));
      };
      img.onerror = reject;
      img.src = reader.result;
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

async function extractPdf(file) {
  const form = new FormData();
  form.append("file", file);
  const res = await fetch("/extract", { method: "POST", body: form });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Could not read PDF.");
  return data.text;
}

async function handleFiles(fileList) {
  for (const file of Array.from(fileList)) {
    const ext = file.name.split(".").pop().toLowerCase();
    try {
      if (file.type.startsWith("image/")) {
        if (pending.filter((p) => p.kind === "image").length >= MAX_IMAGES) {
          alert(`You can attach up to ${MAX_IMAGES} images at a time.`);
          continue;
        }
        pending.push({ kind: "image", name: file.name, dataUrl: await resizeImage(file) });
      } else if (ext === "pdf") {
        pending.push({ kind: "file", name: file.name, text: await extractPdf(file) });
      } else if (file.type.startsWith("text/") || TEXT_EXTS.includes(ext)) {
        if (file.size > MAX_TEXT_FILE_BYTES) {
          alert(`${file.name} is too large (max 500 KB).`);
          continue;
        }
        const text = (await file.text()).slice(0, MAX_TEXT_CHARS);
        pending.push({ kind: "file", name: file.name, text });
      } else {
        alert(`${file.name}: this file type is not supported.`);
      }
    } catch (e) {
      alert(`${file.name}: ${e.message || "could not be read."}`);
    }
  }
  renderPending();
}

function renderPending() {
  attachmentsEl.innerHTML = "";
  pending.forEach((p, i) => {
    const chip = document.createElement("div");
    chip.className = "attach-chip";
    if (p.kind === "image") {
      const img = document.createElement("img");
      img.src = p.dataUrl;
      chip.appendChild(img);
    } else {
      const icon = document.createElement("span");
      icon.textContent = "📄";
      chip.appendChild(icon);
    }
    const name = document.createElement("span");
    name.className = "attach-name";
    name.textContent = p.name;
    const rm = document.createElement("button");
    rm.type = "button";
    rm.textContent = "✕";
    rm.onclick = () => { pending.splice(i, 1); renderPending(); };
    chip.append(name, rm);
    attachmentsEl.appendChild(chip);
  });
}

// ---------- UI ----------
function renderSidebar() {
  const list = $("chat-list");
  list.innerHTML = "";
  chats.forEach((c) => {
    const item = document.createElement("div");
    item.className = "chat-item" + (c.id === currentId ? " active" : "");
    const title = document.createElement("span");
    title.textContent = c.title;
    const del = document.createElement("button");
    del.textContent = "✕";
    del.onclick = (e) => { e.stopPropagation(); deleteChat(c.id); };
    item.append(title, del);
    item.onclick = () => { currentId = c.id; renderAll(); $("sidebar").classList.remove("open"); };
    list.appendChild(item);
  });
}

function addBubble(role, text, msg) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + role;
  const bubble = document.createElement("div");
  bubble.className = "bubble";

  if (msg && ((msg.images && msg.images.length) || (msg.files && msg.files.length))) {
    const box = document.createElement("div");
    box.className = "msg-attachments";
    (msg.images || []).forEach((src) => {
      const img = document.createElement("img");
      img.className = "msg-img";
      img.src = src;
      box.appendChild(img);
    });
    (msg.files || []).forEach((f) => {
      const chip = document.createElement("div");
      chip.className = "file-chip";
      chip.textContent = "📄 " + f.name;
      box.appendChild(chip);
    });
    bubble.appendChild(box);
  }

  const body = document.createElement("div");
  body.className = "bubble-text";
  body.innerHTML = render(text);
  bubble.appendChild(body);

  wrap.appendChild(bubble);
  messagesEl.appendChild(wrap);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return body; // streaming updates go into the text part
}

function renderMessages() {
  messagesEl.innerHTML = "";
  const chat = current();
  if (!chat || chat.messages.length === 0) {
    messagesEl.innerHTML = '<div id="empty">What can I help with?</div>';
    return;
  }
  chat.messages.forEach((m) => addBubble(m.role, m.content, m));
}

function renderAll() { renderSidebar(); renderMessages(); }

function newChat() {
  // Jar already rikama chat ahe, tar navin banvu naka, tyach vapra
  const existing = chats.find((c) => c.messages.length === 0);
  if (existing) {
    currentId = existing.id;
    renderAll();
    inputEl.focus();
    return;
  }
  const chat = { id: Date.now().toString(), title: "New chat", messages: [] };
  chats.unshift(chat);
  currentId = chat.id;
  save();
  renderAll();
  inputEl.focus();
}

function deleteChat(id) {
  chats = chats.filter((c) => c.id !== id);
  if (currentId === id) currentId = chats.length ? chats[0].id : null;
  save();
  if (!currentId) newChat(); else renderAll();
}

// ---------- sending ----------
function toPayload(m) {
  let content = m.content || "";
  (m.files || []).forEach((f) => {
    content += `\n\n[Attached file: ${f.name}]\n${f.text}`;
  });
  return { role: m.role, content: content.trim(), images: m.images || [] };
}

async function send() {
  const text = inputEl.value.trim();
  if ((!text && !pending.length) || busy) return;
  if (!current()) newChat();
  const chat = current();

  const userMsg = {
    role: "user",
    content: text,
    images: pending.filter((p) => p.kind === "image").map((p) => p.dataUrl),
    files: pending.filter((p) => p.kind === "file").map((p) => ({ name: p.name, text: p.text })),
  };
  chat.messages.push(userMsg);
  if (chat.title === "New chat") {
    chat.title = (text || (pending[0] && pending[0].name) || "Attachment").slice(0, 30);
  }
  pending = [];
  renderPending();
  inputEl.value = "";
  inputEl.style.height = "auto";
  save();
  renderAll();

  busy = true;
  sendBtn.disabled = true;
  const bubble = addBubble("assistant", "...");
  let reply = "";

  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages: chat.messages.map(toPayload) }),
    });
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      reply += decoder.decode(value, { stream: true });
      bubble.innerHTML = render(reply);
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }
  } catch (e) {
    reply = "⚠️ Could not reach the server. Is it running?";
    bubble.innerHTML = render(reply);
  }

  chat.messages.push({ role: "assistant", content: reply });
  save();
  busy = false;
  sendBtn.disabled = false;
  renderSidebar();
  inputEl.focus();
}

// ---------- events ----------
sendBtn.onclick = send;
$("new-chat").onclick = newChat;
$("menu-btn").onclick = () => $("sidebar").classList.toggle("open");
attachBtn.onclick = () => fileInput.click();
fileInput.addEventListener("change", () => {
  handleFiles(fileInput.files);
  fileInput.value = ""; // allow picking the same file again
});
inputEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
});
inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = inputEl.scrollHeight + "px";
});
// Paste an image straight into the box (Ctrl+V)
inputEl.addEventListener("paste", (e) => {
  const files = Array.from(e.clipboardData.files || []);
  if (files.length) { e.preventDefault(); handleFiles(files); }
});
// Drag and drop files onto the page
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => {
  e.preventDefault();
  if (e.dataTransfer.files.length) handleFiles(e.dataTransfer.files);
});

// ---------- start ----------
load();
// Junya rikamya "New chat" kaadhun taka, mhanje te jama honar nahit
chats = chats.filter((c) => c.messages.length > 0);
save();
newChat(); // nehmi navin, rikama chat ne suruvat