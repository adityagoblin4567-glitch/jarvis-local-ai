"""Safely inject ALL Phase 1-4 HUD upgrades into hud/jarvis_hud.html.

Design principles:
- Automatic backup to `jarvis_hud.html.pre_allphases.bak` on first run.
- Isolated `<style id="jarvisAllPhasesCSS">` before `</head>`.
- Isolated `<script id="jarvisAllPhasesJS">` before `</body>` (zero JS variable collisions!).
- 100% idempotent — safe to re-run anytime.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

CSS_BLOCK = r'''
<style id="jarvisAllPhasesCSS">
  #ringLightOverlay {
    position: fixed; inset: 0; pointer-events: none; z-index: 90;
    opacity: 0; transition: opacity 0.35s ease;
    box-shadow: inset 0 0 0 26px rgba(255,255,255,0.96), inset 0 0 140px 65px rgba(255,255,255,0.86);
  }
  #ringLightOverlay.on { opacity: 1; }
  #jarvisUpgradeBar {
    position: fixed; top: 52px; right: 16px; z-index: 45;
    display: flex; flex-wrap: wrap; gap: 5px; justify-content: flex-end; max-width: 580px;
  }
  .ju-btn, .ju-select {
    background: rgba(4, 18, 32, 0.88); color: #38f3ff;
    border: 1px solid rgba(56, 243, 255, 0.34); border-radius: 3px;
    padding: 4px 8px; font: 10px "Consolas", monospace; letter-spacing: 0.08em;
    cursor: pointer; transition: 0.15s;
  }
  .ju-btn:hover, .ju-btn.active {
    background: rgba(56, 243, 255, 0.2); border-color: #38f3ff;
    box-shadow: 0 0 10px rgba(56, 243, 255, 0.28);
  }
  .ju-btn.green { color: #6ee7b7; border-color: rgba(110, 231, 183, 0.45); }
  .ju-btn.amber { color: #f59e0b; border-color: rgba(245, 158, 11, 0.55); }
  #juAttachTray {
    position: fixed; bottom: 92px; left: 50%; transform: translateX(-50%);
    z-index: 46; display: none; align-items: center; gap: 8px;
    background: rgba(4, 18, 32, 0.94); border: 1px solid #6ee7b7;
    padding: 5px 10px; border-radius: 4px; font: 11px "Consolas", monospace; color: #6ee7b7;
  }
  #juAttachTray.show { display: flex; }
  #juAttachBtn {
    position: fixed; bottom: 52px; left: calc(50% - 295px); z-index: 46;
    background: rgba(4,18,32,0.9); color: #6ee7b7; border: 1px solid #6ee7b7;
    border-radius: 3px; padding: 5px 9px; font: 12px "Consolas", monospace; cursor: pointer;
  }
  #juDropOverlay {
    position: fixed; inset: 0; z-index: 95; display: none;
    align-items: center; justify-content: center;
    background: rgba(2, 12, 24, 0.85); border: 3px dashed #38f3ff;
    font: 18px "Consolas", monospace; letter-spacing: 0.2em; color: #38f3ff;
  }
  #juDropOverlay.show { display: flex; }
  .ju-drawer {
    position: fixed; top: 88px; right: 16px; width: 350px; max-height: calc(100vh - 150px);
    background: rgba(3, 14, 26, 0.95); border: 1px solid rgba(56,243,255,0.42);
    border-radius: 5px; z-index: 70; display: none; flex-direction: column;
    box-shadow: 0 0 28px rgba(0, 0, 0, 0.65); overflow: hidden;
    font: 11px "Consolas", monospace; color: #d9f7ff;
  }
  .ju-drawer.show { display: flex; }
  .ju-drawer-hdr {
    display: flex; justify-content: space-between; align-items: center;
    padding: 8px 11px; border-bottom: 1px solid rgba(56,243,255,0.28);
    color: #38f3ff; letter-spacing: 0.14em; font-size: 11px;
  }
  .ju-drawer-body { padding: 10px 12px; overflow-y: auto; flex: 1; }
  .ju-card {
    border: 1px solid rgba(56,243,255,0.22); border-radius: 4px;
    padding: 7px 9px; margin-bottom: 8px; background: rgba(7, 25, 42, 0.65);
  }
  .ju-card h4 { color: #6ee7b7; font-size: 11px; margin-bottom: 4px; }
  .ju-input {
    width: 100%; background: rgba(2,10,18,0.9); color: #e2f8ff;
    border: 1px solid rgba(56,243,255,0.3); padding: 5px 7px;
    font: 11px "Consolas", monospace; border-radius: 3px; margin-bottom: 6px;
  }
  #ju3dModal {
    position: fixed; inset: 28px; z-index: 88; display: none; flex-direction: column;
    background: #020912; border: 1px solid #38f3ff; border-radius: 6px;
    box-shadow: 0 0 40px rgba(56,243,255,0.28); overflow: hidden;
  }
  #ju3dModal.show { display: flex; }
  #ju3dFrame { flex: 1; width: 100%; border: none; background: #020912; }
  #juToast {
    position: fixed; bottom: 18px; right: 18px; z-index: 99; display: none;
    background: rgba(4, 20, 34, 0.96); border: 1px solid #6ee7b7; color: #6ee7b7;
    padding: 7px 12px; font: 11px "Consolas", monospace; border-radius: 4px;
    max-width: 340px;
  }
</style>
'''

JS_BLOCK = r'''
<script id="jarvisAllPhasesJS">
(() => {
  const UPG = 'http://127.0.0.1:8096';
  let pendingFile = null;
  let ringManual = false;
  let ringAutoOn = false;
  let brightnessBoosted = false;
  const lumCanvas = document.createElement('canvas');
  lumCanvas.width = 32; lumCanvas.height = 24;
  const lumCtx = lumCanvas.getContext('2d', { willReadFrequently: true });

  const addHTML = (html) => {
    const d = document.createElement('div');
    d.innerHTML = html;
    while (d.firstChild) document.body.appendChild(d.firstChild);
  };

  addHTML(`
    <div id="ringLightOverlay"></div>
    <div id="juDropOverlay">DROP IMAGE OR PDF FOR JARVIS</div>
    <div id="juToast"></div>

    <div id="jarvisUpgradeBar">
      <select id="juProvider" class="ju-select" title="AI Engine Router (Phase 2 #14)">
        <option value="auto">AI: AUTO</option>
        <option value="local">AI: LOCAL</option>
        <option value="gemini">AI: GEMINI</option>
        <option value="claude">AI: CLAUDE</option>
      </select>
      <button class="ju-btn" id="juBtnAudio">AUDIO</button>
      <button class="ju-btn" id="juBtnBrief">BRIEF</button>
      <button class="ju-btn" id="juBtnMacros">MACROS</button>
      <button class="ju-btn" id="juBtnCall">CALL</button>
      <button class="ju-btn" id="juBtnRec">REC</button>
      <button class="ju-btn green" id="juBtn3D">4 3D LAB</button>
      <button class="ju-btn amber" id="juBtnYT">YT</button>
      <button class="ju-btn" id="juBtnRing" title="Dark-room Ring Light">RING</button>
      <button class="ju-btn" id="juBtnFull" title="Toggle Fullscreen">FULL</button>
    </div>

    <button id="juAttachBtn" title="Attach image or PDF (or paste Ctrl+V)">+ FILE</button>
    <input id="juFileInput" type="file" accept="image/*,.pdf,.txt,.md,.py" style="display:none;" />
    <div id="juAttachTray">
      <span id="juAttachName"></span>
      <button class="ju-btn green" id="juAttachSend">ANALYZE</button>
      <button class="ju-btn amber" id="juAttachClear">✕</button>
    </div>

    <div id="juDrawer" class="ju-drawer">
      <div class="ju-drawer-hdr"><span id="juDrawerTitle">PANEL</span><button class="ju-btn" id="juDrawerClose">✕</button></div>
      <div id="juDrawerBody" class="ju-drawer-body"></div>
    </div>

    <div id="ju3dModal">
      <div class="ju-drawer-hdr">
        <span>JARVIS // 3D HOLOGRAM LAB (THREE.JS)</span>
        <div style="display:flex; gap:6px;">
          <button class="ju-btn green" id="ju3dPopout">POP OUT</button>
          <button class="ju-btn amber" id="ju3dClose">✕ CLOSE</button>
        </div>
      </div>
      <iframe id="ju3dFrame" src="about:blank"></iframe>
    </div>
  `);

  function toast(msg, ms = 3200) {
    const el = document.getElementById('juToast');
    el.textContent = msg;
    el.style.display = 'block';
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.style.display = 'none'; }, ms);
  }
  const escapeHtml = (s) => String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  const apiGet = async (path) => (await fetch(UPG + path)).json();
  const apiPost = async (path, body) => (await fetch(UPG + path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
  })).json();

  function openDrawer(title, html) {
    document.getElementById('juDrawerTitle').textContent = title;
    document.getElementById('juDrawerBody').innerHTML = html;
    document.getElementById('juDrawer').classList.add('show');
  }
  document.getElementById('juDrawerClose').onclick = () => document.getElementById('juDrawer').classList.remove('show');

  function showReply(text, meta) {
    if (typeof window.appendAssistantResponse === 'function') {
      window.appendAssistantResponse(text, meta || 'JARVIS', true);
    } else {
      openDrawer(meta || 'RESPONSE', `<div class="ju-card"><pre style="white-space:pre-wrap;font-size:11px;">${escapeHtml(text)}</pre></div>`);
    }
  }

  document.getElementById('juBtnFull').onclick = () => {
    if (!document.fullscreenElement) document.documentElement.requestFullscreen?.().catch(() => {});
    else document.exitFullscreen?.().catch(() => {});
  };

  function setRing(on, reason) {
    document.getElementById('ringLightOverlay').classList.toggle('on', on);
    document.getElementById('juBtnRing').classList.toggle('active', on);
    if (on && !brightnessBoosted) {
      brightnessBoosted = true;
      apiPost('/hud/brightness', { level: 100, save_previous: true }).catch(() => {});
      if (reason) toast(`Ring light ON (${reason})`);
    } else if (!on && brightnessBoosted) {
      brightnessBoosted = false;
      apiPost('/hud/brightness', { restore: true }).catch(() => {});
    }
  }
  document.getElementById('juBtnRing').onclick = () => {
    ringManual = !ringManual;
    setRing(ringManual || ringAutoOn, ringManual ? 'manual' : '');
  };
  setInterval(() => {
    const v = document.getElementById('camVideo');
    if (!v || !v.srcObject || v.readyState < 2) {
      if (ringAutoOn) { ringAutoOn = false; if (!ringManual) setRing(false); }
      return;
    }
    try {
      lumCtx.drawImage(v, 0, 0, 32, 24);
      const data = lumCtx.getImageData(0, 0, 32, 24).data;
      let sum = 0; const n = data.length / 4;
      for (let i = 0; i < data.length; i += 4) sum += 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
      const avg = sum / n;
      if (avg < 46 && !ringAutoOn) { ringAutoOn = true; setRing(true, 'dark room detected'); }
      else if (avg > 125 && ringAutoOn) { ringAutoOn = false; if (!ringManual) setRing(false); }
    } catch {}
  }, 850);

  function stageFile(file) {
    if (!file) return;
    pendingFile = file;
    document.getElementById('juAttachName').textContent = `ATTACHED: ${file.name || 'clipboard.png'} (${Math.round(file.size/1024)} KB)`;
    document.getElementById('juAttachTray').classList.add('show');
    toast('File ready — enter prompt (optional) & click ANALYZE');
  }
  document.getElementById('juAttachBtn').onclick = () => document.getElementById('juFileInput').click();
  document.getElementById('juFileInput').onchange = (e) => stageFile(e.target.files?.[0]);
  document.getElementById('juAttachClear').onclick = () => {
    pendingFile = null; document.getElementById('juFileInput').value = '';
    document.getElementById('juAttachTray').classList.remove('show');
  };
  document.getElementById('juAttachSend').onclick = async () => {
    if (!pendingFile) return;
    const f = pendingFile;
    const prompt = (document.getElementById('cmdInput')?.value || '').trim();
    const provider = document.getElementById('juProvider').value;
    toast(`Uploading ${f.name}...`, 6000);
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const res = await apiPost('/hud/upload_and_ask', {
          filename: f.name || 'clipboard.png',
          mime_type: f.type || '',
          data_base64: reader.result,
          prompt, provider,
        });
        if (res.ok) {
          showReply(res.reply_with_citations || res.reply || '', `JARVIS // ${String(res.provider || 'AI').toUpperCase()} (${f.name})`);
          document.getElementById('juAttachClear').click();
        } else {
          toast('Upload failed: ' + (res.error || 'unknown'), 5000);
        }
      } catch (e) { toast('Upgrades server (:8096) offline: ' + e.message, 5000); }
    };
    reader.readAsDataURL(f);
  };
  window.addEventListener('paste', (e) => {
    const items = e.clipboardData?.items || [];
    for (const it of items) {
      if (it.kind === 'file') { const f = it.getAsFile(); if (f) { stageFile(f); break; } }
    }
  });
  window.addEventListener('dragover', (e) => { e.preventDefault(); document.getElementById('juDropOverlay').classList.add('show'); });
  window.addEventListener('dragleave', (e) => { if (e.target === document.getElementById('juDropOverlay')) e.target.classList.remove('show'); });
  window.addEventListener('drop', (e) => {
    e.preventDefault(); document.getElementById('juDropOverlay').classList.remove('show');
    const f = e.dataTransfer?.files?.[0]; if (f) stageFile(f);
  });

  document.getElementById('juBtnAudio').onclick = async () => {
    openDrawer('VOLUME PRESETS', '<div class="ju-card">Loading audio state...</div>');
    try {
      const st = await apiGet('/hud/audio');
      const presetBtns = Object.entries(st.presets || {}).map(([k, v]) =>
        `<button class="ju-btn ${st.active_preset === k ? 'active' : ''}" data-preset="${escapeHtml(k)}">${escapeHtml(v.label || k)} (M:${v.master ?? '-'})</button>`
      ).join(' ');
      const sessions = (st.sessions || []).map((s) =>
        `<div style="display:flex;justify-content:space-between;margin:3px 0;"><span>${escapeHtml(s.app)}</span><span>${s.volume}%</span></div>`
      ).join('') || '<div>No active sessions</div>';
      openDrawer('VOLUME PRESETS', `
        <div class="ju-card"><h4>MASTER: ${st.master ?? '--'}%</h4><div style="display:flex;flex-wrap:wrap;gap:5px;">${presetBtns}</div></div>
        <div class="ju-card"><h4>ACTIVE APPS</h4>${sessions}</div>
        ${st.error ? `<div class="ju-card" style="color:#f59e0b;">${escapeHtml(st.error)}</div>` : ''}
      `);
      document.querySelectorAll('[data-preset]').forEach((b) => {
        b.onclick = async () => {
          const r = await apiPost('/hud/audio/preset', { preset: b.dataset.preset });
          toast(r.ok ? `Preset applied: ${b.dataset.preset}` : `Audio error: ${r.error}`);
          document.getElementById('juBtnAudio').click();
        };
      });
    } catch (e) { openDrawer('VOLUME PRESETS', `<div class="ju-card">Upgrades server (:8096) offline: ${escapeHtml(e.message)}</div>`); }
  };

  async function loadBriefing(force = false) {
    openDrawer('DAILY BRIEFING', '<div class="ju-card">Fetching calendar &amp; unread mail...</div>');
    try {
      const b = await apiGet('/hud/briefing' + (force ? '?force=1' : ''));
      const evHtml = (b.events || []).map((e) => `<div style="margin:4px 0;"><b>${escapeHtml(e.time)}</b> ${escapeHtml(e.title)}</div>`).join('') || '<div>No events today (or connect Google OAuth).</div>';
      const mlHtml = (b.emails || []).map((m) => `<div style="margin:6px 0;border-bottom:1px solid rgba(56,243,255,0.14);padding-bottom:4px;"><div style="color:#6ee7b7;">${escapeHtml(m.subject)}</div><div style="opacity:0.75;font-size:10px;">${escapeHtml(m.from)}</div></div>`).join('') || '<div>No unread emails.</div>';
      openDrawer(`BRIEFING // ${b.date || ''}`, `
        <div class="ju-card"><h4>TODAY'S CALENDAR</h4>${evHtml}</div>
        <div class="ju-card"><h4>UNREAD MAIL</h4>${mlHtml}</div>
        <button class="ju-btn green" id="juBriefRefresh">REFRESH</button>
      `);
      document.getElementById('juBriefRefresh').onclick = () => loadBriefing(true);
    } catch (e) { openDrawer('DAILY BRIEFING', `<div class="ju-card">${escapeHtml(e.message)}</div>`); }
  }
  document.getElementById('juBtnBrief').onclick = () => loadBriefing(false);

  document.getElementById('juBtnMacros').onclick = async () => {
    try {
      const r = await apiGet('/hud/macros');
      const cards = Object.entries(r.macros || {}).map(([k, v]) => `
        <div class="ju-card">
          <h4>${escapeHtml(v.label || k)}</h4>
          <div style="opacity:0.8;margin-bottom:5px;">${escapeHtml(v.description || '')}</div>
          <button class="ju-btn green" data-macro="${escapeHtml(k)}">RUN MACRO</button>
        </div>`).join('');
      openDrawer('WORKSPACE MACROS', cards);
      document.querySelectorAll('[data-macro]').forEach((b) => {
        b.onclick = async () => {
          const res = await apiPost('/hud/macro', { macro: b.dataset.macro });
          toast(res.ok ? `Macro '${b.dataset.macro}' executed` : `Macro error: ${res.error}`);
        };
      });
    } catch (e) { openDrawer('WORKSPACE MACROS', `<div class="ju-card">${escapeHtml(e.message)}</div>`); }
  };

  document.getElementById('juBtnCall').onclick = () => {
    openDrawer('WHATSAPP CALL', `
      <div class="ju-card">
        <input id="juCallQuery" class="ju-input" placeholder="Contact name or alias (e.g. mother)" />
        <div style="display:flex;gap:6px;">
          <button class="ju-btn" id="juCallPreview">FIND CONTACT</button>
          <button class="ju-btn amber" id="juCallVideo">FIND (VIDEO)</button>
        </div>
        <div id="juCallRes" style="margin-top:8px;"></div>
      </div>
    `);
    const doLookup = async (video) => {
      const q = document.getElementById('juCallQuery').value.trim();
      if (!q) return;
      const r = await apiPost('/hud/whatsapp_call', { contact: q, video, dry_run: true });
      const box = document.getElementById('juCallRes');
      if (!r.ok) { box.innerHTML = `<div style="color:#f59e0b;">${escapeHtml(r.error)}</div>`; return; }
      box.innerHTML = `
        <div style="color:#6ee7b7;margin-bottom:6px;">MATCH: <b>${escapeHtml(r.selected.name)}</b><br/>+${escapeHtml(r.selected.phone)}</div>
        <button class="ju-btn green" id="juCallConfirm">CONFIRM &amp; DIAL</button>
      `;
      document.getElementById('juCallConfirm').onclick = async () => {
        const go = await apiPost('/hud/whatsapp_call', { contact: q, video, dry_run: false });
        toast(go.ok ? `Dialing ${r.selected.name}...` : (go.error || 'Call failed'), 5000);
      };
    };
    document.getElementById('juCallPreview').onclick = () => doLookup(false);
    document.getElementById('juCallVideo').onclick = () => doLookup(true);
  };

  document.getElementById('juBtnRec').onclick = async () => {
    try {
      const s = await apiGet('/hud/recorder');
      openDrawer('GAME RECORDER (OBS)', `
        <div class="ju-card">
          <div>OBS: <b>${s.obs_online ? 'ONLINE' : 'OFFLINE'}</b></div>
          <div>RECORDING: <b>${s.recording ? 'ACTIVE' : 'IDLE'}</b></div>
          <div>FFMPEG: <b>${s.ffmpeg_available ? 'READY' : 'MISSING'}</b></div>
          <div style="display:flex;flex-wrap:wrap;gap:5px;margin-top:8px;">
            <button class="ju-btn green" id="juRecStart">START</button>
            <button class="ju-btn amber" id="juRecStop">STOP</button>
            <button class="ju-btn" id="juRecReplay">SAVE REPLAY</button>
          </div>
        </div>
      `);
      document.getElementById('juRecStart').onclick = async () => { const r = await apiPost('/hud/recorder', { action: 'start' }); toast(r.ok ? 'OBS recording started' : r.error); };
      document.getElementById('juRecStop').onclick = async () => { const r = await apiPost('/hud/recorder', { action: 'stop' }); toast(r.ok ? `Saved: ${r.output_path || 'OK'}` : r.error, 5000); };
      document.getElementById('juRecReplay').onclick = async () => { const r = await apiPost('/hud/recorder', { action: 'save_replay' }); toast(r.ok ? 'Replay saved!' : r.error); };
    } catch (e) { openDrawer('GAME RECORDER', `<div class="ju-card">${escapeHtml(e.message)}</div>`); }
  };

  function open3D(model = 'roboarm') {
    const url = `${UPG}/hud/3d?model=${encodeURIComponent(model)}`;
    document.getElementById('ju3dFrame').src = url;
    document.getElementById('ju3dModal').classList.add('show');
    document.getElementById('ju3dPopout').onclick = () => window.open(url, '_blank');
  }
  document.getElementById('juBtn3D').onclick = () => open3D('roboarm');
  document.getElementById('ju3dClose').onclick = () => {
    document.getElementById('ju3dModal').classList.remove('show');
    document.getElementById('ju3dFrame').src = 'about:blank';
  };
  window.jarvisOpen3D = open3D;

  async function loadYT() {
    try {
      const r = await apiGet('/hud/youtube/queue');
      const items = (r.queue || []).map((q) => `
        <div class="ju-card">
          <h4>[${escapeHtml(q.status)}] ${escapeHtml(q.title)}</h4>
          <div style="opacity:0.75;margin-bottom:4px;">Privacy: ${escapeHtml(q.privacy_status)} | ${escapeHtml(q.created_at)}</div>
          ${q.status === 'PENDING_APPROVAL' ? `
            <button class="ju-btn green" data-yt-ok="${escapeHtml(q.id)}">APPROVE &amp; UPLOAD</button>
            <button class="ju-btn amber" data-yt-no="${escapeHtml(q.id)}">REJECT</button>
          ` : (q.youtube_url ? `<a href="${escapeHtml(q.youtube_url)}" target="_blank" style="color:#38f3ff;">${escapeHtml(q.youtube_url)}</a>` : '')}
        </div>`).join('') || '<div class="ju-card">No videos queued yet.</div>';
      openDrawer('YOUTUBE UPLOAD QUEUE', `
        <div class="ju-card">
          <h4>QUEUE NEW DRAFT</h4>
          <input id="juYtPath" class="ju-input" placeholder="C:\\path\\to\\video.mp4" />
          <input id="juYtTopic" class="ju-input" placeholder="Topic / caption notes" />
          <select id="juYtPriv" class="ju-select" style="width:100%;margin-bottom:6px;">
            <option value="unlisted">unlisted (safe default)</option>
            <option value="private">private</option>
            <option value="public">public</option>
          </select>
          <button class="ju-btn green" id="juYtDraft">CREATE DRAFT</button>
        </div>
        ${items}
      `);
      document.getElementById('juYtDraft').onclick = async () => {
        const res = await apiPost('/hud/youtube/draft', {
          video_path: document.getElementById('juYtPath').value.trim(),
          topic_hint: document.getElementById('juYtTopic').value.trim(),
          privacy: document.getElementById('juYtPriv').value,
        });
        toast(res.ok ? 'Draft queued (awaiting approval)' : res.error, 4500);
        loadYT();
      };
      document.querySelectorAll('[data-yt-ok]').forEach((b) => {
        b.onclick = async () => {
          const res = await apiPost('/hud/youtube/approve', { id: b.dataset.ytOk, approved: true });
          toast(res.ok ? `Uploaded: ${res.draft?.youtube_url}` : res.error, 6000);
          loadYT();
        };
      });
      document.querySelectorAll('[data-yt-no]').forEach((b) => {
        b.onclick = async () => { await apiPost('/hud/youtube/reject', { id: b.dataset.ytNo }); loadYT(); };
      });
    } catch (e) { openDrawer('YOUTUBE QUEUE', `<div class="ju-card">${escapeHtml(e.message)}</div>`); }
  }
  document.getElementById('juBtnYT').onclick = loadYT;

  // Listen for bridge spawn_3d / open_briefing push messages independently
  function watchBridge() {
    try {
      const ws = new WebSocket('ws://127.0.0.1:8765');
      ws.onmessage = (ev) => {
        try {
          const m = JSON.parse(ev.data);
          if (m.type === 'spawn_3d') open3D(m.model || 'roboarm');
          else if (m.type === 'open_briefing') loadBriefing(false);
        } catch {}
      };
      ws.onclose = () => setTimeout(watchBridge, 4000);
    } catch { setTimeout(watchBridge, 4000); }
  }
  watchBridge();

  const sp = new URLSearchParams(window.location.search);
  if (sp.get('briefing') === '1') setTimeout(() => loadBriefing(false), 1200);
  if (sp.get('lab3d') === '1') setTimeout(() => open3D(sp.get('model') || 'roboarm'), 1200);
})();
</script>
'''

def patch_hud(hud_path: Path) -> str:
    if not hud_path.exists():
        raise FileNotFoundError(f"HUD file not found: {hud_path}")
    html = hud_path.read_text(encoding="utf-8")
    if 'id="jarvisAllPhasesJS"' in html and 'id="jarvisAllPhasesCSS"' in html:
        return "already_patched"

    backup = hud_path.with_suffix(hud_path.suffix + ".pre_allphases.bak")
    if not backup.exists():
        shutil.copy2(hud_path, backup)

    if 'id="jarvisAllPhasesCSS"' not in html:
        if "</head>" in html:
            html = html.replace("</head>", CSS_BLOCK + "\n</head>", 1)
        elif "</style>" in html:
            html = html.replace("</style>", "</style>\n" + CSS_BLOCK, 1)
        else:
            html = CSS_BLOCK + "\n" + html

    if 'id="jarvisAllPhasesJS"' not in html:
        if "</body>" in html:
            html = html.replace("</body>", JS_BLOCK + "\n</body>", 1)
        else:
            html = html + "\n" + JS_BLOCK

    hud_path.write_text(html, encoding="utf-8")
    return "patched"

if __name__ == "__main__":
    default_hud = Path(__file__).resolve().parent / "hud" / "jarvis_hud.html"
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else default_hud
    status = patch_hud(target)
    print(f"[OK] {target} -> {status}")
