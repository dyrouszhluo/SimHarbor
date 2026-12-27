"use strict";
// Coding-agent dock. Everything from the agent is rendered with textContent.
(() => {
  const dock = document.getElementById("agent-dock");
  const toggle = document.getElementById("agent-toggle");
  if (!dock || !toggle || typeof api !== "function") return;

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const button = (text, className, onClick) => {
    const node = el("button", className, text);
    node.type = "button";
    node.addEventListener("click", onClick);
    return node;
  };

  let view = { state: "idle", permissions: [], queued: 0, error: "", agentName: "" };
  let info = null;
  let choice = "";
  let cursor = 0;
  let conversation = -1;
  let timer = 0;
  let polling = null;
  let permissionKey = "";
  let startKey = "";
  const nodes = new Map();
  const live = () => ["ready", "running", "cancelling"].includes(view.state);
  const busy = () => ["starting", "running", "cancelling"].includes(view.state);

  const head = el("div", "agent-head");
  const title = el("strong", "", "Agent");
  const status = el("span", "agent-status");
  status.setAttribute("role", "status");
  const fresh = button("新对话", "text-button", async () => {
    await send("agent_stop", {});
    await loadInfo();
  });
  const collapse = button("收起", "text-button", () => setOpen(false));
  head.append(title, status, fresh, collapse);

  const problem = el("p", "agent-problem");
  problem.setAttribute("role", "alert");
  const start = el("div", "agent-start");
  const log = el("div", "agent-log");
  log.tabIndex = 0;
  log.setAttribute("role", "log");
  log.setAttribute("aria-label", "对话记录");
  log.setAttribute("aria-live", "off");
  const asks = el("div", "agent-asks");
  asks.setAttribute("aria-live", "assertive");
  const form = el("form", "agent-form");
  const input = el("textarea");
  input.rows = 2;
  input.maxLength = 16000;
  input.placeholder = "告诉 Agent 要做什么（Enter 发送，Shift+Enter 换行）";
  input.setAttribute("aria-label", "给 Agent 的消息");
  const submit = el("button", "primary", "发送");
  submit.type = "submit";
  const stop = button("停止", "secondary", () => send("agent_cancel", {}));
  form.append(input, stop, submit);
  dock.append(head, problem, start, log, asks, form);

  async function send(action, args) {
    problem.textContent = "";
    try {
      const result = await api(action, args);
      await poll();
      return result;
    } catch (error) {
      problem.textContent = error.message;
      await poll();
      return null;
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || view.state !== "ready" || submit.disabled) return;
    submit.disabled = true;
    if (await send("agent_prompt", { text })) input.value = "";
    render();
  });
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  dock.addEventListener("keydown", event => {
    // Keys typed here must not drive canvas shortcuts.
    event.stopPropagation();
    if (event.key === "Escape") setOpen(false);
  });

  function setOpen(open) {
    if (dock.hidden === !open) return;
    dock.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.classList.toggle("active", open);
    if (open) {
      loadInfo();
      render();
      (live() ? input : collapse).focus();
    } else {
      toggle.focus();
    }
    schedule(0);
  }
  toggle.addEventListener("click", () => setOpen(dock.hidden));

  async function loadInfo() {
    try {
      info = await api("agent_info", {});
      startKey = "";
      render();
    } catch (error) {
      if (error.code === "LAB_TARGET_ONLY") { dock.hidden = true; toggle.hidden = true; return; }
      problem.textContent = error.message;
    }
  }

  function renderStart() {
    const show = !live() && view.state !== "starting";
    start.hidden = !show;
    if (!show || !info) return;
    const usable = info.agents.filter(agent => agent.available);
    if (!usable.some(agent => agent.id === choice)) choice = usable[0]?.id || "";
    const key = JSON.stringify([info, choice]);
    if (key === startKey) return;
    startKey = key;
    start.replaceChildren();
    const list = el("fieldset");
    list.append(el("legend", "", "选择本机的 Agent"));
    for (const agent of info.agents) {
      const row = el("div", "agent-choice");
      const label = el("label");
      const radio = el("input");
      radio.type = "radio";
      radio.name = "agent-choice";
      radio.value = agent.id;
      radio.checked = agent.id === choice;
      radio.disabled = !agent.available;
      radio.addEventListener("change", () => {
        choice = agent.id;
        renderStart();
        start.querySelector("input:checked")?.focus();
      });
      label.append(radio, el("span", "", agent.name));
      row.append(label);
      if (agent.available) {
        row.append(el("code", "", agent.path));
      } else {
        row.append(el("small", "", "未安装。在终端运行："));
        const code = el("code", "", agent.install);
        const copy = button("复制", "text-button", async () => {
          try {
            await navigator.clipboard.writeText(agent.install);
            copy.textContent = "已复制";
          } catch {
            getSelection().selectAllChildren(code);
          }
        });
        row.append(code, copy);
      }
      list.append(row);
    }
    const chosen = info.agents.find(agent => agent.id === choice);
    const go = button(chosen ? `启动 ${chosen.name}` : "启动 Agent", "primary", async () => {
      go.disabled = true;
      await send("agent_start", { agent: choice });
      go.disabled = false;
    });
    go.disabled = !chosen;
    const where = el("p", "hint", "将在此项目文件夹中启动，它可以读取代码；执行命令或改文件时按 Agent 的权限设置询问你。");
    start.append(list, where, el("code", "agent-project", info.project), go,
      button("重新检测", "text-button", loadInfo));
  }

  function diffView(part) {
    const box = el("div", "agent-diff");
    box.append(el("div", "agent-path", part.path));
    const before = part.oldText ? part.oldText.split("\n") : [];
    const after = part.newText.split("\n");
    let head = 0;
    while (head < before.length && head < after.length && before[head] === after[head]) head += 1;
    let tail = 0;
    while (tail < before.length - head && tail < after.length - head &&
      before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail += 1;
    const pre = el("pre");
    const lines = (list, sign, className) => {
      for (const line of list) pre.append(el("span", className, `${sign} ${line}`));
    };
    lines(before.slice(Math.max(0, head - 3), head), " ", "");
    lines(before.slice(head, before.length - tail), "-", "del");
    lines(after.slice(head, after.length - tail), "+", "add");
    lines(after.slice(after.length - tail, after.length - tail + 3), " ", "");
    box.append(pre);
    return box;
  }

  const contentViews = content => content.map(part =>
    part.type === "diff" ? diffView(part) : el("pre", "", part.text));

  const statusText = {
    pending: "等待", in_progress: "进行中", completed: "完成", failed: "失败", cancelled: "已取消"
  };

  function paint(node, item) {
    if (item.type === "message") {
      node.className = `agent-item agent-${item.role}`;
      if (item.role === "thought") {
        if (!node.firstChild) node.append(document.createElement("details"));
        node.firstChild.replaceChildren(el("summary", "", "思考过程"), el("div", "agent-text", item.text));
      } else {
        const who = item.role === "user" ? "你" : view.agentName || "Agent";
        node.replaceChildren(el("small", "", who), el("div", "agent-text", item.text));
      }
    } else if (item.type === "tool") {
      node.className = "agent-item agent-tool";
      let details = node.firstChild;
      if (!details) {
        details = document.createElement("details");
        details.append(document.createElement("summary"), el("div"));
        node.append(details);
      }
      details.firstChild.replaceChildren(
        el("span", "agent-tool-title", item.title),
        el("span", `agent-chip ${item.status}`, statusText[item.status] || item.status));
      details.lastChild.replaceChildren(...(item.input ? [el("pre", "", item.input)] : []),
        ...contentViews(item.content));
      // Edits are the point of the run, so their diffs start open.
      if (!details.dataset.seen && item.content.some(part => part.type === "diff")) {
        details.open = true;
        details.dataset.seen = "1";
      }
    } else if (item.type === "plan") {
      node.className = "agent-item agent-plan";
      const list = el("ul");
      for (const entry of item.entries) {
        const mark = { completed: "✓", in_progress: "▸" }[entry.status] || "○";
        list.append(el("li", entry.status, `${mark} ${entry.content}`));
      }
      node.replaceChildren(el("small", "", "计划"), list);
    } else {
      node.className = `agent-item agent-notice ${item.level}`;
      node.textContent = item.text;
    }
  }

  function renderItems(result) {
    const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    for (const [id, node] of nodes) {
      if (id < result.first) { node.remove(); nodes.delete(id); }
    }
    for (const item of result.items) {
      let node = nodes.get(item.id);
      if (!node) {
        node = el("div");
        nodes.set(item.id, node);
        log.append(node);
      }
      paint(node, item);
    }
    if (atEnd && result.items.length) log.scrollTop = log.scrollHeight;
  }

  function renderAsks() {
    const key = view.permissions.map(entry => entry.permissionId).join();
    if (key === permissionKey) return;
    permissionKey = key;
    asks.replaceChildren(...view.permissions.map(entry => {
      const card = el("div", "agent-ask");
      card.setAttribute("role", "group");
      card.setAttribute("aria-label", "权限请求");
      card.append(el("small", "", `权限请求 · ${entry.kind}`), el("strong", "", entry.title));
      if (entry.input) card.append(el("pre", "", entry.input));
      card.append(...contentViews(entry.content));
      const row = el("div", "agent-options");
      for (const option of entry.options) {
        row.append(button(option.name, option.kind.startsWith("allow") ? "primary" : "secondary", async () => {
          for (const other of row.children) other.disabled = true;
          await send("agent_permission", { permissionId: entry.permissionId, optionId: option.optionId });
        }));
      }
      card.append(row);
      return card;
    }));
  }

  const stateText = {
    idle: "未启动", starting: "启动中…", ready: "就绪", running: "处理中…", cancelling: "停止中…", error: "已断开"
  };

  function render() {
    status.textContent = [view.agentName, stateText[view.state],
      view.permissions.length ? "等待你的许可" : "",
      view.queued ? `排队 ${view.queued}` : ""].filter(Boolean).join(" · ");
    fresh.hidden = view.state === "idle";
    log.hidden = !nodes.size;
    form.hidden = !live();
    stop.hidden = view.state !== "running";
    submit.disabled = view.state !== "ready";
    if (view.state === "error") problem.textContent = view.error;
    toggle.toggleAttribute("data-attention", view.permissions.length > 0);
    toggle.toggleAttribute("data-busy", busy());
    renderStart();
    renderAsks();
  }

  function poll() {
    // Calls share one request so results are applied in order.
    if (polling) return polling.then(() => poll());
    polling = (async () => {
      try {
        const result = await api("agent_state", { after: cursor, conversation });
        if (result.conversation !== conversation) {
          conversation = result.conversation;
          nodes.clear();
          log.replaceChildren();
          permissionKey = "";
          asks.replaceChildren();
          problem.textContent = "";
        }
        const asked = view.permissions.length;
        view = result;
        cursor = result.cursor;
        renderItems(result);
        if (!asked && result.permissions.length) setOpen(true);
        render();
      } catch (error) {
        if (error.code === "LAB_TARGET_ONLY") { view = { ...view, state: "disabled" }; toggle.hidden = true; }
        else if (!dock.hidden) problem.textContent = error.message;
      } finally {
        polling = null;
        schedule();
      }
    })();
    return polling;
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (view.state === "disabled") return;
    timer = setTimeout(poll, delay ?? (busy() ? 600 : live() ? 3000 : dock.hidden ? 15000 : 5000));
  }

  window.studioAgent = Object.freeze({
    connected: live,
    busy,
    async sendReview(card) {
      if (!live()) return false;
      const { cardId, number, ref, expected } = card || {};
      const result = await send("agent_review", {
        cardId, number, ref: String(ref ?? "").slice(0, 200), expected: String(expected ?? "").slice(0, 800)
      });
      return Boolean(result);
    }
  });

  poll();
})();
