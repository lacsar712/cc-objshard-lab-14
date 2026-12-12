/* 分片完整性台 · 分片会话 */
(function () {
  const api = "/api/sessions";
  const title = "分片会话";
  let me = null;
  async function refresh() {
    const rows = await OS.get(api);
    OS.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "session_no"]);
    const sum = await OS.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    const chk = await OS.get(api + "/checks");
    document.getElementById("checks-box").textContent = "已跑 " + chk.checks + " 项核对\n" + (chk.sample || []).join("\n");
    const snap = await OS.get("/api/gate/snapshot");
    OS.renderLockPanel(document.getElementById("lock-box"), snap.formal_report);
    OS.renderCrossState(document.getElementById("cross-state-box"), (snap.pages && snap.pages.sessions) || []);
  }
  /* 首屏一次并行取回，避免 数据 → 汇总 → 核对 的串行瀑布。 */
  async function firstScreen() {
    const pack = await OS.firstScreen(me);
    OS.renderTable(document.getElementById("data-table"), (pack.rows.items) || [], ["id", "status", "session_no"]);
    document.getElementById("summary-box").textContent = JSON.stringify(pack.summary, null, 2);
    document.getElementById("checks-box").textContent = "已跑 " + pack.checks.checks + " 项核对\n" + (pack.checks.sample || []).join("\n");
    OS.renderLockPanel(document.getElementById("lock-box"), pack.ledger.formal_report);
    OS.renderCrossState(document.getElementById("cross-state-box"), (pack.ledger.pages && pack.ledger.pages.sessions) || []);
    const perf = document.getElementById("perf-box");
    if (perf) {
      const ok = pack.elapsed <= pack.budget;
      perf.className = "chip " + (ok ? "ok" : "warn");
      perf.textContent = "首屏瀑布 " + pack.elapsed.toFixed(0) + "ms / 预算 " + pack.budget + "ms" + (ok ? " · 达标" : " · 越界");
    }
  }
  function bind() {
    OS.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((err) => OS.flash(err, true));
    document.getElementById("action-form").onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        const fd = new FormData(ev.target);
        const body = {};
        fd.forEach((value, key) => { body[key] = value; });
        await OS.post(api, body);
        OS.flash(title + "已写入", false);
        ev.target.reset();
        await refresh();
      } catch (ex) { OS.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await OS.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        OS.renderReadiness(document.getElementById("readiness-box"), out.readiness);
        OS.renderLockPanel(document.getElementById("lock-box"), out.formal_report);
      } catch (ex) { OS.flash(ex, true); }
    };

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const raw = document.getElementById("probe-json").value.trim();
        const body = raw ? JSON.parse(raw) : {};
        const out = await OS.post("/api/shard/probe", body);
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { OS.flash(ex, true); }
    };

  }
  function start() {
    bind();
    setTimeout(async () => {
      try {
        me = await OS.boot(title);
        if (me) await firstScreen();
      } catch (err) { OS.flash(err, true); }
    }, 40);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
