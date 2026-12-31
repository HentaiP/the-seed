/**
 * The Seed Web3D Engine — Zero-Dependency Full-Dive Account Login & Sensory Sync Overlay (MIT)
 *
 * 100% trademark-free universal virtual world entry module for any Seed World-Pack.
 * Works in any browser 3D / WebGL / WebGPU / 2D world without competing for a WebGL context.
 *
 * Features:
 *  1. Pure luminous white optical void (#F6F9FD) with 60fps prismatic rings & light streaks.
 *  2. Five-Sense Optical Calibration (TOUCH / SIGHT / HEARING / TASTE / SMELL -> OK)
 *     aligned with kernel/sensory-bus.schema.yaml + synthesized Web Audio crystalline chimes.
 *  3. Translucent Neural OS Account Login Glass Panel:
 *     - Auto mode (`allowCustomId: false`): Auto-types Avatar ID + masked credential -> AUTHENTICATED -> DIVE START!
 *     - Interactive mode (`allowCustomId: true`): Lets players enter their own Avatar ID (persisted in localStorage
 *       as `seed_avatar_id` across connected World-Packs) before diving in.
 *  4. Customizable World & Zone reveal banner.
 *
 * Quickstart:
 *   import { launchSeedDiveLogin } from './engine/web3d/dive-login.js';
 *   launchSeedDiveLogin({ zoneCode: 'ZONE 001', worldTitle: 'Emerald Frontier', allowCustomId: true });
 */

const STYLE_ID = 'the-seed-dive-login-style';

const SENSES = [
  { key: 'TOUCH',   label: 'Tactile Bus Sync',   color: '#0ea5e9', freq: 1046.50 },
  { key: 'SIGHT',   label: 'Optical Calibration', color: '#10b981', freq: 1174.66 },
  { key: 'HEARING', label: 'Spatial Audio Lock',  color: '#f43f5e', freq: 1318.51 },
  { key: 'TASTE',   label: 'Gustatory Signal',    color: '#f59e0b', freq: 1567.98 },
  { key: 'SMELL',   label: 'Ambient Olfactory',   color: '#8b5cf6', freq: 1760.00 }
];

const PALETTE = ['#0ea5e9', '#10b981', '#f43f5e', '#f59e0b', '#6366f1', '#ec4899', '#38bdf8', '#84cc16'];

