window.OS = {
  tokenKey: "objshard_token",
  // 首屏请求瀑布预算（毫秒）：跨页核验状态须在预算内并行取回。
  PERF_BUDGET_MS: 800,
  getToken() {
    try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (_) { return ""; }
  },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (_) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Objshard-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (_) {}
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("nav.os-top a").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (location.pathname.endsWith(href)) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    if (["缺口", "摘要不符", "尺寸越界", "已中止", "已过期", "失败"].some((x) => s.indexOf(x) >= 0)) {
      return '<span class="chip warn">' + s + "</span>";
    }
    if (["已签发", "已合并", "已核对", "已完成", "策略生效", "待出站"].some((x) => s.indexOf(x) >= 0)) {
      return '<span class="chip ok">' + s + "</span>";
    }
    return '<span class="chip">' + s + "</span>";
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (_) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return null; }
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = "0.55";
        el.querySelectorAll("input,button,select,textarea").forEach((node) => { node.disabled = true; });
      });
    }
    this.renderChainHint();
    return me;
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前无阻断提示</span>';
        return;
      }
      box.innerHTML = "<p class=\"muted\">共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map((item) => "<li>" + this.chipForStatus(item.kind) + " " + item.ref + " · " + item.text + "</li>").join("") +
        "</ul>";
    }).catch((err) => { box.textContent = err.message || String(err); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = "<p>" + (readiness.summary_zh || "") + "</p>" + (readiness.checks || []).map((item) =>
      '<div class="chip ' + (item.ok ? "ok" : "warn") + '">' + item.title + (item.ok ? " 可继续" : " 阻断") + "</div> <span class=\"muted\">" + item.detail + "</span><br/>"
    ).join("");
  },
  /* 三处同步挂出正式报告在册的锁定原因。 */
  renderLockPanel(el, ledger) {
    if (!el) return;
    if (!ledger) { el.innerHTML = ""; return; }
    const locked = ledger.locked_sessions || [];
    const conflicts = ledger.conflicts || [];
    const head = conflicts.length
      ? '<div class="chip warn">账实冲突 ' + conflicts.length + " 条</div>"
      : (locked.length
        ? '<div class="chip ok">正式完整性报告在册 ' + locked.length + " 条</div>"
        : '<div class="chip">暂无在册正式完整性报告</div>');
    const rows = locked.map((item) => {
      const bad = conflicts.some((c) => c.ref === item.session_no || c.ref === item.merge_no);
      return '<div class="lock-row' + (bad ? " bad" : "") + '"><b>' + item.session_no + "</b> · 报告 " +
        (item.report_no || "-") + "（" + (item.report_status || "-") + "） · 会话 " + (item.session_status || "-") +
        " · 合并 " + (item.merge_no || "无") + (item.merge_no ? "（" + (item.merge_status || "-") + "）" : "") +
        '<div class="muted">' + (bad ? "状态冲突：正式报告在册却已退回试态" : "锁定：拒绝回退试会话/试写态，撤回正式报告后方可降级") + "</div></div>";
    }).join("");
    const tail = conflicts.length
      ? "正式报告存续下的试会话/试写改动不生效，账实冲突未清前不得推进。"
      : (locked.length
        ? "正式报告标记与试会话/试写标记互斥，不并写；上游回退一律拒绝。"
        : "正式报告撤回前不涉及回退锁；当前可直接维持试会话。");
    el.innerHTML = head + rows + '<p class="muted">' + tail + "</p>";
  },
  renderCrossState(el, rows) {
    if (!el) return;
    const list = (rows || []).filter((row) => row.locked || row.formal_report || row.trial || row.conflict);
    if (!list.length) { el.innerHTML = ""; return; }
    el.innerHTML = list.map((row) => {
      const cls = !OS.assertExclusive(row) ? "warn" : (row.locked ? "ok" : "");
      const state = !OS.assertExclusive(row) ? "状态冲突" : (row.state || "");
      return '<div class="chip ' + cls + '">' + state + "</div><span class=\"muted\">" +
        (row.lock_reason || "无锁定原因") + "</span><br/>";
    }).join("");
  },
  /* 正式报告与试会话标记互斥；任何并写矛盾都直接判为阻断。 */
  assertExclusive(row) {
    if (!row) return true;
    if (row.formal_report && row.trial) return false;
    if (row.formal_report && row.can_rollback_trial) return false;
    return true;
  },
  /* 并发争用回写须串行化，前端只允许带锁原因的确定性拒绝结果。 */
  explainLock(payload) {
    if (!payload) return "";
    const code = payload.code || "";
    if (code === "FORMAL_REPORT_LOCK") return "回写被拒：正式完整性报告仍在册（" + (payload.report_no || "-") + "），拒绝退回试会话/试写态";
    if (code === "TRIAL_STATE_CONFLICT") return "回写被拒：试态与正式报告标记不得并写";
    return payload.error || payload.lock_reason || "";
  },
  async firstScreen(me) {
    const started = performance.now();
    const [rows, summary, checks, ledger] = await Promise.all([
      this.get("/api/sessions"),
      this.get("/api/sessions/summary"),
      this.get("/api/sessions/checks"),
      this.get("/api/gate/snapshot")
    ]);
    const elapsed = performance.now() - started;
    return { rows, summary, checks, ledger, elapsed, budget: this.PERF_BUDGET_MS };
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.lock_reason || ("HTTP " + r.status));
    return data;
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(this.explainLock(data) || data.error || data.reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    if (method === "GET") return this.get(url);
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const PREVIEW = ["id", "status", "state", "lock_reason"];
    const ordered = (prefer || []).slice();
    PREVIEW.forEach((key) => { if (!ordered.includes(key)) ordered.push(key); });
    const keys = [...new Set([...ordered, ...Object.keys(rows[0])])];
    return this._table(el, rows, keys);
  },
  _table(el, rows, keys) {
    el.innerHTML = "<table><thead><tr>" + keys.map((key) => "<th>" + key + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map((row) => "<tr>" + keys.map((key) => {
        if (key === "status") return "<td>" + OS.chipForStatus(row[key]) + "</td>";
        if (key === "state") return "<td>" + OS.chipForStatus(row[key]) + (row.lock_reason ? ' <span class="muted">' + row.lock_reason + "</span>" : "") + "</td>";
        return "<td>" + (row[key] ?? "") + "</td>";
      }).join("") + "</tr>").join("") + "</tbody></table>";
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    if (!bar) { alert(msg); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = String(msg && msg.message ? msg.message : msg);
  }
};
OS.wireChrome();
