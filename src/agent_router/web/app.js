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
  var coordinatorToggle = document.getElementById("coordinatorToggle");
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
  var taskCount = document.getElementById("taskCount");
  var taskMeta = document.getElementById("taskMeta");
  var taskElapsed = document.getElementById("taskElapsed");
  var taskTokens = document.getElementById("taskTokens");
  var taskActions = document.getElementById("taskActions");
  var taskPlaceholder = document.getElementById("taskPlaceholder");
  var stopTaskBtn = document.getElementById("stopTaskBtn");
  var retryTaskBtn = document.getElementById("retryTaskBtn");
  var stepList = document.getElementById("stepList");
  var taskOverviewList = document.getElementById("taskOverviewList");
  var taskOverviewCount = document.getElementById("taskOverviewCount");

  var toastTimer = null;
  var taskPollBusy = false;
  var overviewBusy = false;

  var state = {
    sessions: [],
    activeId: null,
    messages: [],
    pending: [],
    sending: false,
    view: "chat",
    task: null,
    steps: [],
    expandedSteps: {},
    overviewTasks: [],
    taskPinnedId: null,
    lastOverviewAt: 0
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
      var isCoord = !!(msg.meta && msg.meta.coordinator);
      var item = makeEl("div", "msg " + roleClass);

      var meta = makeEl("div", "msg-meta");
      var whoText = roleClass === "owner" ? "我" : (isCoord ? "协调者" : "助手");
      meta.appendChild(makeEl("span", "who", whoText));
      meta.appendChild(makeEl("span", "time", formatTime(msg.created_at)));

      var body = makeEl("div", "msg-body");
      if (isCoord) {
        renderCoordinatorBody(body, msg.meta);
      } else if (msg.content) {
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

  function renderCoordinatorBody(body, meta) {
    var card = makeEl("div", "coord-card");
    var head = makeEl("div", "coord-head");
    head.appendChild(makeEl("span", "coord-label", "协调者"));
    head.appendChild(makeEl("span", "coord-status", meta.status || "进行中"));
    card.appendChild(head);

    var tasks = Array.isArray(meta.tasks) ? meta.tasks : [];
    if (tasks.length) {
      var list = makeEl("ul", "coord-tasks");
      tasks.forEach(function (task) {
        var row = makeEl("li", "coord-task");
        row.appendChild(makeEl("span", "coord-task-title", task.title || "子任务"));
        row.appendChild(makeEl("span", "coord-task-status", taskStatusText(task.status)));
        list.appendChild(row);
      });
      card.appendChild(list);
    } else if (meta.status !== "完成" && !meta.error) {
      card.appendChild(makeEl("div", "coord-waiting", "正在拆任务…"));
    }

    if (meta.error) {
      card.appendChild(makeEl("div", "coord-error", String(meta.error)));
    }
    if (meta.summary) {
      card.appendChild(makeEl("div", "coord-summary", meta.summary));
    }
    body.appendChild(card);
  }

  function pollCoordinator(msg) {
    var groupId = msg.meta && msg.meta.group_id;
    if (!groupId) {
      return;
    }
    api("/api/coordinator?id=" + encodeURIComponent(groupId)).then(function (data) {
      if (state.messages.indexOf(msg) === -1) {
        return;
      }
      msg.meta.status = data.status || "进行中";
      msg.meta.tasks = Array.isArray(data.tasks) ? data.tasks : [];
      msg.meta.summary = data.summary || "";
      msg.meta.error = "";
      if (state.activeId) {
        renderChat();
      }
      if (data.status === "完成") {
        loadTaskOverview();
        return;
      }
      window.setTimeout(function () {
        pollCoordinator(msg);
      }, 1000);
    }, function (err) {
      if (state.messages.indexOf(msg) === -1) {
        return;
      }
      if (err && err.status === 404) {
        msg.meta.error = err.message || "协调者任务不存在";
        renderChat();
        return;
      }
      window.setTimeout(function () {
        pollCoordinator(msg);
      }, 1000);
    });
  }

  function sendCoordinator(text) {
    setSending(true);
    var targetId = null;
    var coordMsg = null;
    ensureActiveSession().then(function (session) {
      targetId = session.id;
      var now = Date.now();
      state.messages.push({
        id: "local_user_" + now,
        role: "user",
        content: text,
        created_at: now,
        attachments: []
      });
      coordMsg = {
        id: "local_coord_" + now,
        role: "assistant",
        content: "",
        created_at: now,
        attachments: [],
        meta: {
          coordinator: true,
          group_id: "",
          status: "进行中",
          tasks: [],
          summary: "",
          error: ""
        }
      };
      state.messages.push(coordMsg);
      messageInput.value = "";
      autoResize();
      renderChat();
      return apiJson("/api/coordinator/run", "POST", { text: text });
    }).then(function (data) {
      setSending(false);
      coordMsg.meta.group_id = data.group_id || "";
      if (coordMsg.meta.group_id) {
        pollCoordinator(coordMsg);
      }
      if (state.activeId === targetId) {
        renderChat();
      }
      loadSessions().catch(function () {});
    }, function (err) {
      setSending(false);
      var text = err && err.message ? err.message : "协调者启动失败";
      if (coordMsg) {
        coordMsg.meta.error = text;
        if (state.activeId === targetId) {
          renderChat();
        }
      }
      toast(text);
    });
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

  var TASK_STATUS_TEXT = {
    queued: "排队中",
    running: "跑着",
    needs_input: "等待输入",
    done: "完成",
    failed: "失败",
    cancelled: "已停止",
    interrupted: "已中断",
    timeout: "超时"
  };

  function taskStatusText(status) {
    return TASK_STATUS_TEXT[status] || status || "未知";
  }

  function isTaskActive(status) {
    return status === "queued" || status === "running";
  }

  function taskElapsedFor(task) {
    if (!task) {
      return 0;
    }
    if (isTaskActive(task.status)) {
      var start = task.started_at || task.created_at || Date.now();
      return Math.max(0, Date.now() - start);
    }
    if (typeof task.elapsed_ms === "number" && task.elapsed_ms > 0) {
      return task.elapsed_ms;
    }
    if (typeof task.duration_ms === "number" && task.duration_ms > 0) {
      return task.duration_ms;
    }
    if (task.started_at && task.finished_at) {
      return Math.max(0, task.finished_at - task.started_at);
    }
    return 0;
  }

  function taskElapsedMs() {
    return taskElapsedFor(state.task);
  }

  function taskDotClass(status) {
    if (status === "queued") {
      return "is-queued";
    }
    if (status === "running" || status === "needs_input") {
      return "is-running";
    }
    if (status === "done") {
      return "is-done";
    }
    if (status === "failed" || status === "timeout") {
      return "is-error";
    }
    if (status === "cancelled" || status === "interrupted") {
      return "is-stopped";
    }
    return "";
  }

  function formatElapsed(ms) {
    var sec = Math.floor((Number(ms) || 0) / 1000);
    if (sec < 60) {
      return sec + " 秒";
    }
    var min = Math.floor(sec / 60);
    var rest = sec % 60;
    if (min < 60) {
      return min + " 分 " + pad2(rest) + " 秒";
    }
    var hour = Math.floor(min / 60);
    return hour + " 小时 " + pad2(min % 60) + " 分";
  }

  function renderSteps() {
    stepList.textContent = "";
    if (!state.steps.length) {
      taskPlaceholder.hidden = false;
      if (state.task && isTaskActive(state.task.status)) {
        taskPlaceholder.textContent = "任务已开始，等待步骤…";
      } else {
        taskPlaceholder.textContent = "在聊天区发送消息后，这里会一步步显示执行步骤。";
      }
      return;
    }
    taskPlaceholder.hidden = true;

    state.steps.forEach(function (step, index) {
      var status = step.status || "running";
      var li = makeEl("li", "step");
      if (status === "running") {
        li.classList.add("is-active");
      } else if (status === "done") {
        li.classList.add("is-done");
      } else if (status === "error") {
        li.classList.add("is-error");
      } else if (status === "stopped") {
        li.classList.add("is-stopped");
      }
      var stepKey = String(step.id != null ? step.id : index);
      if (state.expandedSteps[stepKey]) {
        li.classList.add("is-expanded");
      }
      li.dataset.stepKey = stepKey;

      var head = makeEl("button", "step-head");
      head.type = "button";
      head.appendChild(makeEl("span", "step-num", String(index + 1)));

      var content = makeEl("div", "step-content");
      content.appendChild(makeEl("b", "", step.action || "步骤"));
      content.appendChild(makeEl("small", "", step.detail || ""));
      head.appendChild(content);
      li.appendChild(head);

      var summary = step.summary || "";
      if (summary) {
        li.appendChild(makeEl("div", "step-summary", summary));
      } else {
        // 没有摘要也保留节点，展开时显示占位文字
        li.appendChild(makeEl("div", "step-summary", status === "running" ? "还在执行…" : "（没有输出摘要）"));
      }
      stepList.appendChild(li);
    });
  }

  function renderTask() {
    var task = state.task;
    if (!task) {
      taskCount.textContent = "0";
      taskStatus.textContent = "当前任务：暂无进行中的任务";
      taskDesc.textContent = "在聊天区发送消息后，这里会显示任务状态和步骤进度。";
      taskDot.className = "task-dot";
      taskMeta.hidden = true;
      taskActions.hidden = true;
      state.steps = [];
      renderSteps();
      return;
    }

    var label = task.status_label || taskStatusText(task.status);
    taskCount.textContent = label;
    taskStatus.textContent = "当前任务：" + label +
      (task.cli ? " · " + task.cli : "") +
      (task.mode_label ? " · " + task.mode_label : "");

    var desc = task.title || task.prompt || "";
    if (task.error) {
      desc = desc ? (desc + "｜" + task.error) : task.error;
    } else if (task.final_answer && !isTaskActive(task.status)) {
      desc = task.final_answer;
    }
    taskDesc.textContent = desc || "等待任务输出…";

    taskDot.className = "task-dot";
    if (isTaskActive(task.status)) {
      taskDot.classList.add("is-running");
    } else if (task.status === "done") {
      taskDot.classList.add("is-done");
    } else if (task.status === "failed" || task.status === "timeout") {
      taskDot.classList.add("is-error");
    } else if (task.status === "cancelled" || task.status === "interrupted") {
      taskDot.classList.add("is-stopped");
    }

    taskMeta.hidden = false;
    taskElapsed.textContent = "用时 " + formatElapsed(taskElapsedMs());
    taskTokens.textContent = "Token 输入 " + (task.tokens_in || 0) +
      " · 输出 " + (task.tokens_out || 0) +
      " · 缓存 " + (task.cached_tokens || 0);

    taskActions.hidden = false;
    stopTaskBtn.disabled = !isTaskActive(task.status);
    retryTaskBtn.disabled = isTaskActive(task.status);

    renderSteps();
  }

  function renderTaskOverview() {
    taskOverviewList.textContent = "";
    var tasks = state.overviewTasks || [];
    taskOverviewCount.textContent = String(tasks.length);
    if (!tasks.length) {
      taskOverviewList.appendChild(makeEl("li", "empty-state", "暂无任务"));
      return;
    }
    tasks.forEach(function (task) {
      var li = makeEl("li", "task-overview-item");
      li.dataset.id = task.id;
      if (state.task && state.task.id === task.id) {
        li.classList.add("is-selected");
      }
      var main = makeEl("button", "task-overview-main");
      main.type = "button";
      main.dataset.action = "open";

      var line = makeEl("div", "task-overview-line");
      var dot = makeEl("span", "task-dot " + taskDotClass(task.status));
      dot.setAttribute("aria-hidden", "true");
      line.appendChild(dot);
      line.appendChild(makeEl(
        "span",
        "task-overview-title",
        task.title || task.prompt || "未命名任务"
      ));
      line.appendChild(makeEl(
        "span",
        "task-overview-status",
        task.status_label || taskStatusText(task.status)
      ));
      main.appendChild(line);

      var meta = makeEl("div", "task-overview-meta");
      meta.appendChild(makeEl("span", "", "会话：" + (task.session_title || "无会话")));
      meta.appendChild(makeEl("span", "", "用时 " + formatElapsed(taskElapsedFor(task))));
      var tokenTotal = typeof task.tokens_total === "number"
        ? task.tokens_total
        : ((task.tokens_in || 0) + (task.tokens_out || 0));
      meta.appendChild(makeEl("span", "", "Token " + tokenTotal));
      main.appendChild(meta);
      li.appendChild(main);

      if (task.conflict_text) {
        li.appendChild(makeEl("div", "task-conflict", task.conflict_text));
      }
      if (task.status === "queued") {
        li.classList.add("has-cancel");
        var cancelBtn = makeEl("button", "task-cancel-btn", "取消");
        cancelBtn.type = "button";
        cancelBtn.dataset.action = "cancel";
        cancelBtn.title = "取消排队中的任务";
        li.appendChild(cancelBtn);
      }
      taskOverviewList.appendChild(li);
    });
  }

  function renderAll() {
    renderSessions();
    renderChat();
    renderPending();
    renderTask();
    renderTaskOverview();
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

  function loadTaskOverview() {
    if (overviewBusy) {
      return Promise.resolve();
    }
    overviewBusy = true;
    state.lastOverviewAt = Date.now();
    return api("/api/tasks").then(function (data) {
      overviewBusy = false;
      state.overviewTasks = Array.isArray(data.tasks) ? data.tasks : [];
      renderTaskOverview();
    }, function () {
      overviewBusy = false;
    });
  }

  function refreshTask(tid) {
    if (!tid || taskPollBusy) {
      return Promise.resolve();
    }
    taskPollBusy = true;
    return api("/api/tasks/" + encodeURIComponent(tid)).then(function (data) {
      taskPollBusy = false;
      if (!data || !data.task) {
        return;
      }
      // 防止切会话后旧任务的结果盖到当前会话面板；从总览点开的任务允许跨会话查看
      var pinned = state.taskPinnedId === data.task.id;
      if (state.activeId && data.task.session_id && data.task.session_id !== state.activeId && !pinned) {
        return;
      }
      var prev = state.task;
      var wasActive = !!(prev && prev.id === data.task.id && isTaskActive(prev.status));
      state.task = data.task;
      state.steps = Array.isArray(data.steps) ? data.steps : [];
      state.expandedSteps = state.expandedSteps || {};
      renderTask();
      renderTaskOverview();
      if (wasActive && !isTaskActive(data.task.status)) {
        // 任务刚结束：刷新聊天记录和总览
        loadTaskOverview();
        if (state.activeId) {
          loadMessages(state.activeId).catch(function () {});
          loadSessions().catch(function () {});
        }
      }
    }, function () {
      taskPollBusy = false;
    });
  }

  function openOverviewTask(tid) {
    var found = null;
    for (var i = 0; i < state.overviewTasks.length; i += 1) {
      if (state.overviewTasks[i].id === tid) {
        found = state.overviewTasks[i];
        break;
      }
    }
    if (!found) {
      return;
    }
    state.taskPinnedId = tid;
    state.task = found;
    state.steps = [];
    state.expandedSteps = {};
    renderTask();
    renderTaskOverview();
    api("/api/tasks/" + encodeURIComponent(tid)).then(function (data) {
      if (state.taskPinnedId !== tid || !data || !data.task) {
        return;
      }
      state.task = data.task;
      state.steps = Array.isArray(data.steps) ? data.steps : [];
      renderTask();
      renderTaskOverview();
    }).catch(function (err) {
      toast("加载任务步骤失败：" + (err && err.message ? err.message : "网络错误"));
    });
  }

  function cancelQueuedTask(tid) {
    apiJson("/api/tasks/" + encodeURIComponent(tid) + "/stop", "POST", {})
      .then(function (data) {
        toast("已取消排队任务");
        if (state.task && state.task.id === tid && data.task) {
          state.task = data.task;
          renderTask();
        }
        loadTaskOverview();
      })
      .catch(function (err) {
        toast("取消失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function loadSessionTasks(sid) {
    state.taskPinnedId = null;
    if (!sid) {
      state.task = null;
      state.steps = [];
      renderTask();
      return Promise.resolve();
    }
    return api("/api/sessions/" + encodeURIComponent(sid) + "/tasks").then(function (data) {
      if (state.activeId !== sid) {
        return;
      }
      var tasks = Array.isArray(data.tasks) ? data.tasks : [];
      if (!tasks.length) {
        state.task = null;
        state.steps = [];
        renderTask();
        return;
      }
      state.task = tasks[0];
      state.steps = [];
      state.expandedSteps = {};
      renderTask();
      return refreshTask(tasks[0].id);
    }).catch(function () {
      /* 任务列表加载失败不影响聊天 */
    });
  }

  function pollTick() {
    if (document.hidden) {
      return;
    }
    if (state.task) {
      taskElapsed.textContent = "用时 " + formatElapsed(taskElapsedMs());
      if (isTaskActive(state.task.status)) {
        refreshTask(state.task.id);
      }
    }
    if (!overviewBusy && Date.now() - state.lastOverviewAt >= 1500) {
      loadTaskOverview();
    }
  }

  function stopCurrentTask() {
    var task = state.task;
    if (!task || !isTaskActive(task.status)) {
      return;
    }
    stopTaskBtn.disabled = true;
    apiJson("/api/tasks/" + encodeURIComponent(task.id) + "/stop", "POST", {})
      .then(function (data) {
        if (data.task) {
          state.task = data.task;
          renderTask();
        }
        toast("已停止任务");
        loadTaskOverview();
        if (state.activeId) {
          loadMessages(state.activeId).catch(function () {});
        }
        return refreshTask(task.id);
      })
      .catch(function (err) {
        renderTask();
        toast("停止失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function retryCurrentTask() {
    var task = state.task;
    if (!task) {
      return;
    }
    retryTaskBtn.disabled = true;
    apiJson("/api/tasks/" + encodeURIComponent(task.id) + "/retry", "POST", {})
      .then(function (data) {
        if (data.task) {
          state.task = data.task;
          state.steps = [];
          state.expandedSteps = {};
          renderTask();
        }
        toast("已重新开始任务");
        loadTaskOverview();
        if (state.activeId) {
          loadMessages(state.activeId).catch(function () {});
          loadSessions().catch(function () {});
        }
        if (data.task) {
          return refreshTask(data.task.id);
        }
        return null;
      })
      .catch(function (err) {
        renderTask();
        toast("重试失败：" + (err && err.message ? err.message : "网络错误"));
      });
  }

  function selectSession(id) {
    state.activeId = id;
    state.taskPinnedId = null;
    saveActiveId(id);
    state.messages = [];
    state.task = null;
    state.steps = [];
    state.expandedSteps = {};
    renderSessions();
    renderChat();
    renderTask();
    renderTaskOverview();
    loadMessages(id).catch(function (err) {
      toast("加载消息失败：" + err.message);
    });
    loadSessionTasks(id);
  }

  function createSessionRemote() {
    return apiJson("/api/sessions", "POST", {}).then(function (data) {
      var session = data.session;
      state.sessions.unshift(session);
      state.activeId = session.id;
      state.taskPinnedId = null;
      saveActiveId(session.id);
      state.messages = [];
      state.task = null;
      state.steps = [];
      state.expandedSteps = {};
      renderSessions();
      renderChat();
      renderTask();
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

    if (coordinatorToggle && coordinatorToggle.checked) {
      if (!text) {
        toast("请先输入一句话任务");
        return;
      }
      sendCoordinator(text);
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
      if (data.task) {
        state.taskPinnedId = null;
        state.task = data.task;
        state.steps = [];
        state.expandedSteps = {};
        renderTask();
        refreshTask(data.task.id);
        loadTaskOverview();
      }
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
            state.task = null;
            state.steps = [];
            state.expandedSteps = {};
          }
          state.activeId = pickActiveId();
          saveActiveId(state.activeId);
          renderSessions();
          renderChat();
          renderTask();
          toast("已删除会话");
          if (state.activeId) {
            loadSessionTasks(state.activeId);
            return loadMessages(state.activeId);
          }
          return null;
        })
        .catch(function (err) {
          toast("删除失败：" + err.message);
        });
    }
  });

  stopTaskBtn.addEventListener("click", stopCurrentTask);
  retryTaskBtn.addEventListener("click", retryCurrentTask);

  taskOverviewList.addEventListener("click", function (event) {
    var actionEl = event.target.closest("[data-action]");
    var itemEl = event.target.closest(".task-overview-item");
    if (!actionEl || !itemEl) {
      return;
    }
    var tid = itemEl.dataset.id;
    if (!tid) {
      return;
    }
    if (actionEl.dataset.action === "cancel") {
      cancelQueuedTask(tid);
      return;
    }
    if (actionEl.dataset.action === "open") {
      openOverviewTask(tid);
    }
  });

  stepList.addEventListener("click", function (event) {
    var head = event.target.closest(".step-head");
    var li = event.target.closest(".step");
    if (!head || !li) {
      return;
    }
    var key = li.dataset.stepKey;
    if (!key) {
      return;
    }
    var expanded = li.classList.toggle("is-expanded");
    state.expandedSteps[key] = expanded;
  });

  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) {
      pollTick();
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
    loadTaskOverview();
    loadSessions()
      .then(function (id) {
        if (id) {
          loadSessionTasks(id);
          return loadMessages(id);
        }
        return null;
      })
      .catch(function (err) {
        toast("加载会话失败：" + (err && err.message ? err.message : "网络错误"));
      });
    window.setInterval(pollTick, 1000);
  }

  boot();
})();