function injectStyles() {
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = `
    .seed-dl-overlay {
      position: fixed; inset: 0; z-index: 99990;
      background: #f6f9fd; opacity: 0; pointer-events: none;
      transition: opacity 0.42s ease;
      font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
      user-select: none;
    }
    .seed-dl-overlay.active { opacity: 1; pointer-events: auto; }
    .seed-dl-canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }

    .seed-dl-senses {
      position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
      width: min(390px, calc(100vw - 48px));
      display: flex; flex-direction: column; gap: 10px; z-index: 2;
      transition: opacity 0.34s ease, transform 0.34s ease;
    }
    .seed-dl-senses.fade-out { opacity: 0; transform: translate(-50%, -56%) scale(0.96); pointer-events: none; }
    .seed-dl-sense-row {
      display: flex; align-items: center; gap: 12px; padding: 9px 16px;
      background: rgba(255, 255, 255, 0.84); border: 1px solid rgba(15, 23, 42, 0.08);
      backdrop-filter: blur(12px); box-shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
      opacity: 0; transform: translateY(8px);
      transition: opacity 0.24s ease, transform 0.24s cubic-bezier(0.16, 1, 0.3, 1);
    }
    .seed-dl-sense-row.locked { opacity: 1; transform: translateY(0); }
    .seed-dl-dot { width: 7px; height: 7px; border-radius: 50%; flex: 0 0 auto; }
    .seed-dl-key { font-size: 11px; font-weight: 700; letter-spacing: 0.16em; color: #0f172a; min-width: 72px; }
    .seed-dl-desc { font-size: 11.5px; color: #475569; flex: 1; }
    .seed-dl-ok {
      font-size: 11px; font-weight: 700; letter-spacing: 0.14em; color: #059669;
      padding: 2px 7px; border: 1px solid rgba(5, 150, 105, 0.35); background: rgba(16, 185, 129, 0.08);
    }

    .seed-dl-login {
      position: absolute; left: 50%; top: 50%; transform: translate(-50%, -44%) scale(0.94);
      width: min(376px, 88vw); padding: 22px 24px 20px; z-index: 4;
      background: rgba(255, 255, 255, 0.88);
      border: 1px solid rgba(16, 185, 129, 0.42); border-top: 2.5px solid #10b981;
      box-shadow: 0 18px 54px rgba(16, 185, 129, 0.14), inset 0 1px 0 rgba(255, 255, 255, 0.94);
      backdrop-filter: blur(14px); color: #0f172a;
      opacity: 0; pointer-events: none;
      transition: opacity 0.28s ease, transform 0.36s cubic-bezier(0.22, 1, 0.36, 1);
    }
    .seed-dl-login.show { opacity: 1; transform: translate(-50%, -50%) scale(1); pointer-events: auto; }
    .seed-dl-login-head {
      display: flex; justify-content: space-between; font-size: 9.5px; letter-spacing: 0.16em;
      color: #059669; margin-bottom: 14px; padding-bottom: 8px;
      border-bottom: 1px solid rgba(16, 185, 129, 0.22);
    }
    .seed-dl-login-row {
      display: flex; align-items: center; gap: 10px; margin-bottom: 10px;
      font-size: 12px; letter-spacing: 0.14em;
    }
    .seed-dl-login-lbl { width: 42px; color: #64748b; font-weight: 700; }
    .seed-dl-login-val, .seed-dl-login-input {
      flex: 1; padding: 6px 10px; background: rgba(241, 245, 249, 0.92);
      border: 1px solid rgba(148, 163, 184, 0.45); color: #0f172a;
      font-family: inherit; font-size: 12.5px; font-weight: 700; letter-spacing: 0.14em;
      min-height: 30px; box-sizing: border-box; outline: none;
    }
    .seed-dl-login-input:focus { border-color: #10b981; background: #ffffff; }
    .seed-dl-login-btn {
      width: 100%; margin-top: 8px; padding: 9px 14px; cursor: pointer;
      background: linear-gradient(135deg, #10b981, #0ea5e9); color: #ffffff;
      border: none; font-family: inherit; font-size: 11.5px; font-weight: 700;
      letter-spacing: 0.22em; transition: filter 0.2s, transform 0.15s;
    }
    .seed-dl-login-btn:hover { filter: brightness(1.06); transform: translateY(-1px); }
    .seed-dl-login-status {
      margin-top: 10px; font-size: 10px; letter-spacing: 0.18em; text-align: center;
      color: #64748b; transition: color 0.2s ease;
    }
    .seed-dl-login-status.ok { color: #059669; font-weight: 700; }

    .seed-dl-banner {
      position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%) scale(0.94);
      text-align: center; z-index: 3; opacity: 0; pointer-events: none;
      transition: opacity 0.32s ease, transform 0.45s cubic-bezier(0.16, 1, 0.3, 1);
    }
    .seed-dl-banner.show { opacity: 1; transform: translate(-50%, -50%) scale(1); }
    .seed-dl-banner-title {
      font-family: Georgia, serif; font-size: clamp(30px, 5vw, 54px);
      font-weight: 700; letter-spacing: 0.34em; color: #0f172a;
      text-shadow: 0 0 28px rgba(255, 255, 255, 0.96); padding-left: 0.34em;
    }
    .seed-dl-banner-sub { font-size: 10.5px; letter-spacing: 0.26em; color: #475569; margin-top: 8px; }

    .seed-dl-welcome {
      position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
      text-align: center; z-index: 5; opacity: 0; pointer-events: none;
      transition: opacity 0.35s ease;
    }
    .seed-dl-welcome.show { opacity: 1; }
    .seed-dl-welcome-eyebrow { font-size: 11px; letter-spacing: 0.28em; color: #b08a47; margin-bottom: 10px; }
    .seed-dl-welcome-title {
      font-family: Georgia, serif; font-size: clamp(24px, 4vw, 44px);
      font-weight: 700; letter-spacing: 0.18em; color: #0f172a; white-space: nowrap;
    }
    .seed-dl-welcome-line {
      width: 140px; height: 1px; margin: 14px auto;
      background: linear-gradient(90deg, transparent, #10b981, transparent);
    }
    .seed-dl-welcome-zone { font-size: 11.5px; letter-spacing: 0.22em; color: #475569; }

    .seed-dl-skip {
      position: absolute; bottom: 24px; right: 28px; z-index: 6;
      font-family: inherit; font-size: 10.5px; letter-spacing: 0.16em;
      color: #475569; background: rgba(255, 255, 255, 0.8);
      border: 1px solid rgba(15, 23, 42, 0.14); padding: 6px 14px;
      cursor: pointer; backdrop-filter: blur(8px);
    }
    .seed-dl-skip:hover { color: #0f172a; border-color: #0f172a; }
  `;
  document.head.appendChild(style);
}

