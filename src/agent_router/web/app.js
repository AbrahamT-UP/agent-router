/* agent router 公开版界面脚本：纯原生 JS，无框架、无外部依赖 */
(function () {
  "use strict";

  var workspace = document.getElementById("workspace");
  var sessionList = document.getElementById("sessionList");
  var sessionCount = document.getElementById("sessionCount");
  var searchInput = document.getElementById("searchInput");
  var newSessionBtn = document.getElementById("newSessionBtn");
  var chatTitle = document.getElementById("chatTitle");
  var chatSub = document.getElementById("chatSub");
  var feedScroll = document.getElementById("feedScroll");
  var messageFeed = document.getElementById("messageFeed");
  var composer = document.getElementById("composer");
  var messageInput = document.getElementById("messageInput");
  var attachBtn = document.getElementById("attachBtn");
  var tabbar = document.getElementById("tabbar");
  var toastEl = document.getElementById("toast");
  var versionText = document.getElementById("versionText");
  var serviceChip = document.getElementById("serviceChip");
  var serviceText = document.getElementById("serviceText");
  var taskDot = document.getElementById("taskDot");
  var taskStatus = document.getElementById("taskStatus");
  var taskDesc = document.getElementById("taskDesc");
  var stepList = document.getElementById("stepList");

  var nextId = 3;
  var toastTimer = null;

  var state = {
    activeId: "s1",
    view: "chat",
    sessions: [
      {
        id: "s1",
        title: "欢迎使用工作台",
        summary: "三栏布局与基本操作说明",
        time: "刚刚",
        messages: [
          { role: "agent", text: "你好，欢迎使用 agent router 工作台。左侧管理会话，中间聊天，右侧查看任务进度。", time: "刚刚" },
          { role: "owner", text: "你好，我想整理一下今天的任务。", time: "刚刚" },
          { role: "agent", text: "收到。当前是界面演示版，后续版本会接入真实模型，并在这里返回结果。", time: "刚刚" }
        ]
      },
      {
        id: "s2",
        title: "今天的任务",
        summary: "整理待办事项与进度",
        time: "10:24",
        messages: [
          { role: "agent", text: "这里是会话示例，可以新建、改名或删除左侧的会话。", time: "10:24" }
        ]
      }
    ],
    task: {
      status: "当前任务：暂无进行中的任务",
      desc: "在聊天区发送消息后，这里会显示任务状态和步骤进度。",
      dot: "",
      activeStep: 0,
      done: 0
    }
  };

  function findSession(id) {
    for (var i = 0; i < state.sessions.length; i += 1) {
      if (state.sessions[i].id === id) {
        return state.sessions[i];
      }
    }
    return null;
  }

  function activeSession() {
    return findSession(state.activeId);
  }

  function nowTime() {
    var d = new Date();
    var hh = String(d.getHours()).padStart(2, "0");
    var mm = String(d.getMinutes()).padStart(2, "0");
    return hh + ":" + mm;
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

  function renderSessions() {
    var query = searchInput.value.trim().toLowerCase();
    sessionList.textContent = "";

    var visible = state.sessions.filter(function (s) {
      if (!query) {
        return true;
      }
      return s.title.toLowerCase().indexOf(query) !== -1 ||
        s.summary.toLowerCase().indexOf(query) !== -1;
    });

    if (visible.length === 0) {
      sessionList.appendChild(makeEl("li", "empty-state", query ? "没有找到匹配的会话" : "还没有会话，点击「新建」开始"));
    }

    visible.forEach(function (session) {
      var li = makeEl("li", "conv-item" + (session.id === state.activeId ? " active" : ""));
      li.dataset.id = session.id;

      var select = makeEl("button", "conv-select");
      select.type = "button";
      select.dataset.action = "select";

      var line = makeEl("span", "conv-line");
      line.appendChild(makeEl("span", "conv-title", session.title));
      line.appendChild(makeEl("span", "conv-time", session.time));
      select.appendChild(line);
      select.appendChild(makeEl("span", "conv-sum", session.summary));

      var acts = makeEl("div", "conv-acts");
      var renameBtn = makeEl("button", "conv-act", "改名");
      renameBtn.type = "button";
      renameBtn.dataset.action = "rename";
      var deleteBtn = makeEl("button", "conv-act danger", "删除");
      deleteBtn.type = "button";
      deleteBtn.dataset.action = "delete";
      acts.appendChild(renameBtn);
      acts.appendChild(deleteBtn);

      li.appendChild(select);
      li.appendChild(acts);
      sessionList.appendChild(li);
    });

    sessionCount.textContent = String(state.sessions.length);
  }

  function renderChat() {
    var session = activeSession();
    messageFeed.textContent = "";

    if (!session) {
      chatTitle.textContent = "未选择会话";
      chatSub.textContent = "在左侧选择或新建一个会话";
      messageFeed.appendChild(makeEl("div", "empty-state", "还没有会话，先在左侧点击「新建」，或直接在输入框发送消息。"));
      return;
    }

    chatTitle.textContent = session.title;
    chatSub.textContent = "共 " + session.messages.length + " 条消息 · 本地演示";

    messageFeed.appendChild(makeEl("div", "date-divider", "今天"));
    session.messages.forEach(function (msg) {
      var roleClass = msg.role === "owner" ? "owner" : "agent";
      var item = makeEl("div", "msg " + roleClass);

      var meta = makeEl("div", "msg-meta");
      meta.appendChild(makeEl("span", "who", roleClass === "owner" ? "我" : "助手"));
      meta.appendChild(makeEl("span", "time", msg.time || ""));

      var body = makeEl("div", "msg-body");
      body.appendChild(makeEl("div", "msg-text", msg.text));

      item.appendChild(meta);
      item.appendChild(body);
      messageFeed.appendChild(item);
    });

    feedScroll.scrollTop = feedScroll.scrollHeight;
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
    renderTask();
  }

  function createSession(title) {
    var id = "s" + String(nextId);
    nextId += 1;
    var session = {
      id: id,
      title: title || ("新会话 " + String(state.sessions.length + 1)),
      summary: "还没有消息",
      time: nowTime(),
      messages: []
    };
    state.sessions.unshift(session);
    state.activeId = id;
    return session;
  }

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

  function sendMessage() {
    var text = messageInput.value.trim();
    if (!text) {
      return;
    }

    var session = activeSession();
    if (!session) {
      session = createSession("新会话");
    }

    var time = nowTime();
    session.messages.push({ role: "owner", text: text, time: time });
    session.summary = text.slice(0, 30);
    session.time = time;

    messageInput.value = "";
    autoResize();

    state.task.status = "当前任务：正在处理消息";
    state.task.desc = "已收到你的消息，正在整理任务步骤（界面演示，尚未接入真实模型）。";
    state.task.dot = "is-running";
    state.task.activeStep = 0;
    state.task.done = 0;

    renderSessions();
    renderChat();
    renderTask();

    var sessionId = session.id;
    window.setTimeout(function () {
      var target = findSession(sessionId);
      if (!target) {
        return;
      }
      target.messages.push({
        role: "agent",
        text: "已收到。这是界面演示版，后续会接入真实模型并在这里返回结果。",
        time: nowTime()
      });
      target.summary = "已回复：" + text.slice(0, 24);
      target.time = nowTime();

      if (state.activeId === sessionId) {
        state.task.status = "当前任务：已完成（演示）";
        state.task.desc = "消息已处理完毕，任务面板和步骤条为占位展示。";
        state.task.dot = "is-done";
        state.task.activeStep = -1;
        state.task.done = 1;
        renderSessions();
        renderChat();
        renderTask();
      }
    }, 350);
  }

  newSessionBtn.addEventListener("click", function () {
    var session = createSession("");
    renderSessions();
    renderChat();
    renderTask();
    toast("已新建会话");
    if (state.view !== "chat") {
      setView("chat");
    }
    var title = window.prompt("给新会话起个名字：", session.title);
    if (title && title.trim()) {
      session.title = title.trim().slice(0, 40);
      renderSessions();
      renderChat();
    }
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
      state.activeId = session.id;
      renderSessions();
      renderChat();
      if (state.view !== "chat") {
        setView("chat");
      }
      return;
    }

    if (action === "rename") {
      var nextTitle = window.prompt("输入新的会话名称：", session.title);
      if (nextTitle && nextTitle.trim()) {
        session.title = nextTitle.trim().slice(0, 40);
        renderSessions();
        renderChat();
        toast("已改名");
      }
      return;
    }

    if (action === "delete") {
      if (!window.confirm("确定删除会话「" + session.title + "」吗？")) {
        return;
      }
      state.sessions = state.sessions.filter(function (s) {
        return s.id !== session.id;
      });
      if (state.activeId === session.id) {
        var next = state.sessions[0] || null;
        state.activeId = next ? next.id : null;
      }
      renderSessions();
      renderChat();
      toast("已删除会话");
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
    toast("附件功能将在后续版本接入（占位按钮）");
  });

  tabbar.addEventListener("click", function (event) {
    var btn = event.target.closest(".tab-btn");
    if (btn) {
      setView(btn.dataset.view);
    }
  });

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

  renderAll();
  setView("chat");
  autoResize();
  checkHealth();
})();
