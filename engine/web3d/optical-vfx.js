/**
 * The Seed Web3D Engine — Optical HUD VFX Engine (MIT)
 *
 * 1. Polygon Shatter Click Burst (0% idle CPU/GPU — RAF runs only while shards are alive).
 * 2. Floating Double-Diamond Status Cursor (emerald safe-zone -> amber active hover).
 * 3. Horizontal Light-Beam System Announcement Toast.
 */

const PALETTES = {
  amber: ['#F5A623', '#FFD980', '#F8FAFC', '#C9A96E'],
  emerald: ['#34E0A1', '#7CEEFF', '#F8FAFC', '#A7F3D0'],
  ruby: ['#E13D52', '#FF8DA1', '#F8FAFC', '#F5A623']
};

export function initOpticalVfx() {
  const prefersReduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  const isTouch = window.matchMedia?.('(pointer: coarse)').matches;

  const canvas = document.createElement('canvas');
  canvas.id = 'seed-vfx-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.appendChild(canvas);
  const ctx = canvas.getContext('2d');

  let dpr = Math.min(window.devicePixelRatio || 1, 2);
  function resize() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  resize();
  const controller = new AbortController();
  const options = { passive: true, signal: controller.signal };
  window.addEventListener('resize', resize, options);

  const shards = [];
  let rafId = null;

  function renderShards() {
    ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
    for (let i = shards.length - 1; i >= 0; i--) {
      const s = shards[i];
      s.life += 0.018;
      if (s.life >= 1) {
        shards.splice(i, 1);
        continue;
      }
      s.x += s.vx;
      s.y += s.vy;
      s.vx *= 0.965;
      s.vy = s.vy * 0.96 - 0.06;
      s.rot += s.vrot;
      s.tilt += s.vtilt;

      const alpha = (1 - s.life) * (1 - s.life) * 0.92;
      ctx.save();
      ctx.translate(s.x, s.y);
      ctx.rotate(s.rot);
      ctx.scale(Math.cos(s.tilt), 1);
      ctx.globalAlpha = alpha;
      ctx.beginPath();
      ctx.moveTo(0, -s.size);
      ctx.lineTo(s.size * 0.82, s.size * 0.65);
      ctx.lineTo(-s.size * 0.68, s.size * 0.45);
      ctx.closePath();
      ctx.fillStyle = s.color;
      ctx.fill();
      ctx.lineWidth = 0.85;
      ctx.strokeStyle = 'rgba(255,255,255,0.85)';
      ctx.stroke();
      ctx.restore();
    }
    if (shards.length > 0) rafId = requestAnimationFrame(renderShards);
    else rafId = null;
  }

  function spawnPolygonShatter(x, y, theme = 'amber', count = 16) {
    if (prefersReduced || controller.signal.aborted) return;
    const cols = typeof theme === 'string' && Object.hasOwn(PALETTES, theme) ? PALETTES[theme] : PALETTES.amber;
    for (let i = 0; i < count; i++) {
      const ang = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.45;
      const spd = 1.6 + Math.random() * 4.2;
      shards.push({
        x: x + (Math.random() - 0.5) * 8,
        y: y + (Math.random() - 0.5) * 8,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd - 1.1,
        size: 3.5 + Math.random() * 5.8,
        rot: Math.random() * Math.PI * 2,
        vrot: (Math.random() - 0.5) * 0.16,
        tilt: Math.random() * Math.PI,
        vtilt: 0.08 + Math.random() * 0.14,
        color: cols[i % cols.length],
        life: 0
      });
    }
    if (rafId === null) rafId = requestAnimationFrame(renderShards);
  }

  document.addEventListener('pointerdown', (e) => {
    const el = e.target && e.target.nodeType === 1 ? e.target : e.target?.parentElement;
    const target = el?.closest?.('a, button, summary');
    if (!target) return;
    spawnPolygonShatter(e.clientX, e.clientY, target.dataset.vfxTheme || 'amber', 16);
  }, options);

  let cursorEl;
  let cursorFrame = null;
  if (!prefersReduced && !isTouch) {
    cursorEl = document.createElement('div');
    cursorEl.className = 'seed-cursor';
    cursorEl.setAttribute('aria-hidden', 'true');
    cursorEl.innerHTML = '<span class="seed-cursor-outer"></span><span class="seed-cursor-inner"></span>';
    document.body.appendChild(cursorEl);

    let tx = -100, ty = -100, cx = -100, cy = -100, visible = false;
    window.addEventListener('pointermove', (e) => {
      tx = e.clientX; ty = e.clientY;
      if (!visible) { cx = tx; cy = ty; visible = true; cursorEl.classList.add('visible'); }
      const el = e.target && e.target.nodeType === 1 ? e.target : e.target?.parentElement;
      cursorEl.classList.toggle('hovering', !!el?.closest?.('a, button, input, summary'));
      if (cursorFrame === null) cursorFrame = requestAnimationFrame(anim);
    }, options);
    document.addEventListener('mouseleave', () => {
      visible = false;
      cursorEl.classList.remove('visible');
      if (cursorFrame !== null) cancelAnimationFrame(cursorFrame);
      cursorFrame = null;
    }, options);

    function anim() {
      cx += (tx - cx) * 0.24;
      cy += (ty - cy) * 0.24;
      const settled = Math.abs(tx - cx) < 0.05 && Math.abs(ty - cy) < 0.05;
      if (settled) { cx = tx; cy = ty; }
      cursorEl.style.transform = `translate3d(${cx.toFixed(1)}px, ${cy.toFixed(1)}px, 0)`;
      cursorFrame = settled ? null : requestAnimationFrame(anim);
    }
  }

  function dispose() {
    if (controller.signal.aborted) return;
    controller.abort();
    if (rafId !== null) cancelAnimationFrame(rafId);
    if (cursorFrame !== null) cancelAnimationFrame(cursorFrame);
    shards.length = 0;
    cursorEl?.remove();
    canvas.remove();
  }

  return { spawnPolygonShatter, dispose };
}