function createAudio(muted) {
  let ctx = null;
  function ensure() {
    if (muted) return null;
    if (!ctx) {
      const Ctor = window.AudioContext || window.webkitAudioContext;
      if (Ctor) {
        try { ctx = new Ctor(); } catch { ctx = null; }
      }
    }
    if (ctx && ctx.state === 'suspended') {
      try { ctx.resume(); } catch {}
    }
    return ctx;
  }
  return {
    chime(freq) {
      const c = ensure();
      if (!c) return;
      const t = c.currentTime;
      [1, 2].forEach((mult, idx) => {
        const osc = c.createOscillator();
        osc.type = idx === 0 ? 'sine' : 'triangle';
        osc.frequency.setValueAtTime(freq * mult, t);
        const g = c.createGain();
        g.gain.setValueAtTime(0.0008, t);
        g.gain.linearRampToValueAtTime(idx === 0 ? 0.08 : 0.024, t + 0.015);
        g.gain.exponentialRampToValueAtTime(0.0005, t + 0.42);
        osc.connect(g).connect(c.destination);
        osc.start(t);
        osc.stop(t + 0.45);
      });
    },
    whoosh() {
      const c = ensure();
      if (!c) return;
      const t = c.currentTime;
      const dur = 1.55;
      const buf = c.createBuffer(1, Math.floor(c.sampleRate * dur), c.sampleRate);
      const data = buf.getChannelData(0);
      for (let i = 0; i < data.length; i++) data[i] = Math.random() * 2 - 1;
      const src = c.createBufferSource();
      src.buffer = buf;
      const bp = c.createBiquadFilter();
      bp.type = 'bandpass';
      bp.frequency.setValueAtTime(280, t);
      bp.frequency.exponentialRampToValueAtTime(3400, t + 1.25);
      bp.Q.value = 2.5;
      const g = c.createGain();
      g.gain.setValueAtTime(0.001, t);
      g.gain.linearRampToValueAtTime(0.15, t + 1.05);
      g.gain.exponentialRampToValueAtTime(0.001, t + dur);
      src.connect(bp).connect(g).connect(c.destination);
      src.start(t);
    },
    close() {
      if (ctx) {
        try { ctx.close(); } catch {}
        ctx = null;
      }
    }
  };
}

