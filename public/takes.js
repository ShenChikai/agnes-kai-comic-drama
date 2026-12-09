/* 视频版本弹窗（第三轮任务 2，2026-12-10）：同一镜的所有视频版本，能播放、设为当前、标废弃。
   项目页（index.html）和追溯视图（trace.html）共用。接口见 web/take_routes.py。
   用法：Takes.open(项目ID, 镜号, 改动后的回调)；Takes.summary(项目ID) → {镜号: {n, current}} */
(function () {
  'use strict';
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  async function api(path, opts = {}) {
    const r = await fetch(path, { method: opts.method || 'GET', headers: { 'Content-Type': 'application/json' },
                                  body: opts.body ? JSON.stringify(opts.body) : undefined });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  }
  let overlay = null, state = null;

  function ensure() {
    if (overlay) return overlay;
    overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    overlay.innerHTML = `<div class="modal" style="max-width:1100px;width:94vw;max-height:90vh;overflow:auto">
      <div style="display:flex;align-items:center;gap:10px"><h2 style="margin:0;flex:1" data-t="title"></h2>
        <label style="font-size:13px"><input type="checkbox" data-t="showdis"> 显示已废弃</label>
        <button class="btn-secondary btn-small" data-t="close">关闭</button></div>
      <div style="font-size:12px;color:var(--text-secondary);margin:6px 0 10px">每次出片都另存一个版本，文件只增不删。<b>当前版本</b>就是 videos/镜号.mp4，剪辑、成片和过期判断只认它。设为当前会把那个版本复制过去，指纹记录换成它出片时的记录。</div>
      <div data-t="list" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px"></div></div>`;
    document.body.appendChild(overlay);
    overlay.addEventListener('click', e => { if (e.target === overlay) close(); });
    overlay.querySelector('[data-t=close]').onclick = close;
    overlay.querySelector('[data-t=showdis]').onchange = render;
    return overlay;
  }
  function close() {
    if (!overlay) return;
    overlay.querySelectorAll('video').forEach(v => v.pause());
    overlay.classList.remove('show');
  }
  function fmt(t) {
    const bits = [t.model_label || t.model, t.mode ? ({ keyframe: '首帧', reference: '参考' }[t.mode] || t.mode) : (t.legacy ? '旧视频' : ''),
                  t.resolution, t.actual_seconds ? `${t.actual_seconds} 秒` : '', t.tokens ? `${t.tokens} tokens` : '',
                  t.writing && t.writing !== '原稿' ? t.writing : ''].filter(Boolean);
    return bits.join(' · ');
  }
  function render() {
    const o = ensure(), d = state.data, showDis = o.querySelector('[data-t=showdis]').checked;
    o.querySelector('[data-t=title]').textContent = `${state.sid} · 视频版本（${d.takes.filter(t => !t.discarded).length} 个）`;
    const list = d.takes.filter(t => showDis || !t.discarded || t.current).slice().reverse();
    o.querySelector('[data-t=list]').innerHTML = list.map(t => `
      <div style="border:1px solid ${t.current ? 'var(--accent,#58a6ff)' : 'rgba(128,128,128,.3)'};border-radius:8px;padding:8px;${t.discarded ? 'opacity:.55' : ''}">
        ${t.url ? `<video src="${esc(t.url)}" controls preload="none" style="width:100%;max-height:240px;background:#000;border-radius:4px"></video>`
                : '<div style="color:#e5534b;font-size:13px">版本文件不见了</div>'}
        <div style="font-size:13px;margin-top:4px">${t.current ? '<b style="color:var(--accent,#58a6ff)">● 当前</b> ' : ''}${esc(t.created_at || '')}
          ${t.discarded ? '<span style="color:#8b949e">（已废弃）</span>' : ''}</div>
        <div style="font-size:12px;color:var(--text-secondary)">${esc(fmt(t))}</div>
        <div style="font-size:11px;color:var(--text-muted,#8b949e);word-break:break-all">${esc(t.id)}</div>
        <div style="display:flex;gap:6px;margin-top:6px;flex-wrap:wrap">
          ${t.current ? '' : `<button class="btn-secondary btn-small" data-adopt="${esc(t.id)}">设为当前</button>`}
          ${t.current ? '' : `<button class="btn-secondary btn-small" data-dis="${esc(t.id)}" data-v="${t.discarded ? 0 : 1}">${t.discarded ? '取消废弃' : '标为废弃'}</button>`}
          ${t.prompt ? `<details style="width:100%"><summary style="font-size:12px;cursor:pointer">出片时的提示词（${t.prompt.length} 字）</summary>
             <pre style="white-space:pre-wrap;font-size:12px;max-height:200px;overflow:auto">${esc(t.prompt)}</pre></details>` : ''}
        </div></div>`).join('') || '<div style="color:var(--text-secondary)">这一镜还没有视频</div>';
    o.querySelectorAll('[data-adopt]').forEach(b => b.onclick = () => act('adopt', b.dataset.adopt));
    o.querySelectorAll('[data-dis]').forEach(b => b.onclick = () => act('discard', b.dataset.dis, { discarded: b.dataset.v === '1' }));
  }
  async function act(kind, tid, body) {
    try {
      await api(`/api/projects/${encodeURIComponent(state.pid)}/takes/${state.sid}/${encodeURIComponent(tid)}/${kind}`, { method: 'POST', body: body || {} });
      await load();
      if (state.onChange) state.onChange(state.sid);
    } catch (e) { alert(e.message); }
  }
  async function load() {
    state.data = await api(`/api/projects/${encodeURIComponent(state.pid)}/takes/${state.sid}`);
    render();
  }
  window.Takes = {
    async open(pid, sid, onChange) {
      state = { pid, sid, onChange, data: { takes: [] } };
      ensure().classList.add('show');
      try { await load(); } catch (e) { overlay.querySelector('[data-t=list]').textContent = '读取失败：' + e.message; }
    },
    summary: pid => api(`/api/projects/${encodeURIComponent(pid)}/takes`),
    get: (pid, sid) => api(`/api/projects/${encodeURIComponent(pid)}/takes/${sid}`),
  };
})();
