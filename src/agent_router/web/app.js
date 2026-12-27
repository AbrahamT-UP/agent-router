/* agent router 公开版界面脚本：纯原生 JS，无框架、无外部依赖
 * T6：会话与消息接真实后端（/api/sessions），所有用户文本一律用 textContent 渲染。 */
(function () {
  "use strict";

  var STORAGE_KEY = "agent-router.activeSessionId";
  var MAX_FILE_BYTES = 20 * 1024 * 1024;

  var workspace = document.getElementById("workspace");
  var sessionList = document.getElementById("sessionList");
  var sessionCount = document.getElementById("sessionCount");
  var sessionItemTemplate = document.getElementById("sessionItemTemplate");
  var searchInput = document.getElementById("searchInput");
  var newSessionBtn = document.getElementById("newSessionBtn");
  var chatTitle = document.getElementById("chatTitle");
  var chatSub = document.getElementById("chatSub");
  var panelChat = document.getElementById("panel-chat");
  var feedScroll = document.getElementById("feedScroll");
  var messageFeed = document.getElementById("messageFeed");
  var composer = document.getElementById("composer");
  var messageInput = document.getElementById("messageInput");
  var sendBtn = document.getElementById("sendBtn");
  var attachBtn = document.getElementById("attachBtn");
  var fileInput = document.getElementById("fileInput");
  var pendingFiles = document.getElementById("pendingFiles");
  var tabbar = document.getElementById("tabbar");
  var toastEl = document.getElementById("toast");
  var versionText = document.getElementById("versionText");
  var serviceChip = document.getElementById("serviceChip");
  var serviceText = document.getElementById("serviceText");
  var taskDot = document.getElementById("taskDot");
  var taskStatus = document.getElementById("taskStatus");
  var taskDesc = document.getElementById("taskDesc");
  var stepList = document.getElementById("stepList");

  var toastTimer = null;

  var state = {
    sessions: [],
    activeId: null,
    messages: [],
    pending: [],
    sending: false,
    view: "chat",
    task: {
      status: "当前任务：暂无进行中的任务",
      desc: "在聊天区发送消息后，这里会显示任务状态和步骤进度。",
      dot: "",
      activeStep: 0,
      done: 0
    }
  };

  // ---------- 小工具 ----------

  function findSession(id) {
    for (var i = 0; i < state.sessions.length; i += 1) {
      if (state.sessions[i].id === id) {
        return state.sessions[i];
      }
    }
    return null;
  }

  function activeSession() {
    return state.activeId ? findSession(state.activeId) : null;
  }

  function readStoredId() {
    try {
      return window.localStorage.getItem(STORAGE_KEY) || null;
    } catch (e) {
      return null;
    }
  }

  function saveActiveId(id) {
    try {
      if (id) {
        window.localStorage.setItem(STORAGE_KEY, id);
      } else {
        window.localStorage.removeItem(STORAGE_KEY);
      }
    } catch (e) {
      /* 隐私模式下 localStorage 不可用，忽略即可 */
    }
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function formatTime(ms) {
    if (!ms) {
      return "";
    }
    var d = new Date(ms);
    if (isNaN(d.getTime())) {
      return "";
    }
    var now = new Date();
    var sameDay = d.getFullYear() === now.getFullYear() &&
      d.getMonth() === now.getMonth() &&
      d.getDate() === now.getDate();
    if (sameDay) {
      return pad2(d.getHours()) + ":" + pad2(d.getMinutes());
    }
    return (d.getMonth() + 1) + "/" + d.getDate();
  }

  function formatSize(bytes) {
    var n = Number(bytes) || 0;
    if (n < 1024) {
      return n + " B";
    }
    if (n < 1024 * 1024) {
      return (n / 1024).toFixed(1) + " KB";
    }
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  function toast(text) {
    toastEl.textContent = text;
    toastEl.classList.add("show");
    if (toastTimer) {
      window.clearTimeout(toastTimer);
    }
    toastTimer = window.setTimeout(function () {
      toastEl.classList.remove("show");
    }, 1900);
  }

  function makeEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) {
      el.className = className;
    }
    if (typeof text === "string") {
      el.textContent = text;
    }
    return el;
  }

  // ---------- 后端接口 ----------

  function api(path, options) {
    if (typeof window.fetch !== "function") {
      return Promise.reject(new Error("当前浏览器不支持 fetch"));
    }
    return window.fetch(path, options || {}).then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        if (text) {
          try {
            data = JSON.parse(text);
          } catch (e) {
            data = {};
          }
        }
        if (!res.ok) {
          var msg = data && data.error ? data.error : ("请求失败（" + res.status + "）");
          throw new Error(msg);
        }
        return data;
      });
    });
  }

  function apiJson(path, method, payload) {
    return api(path, {
      method: method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {})
    });
  }

  function updateSessionLocal(session) {
    if (!session || !session.id) {
      return;
    }
    var existing = findSession(session.id);
    if (!existing) {
      state.sessions.unshift(session);
      return;
    }
    existing.title = session.title;
    existing.created_at = session.created_at;
    existing.updated_at = session.updated_at;
    if (typeof session.preview === "string") {
      existing.preview = session.preview;
    }
    if (typeof session.message_count === "number") {
      existing.message_count = session.message_count;
    }
  }

  // ---------- 渲染 ----------

  function pickActiveId() {
    if (state.activeId && findSession(state.activeId)) {
      return state.activeId;
    }
    var stored = readStoredId();
    if (stored && findSession(stored)) {
      return stored;
    }
    return state.sessions.length ? state.sessions[0].id : null;
  }

  function renderSessions() {
    var query = searchInput.value.trim().toLowerCase();
    sessionList.textContent = "";

    var visible = state.sessions.filter(function (s) {
      if (!query) {
        return true;
      }
      var title = (s.title || "新会话").toLowerCase();
      var preview = (s.preview || "").toLowerCase();
      return title.indexOf(query) !== -1 || preview.indexOf(query) !== -1;
    });

    if (visible.length === 0) {
      sessionList.appendChild(makeEl(
        "li",
        "empty-state",
        query ? "没有找到匹配的会话" : "还没有会话，点击「新建」开始"
      ));
    }

    visible.forEach(function (session) {
      var frag = sessionItemTemplate.content.cloneNode(true);
      var li = frag.querySelector(".conv-item");
      li.dataset.id = session.id;
      if (session.id === state.activeId) {
        li.classList.add("active");
      }
      li.querySelector(".conv-title").textContent = session.title || "新会话";
      li.querySelector(".conv-time").textContent = formatTime(session.updated_at);
      var summary = session.preview || "";
      if (!summary) {
        summary = session.message_count ? ("共 " + session.message_count + " 条消息") : "还没有消息";
      }
      li.querySelector(".conv-sum").textContent = summary;
      sessionList.appendChild(frag);
    });

    sessionCount.textContent = String(state.sessions.length);
  }

  function renderChat() {
    var session = activeSession();
    messageFeed.textContent = "";

    if (!session) {
      chatTitle.textContent = "未选择会话";
      chatSub.textContent = "在左侧选择或新建一个会话";
      messageFeed.appendChild(makeEl(
        "div",
        "empty-state",
        "还没有会话，先在左侧点击「新建」，或直接在输入框发送消息。"
      ));
      return;
    }

    chatTitle.textContent = session.title || "新会话";
    chatSub.textContent = "共 " + state.messages.length + " 条消息 · 本地保存";

    if (state.messages.length === 0) {
      messageFeed.appendChild(makeEl("div", "empty-state", "还没有消息，在下方输入框发一条吧。"));
      return;
    }

    messageFeed.appendChild(makeEl("div", "date-divider", "消息记录"));
    state.messages.forEach(function (msg) {
      var roleClass = msg.role === "user" ? "owner" : "agent";
      var item = makeEl("div", "msg " + roleClass);

      var meta = makeEl("div", "msg-meta");
      meta.appendChild(makeEl("span", "who", roleClass === "owner" ? "我" : "助手"));
      meta.appendChild(makeEl("span", "time", formatTime(msg.created_at)));

      var body = makeEl("div", "msg-body");
      if (msg.content) {
        body.appendChild(makeEl("div", "msg-text", msg.content));
      }
      if (Array.isArray(msg.attachments) && msg.attachments.length) {
        var attWrap = makeEl("div", "msg-attachments");
        msg.attachments.forEach(function (att) {
          var name = att && att.name ? String(att.name) : "附件";
          var chip = makeEl("span", "msg-attach", name);
          if (att && att.size) {
            chip.title = formatSize(att.size);
          }
          attWrap.appendChild(chip);
        });
        body.appendChild(attWrap);
      }

      item.appendChild(meta);
      item.appendChild(body);
      messageFeed.appendChild(item);
    });

    feedScroll.scrollTop = feedScroll.scrollHeight;
  }

  function renderPending() {
    pendingFiles.textContent = "";
    if (!state.pending.length) {
      pendingFiles.hidden = true;
      return;
    }
    pendingFiles.hidden = false;
    state.pending.forEach(function (att, index) {
      var chip = makeEl("span", "pending-chip");
      chip.appendChild(makeEl("span", "pending-name", att.name));
      chip.appendChild(makeEl("span", "pending-size", formatSize(att.size)));
      var removeBtn = makeEl("button", "pending-remove", "×");
      removeBtn.type = "button";
      removeBtn.dataset.index = String(index);
      removeBtn.title = "移除附件";
      chip.appendChild(removeBtn);
      pendingFiles.appendChild(chip);
    });
  }

  function renderTask() {
    taskStatus.textContent = state.task.status;
    taskDesc.textContent = state.task.desc;
    taskDot.className = "task-dot" + (state.task.dot ? " " + state.task.dot : "");

    var steps = stepList.children;
    for (var i = 0; i < steps.length; i += 1) {
      var step = steps[i];
      step.classList.remove("is-active", "is-done");
      if (i < state.task.done) {
        step.classList.add("is-done");
      } else if (i === state.task.activeStep) {
        step.classList.add("is-active");
      }
    }
  }

  function renderAll() {
    renderSessions();
    renderChat();
    renderPending();
    renderTask();
  }

  // ---------- 数据加载与操作 ----------

  function loadSessions() {
    return api("/api/sessions").then(function (data) {
      state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      state.activeId = pickActiveId();
      saveActiveId(state.activeId);
      renderSessions();
      return state.activeId;
    });
  }

  function loadMessages(id) {
    if (!id) {
      state.messages = [];
      renderChat();
      return Promise.resolve();
    }
    return api("/api/sessions/" + encodeURIComponent(id) + "/messages").then(function (data) {
      if (state.activeId !== id) {
        return;
      }
      state.messages = Array.isArray(data.messages) ? data.messages : [];
      if (data.session) {
        updateSessionLocal(data.session);
      }
      renderSessions();
      renderChat();
    });
  }

  function selectSession(id) {
    state.activeId = id;
    saveActiveId(id);
    state.messages = [];
    renderSessions();
    renderChat();
    loadMessages(id).catch(function (err) {
      toast("加载消息失败：" + err.message);
    });
  }

  function createSessionRemote() {
    return apiJson("/api/sessions", "POST", {}).then(function (data) {
      var session = data.session;
      state.sessions.unshift(session);
      state.activeId = session.id;
      saveActiveId(session.id);
      state.messages = [];
      renderSessions();
      renderChat();
      return session;
    });
  }

  function ensureActiveSession() {
    var session = activeSession();
    if (session) {
      return Promise.resolve(session);
    }
    return createSessionRemote();
  }

  function setSending(flag) {
    state.sending = flag;
    sendBtn.disabled = flag;
  }

  function sendMessage() {
    if (state.sending) {
      return;
    }
    var text = messageInput.value.trim();
    var attachments = state.pending.slice();
    if (!text && attachments.length === 0) {
      return;
    }

    setSending(true);
    var targetId = null;

    ensureActiveSession().then(function (session) {
      targetId = session.id;
      return apiJson(
        "/api/sessions/" + encodeURIComponent(session.id) + "/messages",
        "POST",
        { content: text, attachments: attachments }
      );
    }).then(function (data) {
      messageInput.value = "";
      state.pending = [];
      autoResize();
      renderPending();

      if (data.session) {
        updateSessionLocal(data.session);
      }
      if (state.activeId === targetId) {
        state.messages = state.messages.concat(Array.isArray(data.messages) ? data.messages : []);
        renderChat();
      }
      state.task.status = "当前任务：消息已保存";
      state.task.desc = "消息已写入本地数据库，自动回复将在后续版本接入模型后生成。";
      state.task.dot = "is-done";
      state.task.activeStep = -1;
      state.task.done = 1;
      renderTask();
      return loadSessions();
    }).then(function () {
      setSending(false);
    }, function (err) {
      setSending(false);
      toast(err && err.message ? err.message : "发送失败");
    });
  }

  function readFileBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var result = String(reader.result || "");
        var comma = result.indexOf(",");
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = function () {
        reject(new Error("读取文件失败：" + file.name));
      };
      reader.readAsDataURL(file);
    });
  }

  function uploadOne(sessionId, file) {
    if (file.size > MAX_FILE_BYTES) {
      return Promise.reject(new Error("文件超过 20MB 上限：" + file.name));
    }
    return readFileBase64(file).then(function (b64) {
      return apiJson(
        "/api/sessions/" + encodeURIComponent(sessionId) + "/attachments",
        "POST",
        { name: file.name, data: b64 }
      );
    }).then(function (data) {
      return data.attachment;
    });
  }

  function uploadFiles(fileList) {
    var files = Array.prototype.slice.call(fileList || []);
    if (!files.length) {
      return;
    }
    ensureActiveSession().then(function (session) {
      var chain = Promise.resolve();
      files.forEach(function (file) {
        chain = chain.then(function () {
          return uploadOne(session.id, file).then(function (att) {
            state.pending.push(att);
            renderPending();
            toast("已添加附件：" + att.name);
          });
        });
      });
      return chain;
    }).catch(function (err) {
      toast(err && err.message ? err.message : "上传失败");
    });
  }

  // ---------- 视图切换与输入框 ----------

  function setView(view) {
    if (["sessions", "chat", "task"].indexOf(view) === -1) {
      return;
    }
    state.view = view;
    workspace.dataset.view = view;
    var tabs = tabbar.querySelectorAll(".tab-btn");
    for (var i = 0; i < tabs.length; i += 1) {
      var active = tabs[i].dataset.view === view;
      tabs[i].classList.toggle("is-active", active);
      tabs[i].setAttribute("aria-pressed", active ? "true" : "false");
    }
    if (view === "chat") {
      messageInput.focus();
    }
  }

  function autoResize() {
    messageInput.style.height = "auto";
    messageInput.style.height = Math.min(messageInput.scrollHeight, 128) + "px";
  }

  // ---------- 事件绑定 ----------

  newSessionBtn.addEventListener("click", function () {
    createSessionRemote().then(function () {
      toast("已新建会话");
      if (state.view !== "chat") {
        setView("chat");
      }
      messageInput.focus();
    }).catch(function (err) {
      toast("新建会话失败：" + err.message);
    });
  });

  sessionList.addEventListener("click", function (event) {
    var actionEl = event.target.closest("[data-action]");
    var itemEl = event.target.closest(".conv-item");
    if (!actionEl || !itemEl) {
      return;
    }
    var session = findSession(itemEl.dataset.id);
    if (!session) {
      return;
    }
    var action = actionEl.dataset.action;

    if (action === "select") {
      if (state.activeId !== session.id) {
        selectSession(session.id);
      }
      if (state.view !== "chat") {
        setView("chat");
      }
      return;
    }

    if (action === "rename") {
      var nextTitle = window.prompt("输入新的会话名称：", session.title || "新会话");
      if (nextTitle === null) {
        return;
      }
      nextTitle = nextTitle.trim();
      if (!nextTitle) {
        toast("会话名不能为空");
        return;
      }
      apiJson("/api/sessions/" + encodeURIComponent(session.id), "PATCH", { title: nextTitle })
        .then(function (data) {
          if (data.session) {
            updateSessionLocal(data.session);
          } else {
            session.title = nextTitle;
          }
          renderSessions();
          renderChat();
          toast("已改名");
        })
        .catch(function (err) {
          toast("改名失败：" + err.message);
        });
      return;
    }

    if (action === "delete") {
      if (!window.confirm("确定删除会话「" + (session.title || "新会话") + "」吗？")) {
        return;
      }
      api("/api/sessions/" + encodeURIComponent(session.id), { method: "DELETE" })
        .then(function () {
          state.sessions = state.sessions.filter(function (s) {
            return s.id !== session.id;
          });
          if (state.activeId === session.id) {
            state.activeId = null;
            state.messages = [];
          }
          state.activeId = pickActiveId();
          saveActiveId(state.activeId);
          renderSessions();
          renderChat();
          toast("已删除会话");
          if (state.activeId) {
            return loadMessages(state.activeId);
          }
          return null;
        })
        .catch(function (err) {
          toast("删除失败：" + err.message);
        });
    }
  });

  searchInput.addEventListener("input", renderSessions);

  composer.addEventListener("submit", function (event) {
    event.preventDefault();
    sendMessage();
  });

  messageInput.addEventListener("input", autoResize);
  messageInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage();
    }
  });

  attachBtn.addEventListener("click", function () {
    fileInput.click();
  });

  fileInput.addEventListener("change", function () {
    uploadFiles(fileInput.files);
    fileInput.value = "";
  });

  pendingFiles.addEventListener("click", function (event) {
    var btn = event.target.closest(".pending-remove");
    if (!btn) {
      return;
    }
    var index = Number(btn.dataset.index);
    if (!isNaN(index) && index >= 0 && index < state.pending.length) {
      state.pending.splice(index, 1);
      renderPending();
    }
  });

  // 拖拽文件到聊天区上传
  function hasFiles(event) {
    if (!event.dataTransfer) {
      return false;
    }
    if (event.dataTransfer.files && event.dataTransfer.files.length) {
      return true;
    }
    var types = event.dataTransfer.types || [];
    for (var i = 0; i < types.length; i += 1) {
      if (types[i] === "Files") {
        return true;
      }
    }
    return false;
  }

  panelChat.addEventListener("dragenter", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
      panelChat.classList.add("is-dragover");
    }
  });
  panelChat.addEventListener("dragover", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      panelChat.classList.add("is-dragover");
    }
  });
  panelChat.addEventListener("dragleave", function (event) {
    if (!event.relatedTarget || !panelChat.contains(event.relatedTarget)) {
      panelChat.classList.remove("is-dragover");
    }
  });
  panelChat.addEventListener("drop", function (event) {
    if (!hasFiles(event)) {
      return;
    }
    event.preventDefault();
    panelChat.classList.remove("is-dragover");
    if (event.dataTransfer && event.dataTransfer.files) {
      uploadFiles(event.dataTransfer.files);
    }
  });
  // 防止文件拖到页面其他位置时浏览器直接打开文件
  document.addEventListener("dragover", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
    }
  });
  document.addEventListener("drop", function (event) {
    if (hasFiles(event)) {
      event.preventDefault();
      panelChat.classList.remove("is-dragover");
    }
  });

  tabbar.addEventListener("click", function (event) {
    var btn = event.target.closest(".tab-btn");
    if (btn) {
      setView(btn.dataset.view);
    }
  });

  // ---------- 健康检查与启动 ----------

  function checkHealth() {
    if (typeof window.fetch !== "function") {
      return;
    }
    window.fetch("/api/health")
      .then(function (res) {
        if (!res.ok) {
          throw new Error("bad status");
        }
        return res.json();
      })
      .then(function (data) {
        if (data && data.version) {
          versionText.textContent = "v" + data.version;
        }
        serviceText.textContent = "本地服务在线";
      })
      .catch(function () {
        serviceChip.classList.add("is-offline");
        serviceText.textContent = "本地服务离线";
      });
  }

  function boot() {
    renderAll();
    setView("chat");
    autoResize();
    checkHealth();
    loadSessions()
      .then(function (id) {
        if (id) {
          return loadMessages(id);
        }
        return null;
      })
      .catch(function (err) {
        toast("加载会话失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  boot();
})();