function escapeHtml(str) {
  return String(str).replace(/[&<>"']/g, (m) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
}

export function launchSeedDiveLogin(options = {}) {
  injectStyles();

  const worldTitle = options.worldTitle || 'Emerald Frontier';
  const zoneCode = options.zoneCode || 'ZONE 001';
  const serverNode = options.serverNode || 'SEED-NODE-01';
  const eyebrow = options.eyebrow || 'WELCOME TO THE SEED NETWORK';
  const divePhrase = options.divePhrase || 'DIVE START';
  const allowCustomId = !!options.allowCustomId;

  let savedId = '';
  try { savedId = localStorage.getItem('seed_avatar_id') || ''; } catch {}
  let activeAvatarId = (options.avatarId || savedId || 'EXPLORER').toUpperCase().slice(0, 18);

  const audio = createAudio(!!options.muted);
  const overlay = document.createElement('div');
  overlay.className = 'seed-dl-overlay';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-label', 'The Seed Dive Login');

  const loginBody = allowCustomId
    ? `
      <div class="seed-dl-login-row">
        <span class="seed-dl-login-lbl">ID</span>
        <input class="seed-dl-login-input" id="seed-dl-id-input" type="text" maxlength="18" value="${escapeHtml(activeAvatarId)}" autocomplete="off" spellcheck="false" />
      </div>
      <div class="seed-dl-login-row">
        <span class="seed-dl-login-lbl">KEY</span>
        <div class="seed-dl-login-val">••••••••</div>
      </div>
      <button type="button" class="seed-dl-login-btn" id="seed-dl-submit">${escapeHtml(divePhrase)} ▸</button>
      <div class="seed-dl-login-status" id="seed-dl-status">ENTER AVATAR ID FOR ${escapeHtml(serverNode)}</div>
    `
    : `
      <div class="seed-dl-login-row">
        <span class="seed-dl-login-lbl">ID</span>
        <div class="seed-dl-login-val" id="seed-dl-id-val"></div>
      </div>
      <div class="seed-dl-login-row">
        <span class="seed-dl-login-lbl">KEY</span>
        <div class="seed-dl-login-val" id="seed-dl-pw-val"></div>
      </div>
      <div class="seed-dl-login-status" id="seed-dl-status">CONNECTING TO ${escapeHtml(serverNode)}...</div>
    `;

  overlay.innerHTML = `
    <canvas class="seed-dl-canvas"></canvas>
    <div class="seed-dl-senses">
      ${SENSES.map((s, idx) => `
        <div class="seed-dl-sense-row" data-idx="${idx}">
          <span class="seed-dl-dot" style="background:${s.color};box-shadow:0 0 10px ${s.color};"></span>
          <span class="seed-dl-key">${s.key}</span>
          <span class="seed-dl-desc">${s.label}</span>
          <span class="seed-dl-ok">OK</span>
        </div>
      `).join('')}
    </div>
    <div class="seed-dl-login">
      <div class="seed-dl-login-head">
        <span>SEED NEXUS OS // v1.0</span>
        <span>${escapeHtml(serverNode)}</span>
      </div>
      ${loginBody}
    </div>
    <div class="seed-dl-banner">
      <div class="seed-dl-banner-title">${escapeHtml(divePhrase)}</div>
      <div class="seed-dl-banner-sub">SENSORY BUS SYNCHRONIZATION</div>
    </div>
    <div class="seed-dl-welcome">
      <div class="seed-dl-welcome-eyebrow">${escapeHtml(eyebrow)}</div>
      <div class="seed-dl-welcome-title">${escapeHtml(worldTitle)}</div>
      <div class="seed-dl-welcome-line"></div>
      <div class="seed-dl-welcome-zone">${escapeHtml(zoneCode)} // ${escapeHtml(serverNode)}</div>
    </div>
    <button type="button" class="seed-dl-skip">SKIP ▸</button>
  `;

  document.body.appendChild(overlay);
  requestAnimationFrame(() => overlay.classList.add('active'));

  const canvas = overlay.querySelector('.seed-dl-canvas');
  const ctx = canvas.getContext('2d');
  const sensesEl = overlay.querySelector('.seed-dl-senses');
  const loginEl = overlay.querySelector('.seed-dl-login');
  const idValEl = overlay.querySelector('#seed-dl-id-val');
  const pwValEl = overlay.querySelector('#seed-dl-pw-val');
  const statusEl = overlay.querySelector('#seed-dl-status');
  const bannerEl = overlay.querySelector('.seed-dl-banner');
  const welcomeEl = overlay.querySelector('.seed-dl-welcome');
  const skipBtn = overlay.querySelector('.seed-dl-skip');

  let w = window.innerWidth;
  let h = window.innerHeight;
  const resize = () => {
    w = window.innerWidth;
    h = window.innerHeight;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  };
  resize();
  window.addEventListener('resize', resize);

  const bars = Array.from({ length: 150 }, (_, i) => ({
    ang: Math.random() * Math.PI * 2,
    rad: 2.6 + Math.pow(Math.random(), 0.72) * 16.5,
    z: -Math.random() * 210,
    wScale: 0.7 + Math.random() * 1.8,
    speedMult: 0.85 + Math.random() * 0.45,
    hex: PALETTE[i % PALETTE.length]
  }));
  const rings = Array.from({ length: 42 }, (_, i) => ({
    z: -8 - (i / 42) * 200,
    rad: 4.5 + Math.random() * 7.5,
    ox: (Math.random() - 0.5) * 3.0,
    oy: (Math.random() - 0.5) * 2.2,
    hex: PALETTE[(i * 3) % PALETTE.length]
  }));

  return new Promise((resolve) => {
    let rafId = 0;
    let finished = false;
    let phase = allowCustomId ? 'await_login' : 'sequence';
    let seqStart = performance.now();
    let whooshPlayed = false;
    let loginShown = false;
    let authBeeped = false;
    const triggeredSenses = new Set();

    const finish = (skipped = false) => {
      if (finished) return;
      finished = true;
      if (rafId) cancelAnimationFrame(rafId);
      window.removeEventListener('resize', resize);
      overlay.classList.remove('active');
      setTimeout(() => {
        overlay.remove();
        audio.close();
      }, 420);
      const result = { avatarId: activeAvatarId, skipped };
      try { options.onComplete?.(result); } catch {}
      resolve(result);
    };

    skipBtn.addEventListener('click', () => finish(true));

    if (allowCustomId) {
      loginEl.classList.add('show');
      const inputEl = overlay.querySelector('#seed-dl-id-input');
      const submitBtn = overlay.querySelector('#seed-dl-submit');
      const beginDive = () => {
        if (phase !== 'await_login') return;
        activeAvatarId = (inputEl.value.trim() || 'EXPLORER').toUpperCase().slice(0, 18);
        try { localStorage.setItem('seed_avatar_id', activeAvatarId); } catch {}
        statusEl.textContent = `AUTHENTICATED (${activeAvatarId}) // NEXUS LOCKED`;
        statusEl.classList.add('ok');
        audio.chime(2093.0);
        setTimeout(() => {
          loginEl.classList.remove('show');
          phase = 'sequence_after_login';
          seqStart = performance.now();
        }, 420);
      };
      submitBtn.addEventListener('click', beginDive);
      inputEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.isComposing) beginDive();
      });
      setTimeout(() => inputEl.focus(), 180);
    }

    function drawTunnel(accel, whiteOut) {
      ctx.fillStyle = '#f6f9fd';
      ctx.fillRect(0, 0, w, h);
      const cx = w * 0.5;
      const cy = h * 0.5;
      const fov = 320 + accel * 260;
      const speed = 15 + accel * 305;
      const dt = 1 / 60;

      for (let i = 0; i < rings.length; i++) {
        const r = rings[i];
        r.z += speed * 0.9 * dt;
        if (r.z > 4) r.z -= 200;
        const depth = Math.max(3, -r.z);
        ctx.strokeStyle = r.hex;
        ctx.globalAlpha = Math.min(0.42, 14 / depth);
        ctx.lineWidth = Math.max(1.2, 20 / depth);
        ctx.beginPath();
        ctx.arc(cx + (r.ox * fov) / depth, cy + (r.oy * fov) / depth, (r.rad * fov) / depth, 0, Math.PI * 2);
        ctx.stroke();
      }
      for (let i = 0; i < bars.length; i++) {
        const b = bars[i];
        b.z += speed * b.speedMult * dt;
        if (b.z > 4) b.z -= 210;
        const depth = Math.max(2, -b.z);
        const depth2 = depth + 16 + accel * 38;
        ctx.strokeStyle = b.hex;
        ctx.globalAlpha = Math.min(0.82, 22 / depth);
        ctx.lineWidth = Math.max(1.4, (26 / depth) * b.wScale);
        ctx.beginPath();
        ctx.moveTo(cx + (Math.cos(b.ang) * b.rad * fov) / depth, cy + (Math.sin(b.ang) * b.rad * fov) / depth);
        ctx.lineTo(cx + (Math.cos(b.ang) * b.rad * fov) / depth2, cy + (Math.sin(b.ang) * b.rad * fov) / depth2);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      if (whiteOut > 0.005) {
        ctx.fillStyle = `rgba(250, 253, 255, ${Math.min(1, whiteOut)})`;
        ctx.fillRect(0, 0, w, h);
      }
    }

    function tick(now) {
      if (finished) return;
      const elapsed = (now - seqStart) / 1000;
      if (phase === 'await_login') {
        drawTunnel(0.0, 0.0);
        rafId = requestAnimationFrame(tick);
        return;
      }
      const isInteractive = phase === 'sequence_after_login';
      const diveStart = isInteractive ? 1.45 : 2.35;
      const totalMs = isInteractive ? 3550 : 4550;

      SENSES.forEach((s, idx) => {
        if (elapsed >= 0.22 + idx * 0.21 && !triggeredSenses.has(idx)) {
          triggeredSenses.add(idx);
          const row = sensesEl.querySelector(`[data-idx="${idx}"]`);
          if (row) row.classList.add('locked');
          audio.chime(s.freq);
        }
      });

      if (!isInteractive) {
        if (elapsed >= 1.36 && !loginShown) {
          loginShown = true;
          sensesEl.classList.add('fade-out');
          loginEl.classList.add('show');
        }
        if (loginShown && elapsed < 2.50) {
          const pwText = '••••••••';
          if (idValEl) idValEl.textContent = activeAvatarId.slice(0, Math.min(activeAvatarId.length, Math.floor(Math.max(0, elapsed - 1.42) * 18)));
          if (pwValEl) pwValEl.textContent = pwText.slice(0, Math.min(pwText.length, Math.floor(Math.max(0, elapsed - 1.74) * 22)));
          if (elapsed >= 2.12 && !authBeeped) {
            authBeeped = true;
            statusEl.textContent = 'AUTHENTICATED // NEXUS LOCKED';
            statusEl.classList.add('ok');
            audio.chime(2093.0);
          }
        }
      } else if (elapsed >= 1.35) {
        sensesEl.classList.add('fade-out');
      }

      if (elapsed >= diveStart && !whooshPlayed) {
        whooshPlayed = true;
        loginEl.classList.remove('show');
        bannerEl.classList.add('show');
        audio.whoosh();
      }
      if (elapsed >= diveStart + 0.92) bannerEl.classList.remove('show');

      const diveT = Math.max(0, Math.min(1, (elapsed - (diveStart - 0.12)) / 1.45));
      const accel = Math.pow(diveT, 2.35);
      const whitePhase = Math.max(0, Math.min(1, (elapsed - (diveStart + 1.02)) / 0.42));
      drawTunnel(accel, whitePhase * whitePhase);

      if (elapsed >= diveStart + 1.18) welcomeEl.classList.add('show');
      if (elapsed * 1000 < totalMs) rafId = requestAnimationFrame(tick);
      else finish(false);
    }

    rafId = requestAnimationFrame(tick);
  });
}
