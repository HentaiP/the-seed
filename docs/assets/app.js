/**
 * The Seed — GitHub Pages Progressive Enhancement (v2)
 * All primary content, metrics, JSON-LD, RFCs, and commits are pre-rendered in static HTML
 * for Googlebot and AI search crawlers. This module adds:
 *   1. Real engine/web3d/optical-vfx.js click shatter burst (0% idle CPU/GPU)
 *   2. Real engine/web3d/dive-login.js Five-Sense Optical Entry overlay preview
 *   3. Scroll-aware sticky HUD + active section nav indicator
 *   4. Cursor-tracking specular border/surface glow on cards
 *   5. Animated sliding glider on Quickstart tabs + morphing COPY feedback
 *   6. Interactive Seed Nexus cross-world converter with animated bars + SHA-256
 *   7. Subtle scroll-reveal entrance (progressive; never hides content from crawlers)
 *   8. Non-blocking live refresh from telemetry.json
 */

const BASE_PREFIX = document.documentElement.dataset.basePrefix || './';
const PAGE_LANG = document.documentElement.dataset.lang || 'zh';
const REDUCED = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const FINE_POINTER = window.matchMedia?.('(hover: hover) and (pointer: fine)').matches;

async function importFirstAvailable(candidates) {
  for (const url of candidates) {
    try {
      return await import(url);
    } catch {
      // Try next relative path (published _site vs local docs/ checkout)
    }
  }
  return null;
}

// Resolve Web3D modules relative to app.js (docs/assets/app.js -> ../engine/web3d/ on Pages, ../../engine/web3d/ locally)
const WEB3D_CANDIDATES = (file) => [
  new URL(`../engine/web3d/${file}`, import.meta.url).href,
  new URL(`../../engine/web3d/${file}`, import.meta.url).href
];

// 1. Progressive Web3D Optical VFX (polygon shatter click burst)
(async () => {
  const touch = window.matchMedia?.('(pointer: coarse)').matches;
  if (REDUCED || touch) return;
  const mod = await importFirstAvailable(WEB3D_CANDIDATES('optical-vfx.js'));
  if (mod?.initOpticalVfx) mod.initOpticalVfx();
})();

// 2. Real Full-Dive Login & Five-Sense Calibration Overlay (dive-login.js)
document.querySelectorAll('[data-launch-dive]').forEach((btn) => {
  btn.addEventListener('click', async () => {
    const inner = btn.querySelector('.btn-dive-inner');
    const origHtml = inner ? inner.innerHTML : btn.textContent;
    btn.disabled = true;
    const mod = await importFirstAvailable(WEB3D_CANDIDATES('dive-login.js'));
    btn.disabled = false;
    if (inner) inner.innerHTML = origHtml;
    else btn.textContent = origHtml;
    if (!mod?.launchSeedDiveLogin) {
      window.open('https://github.com/waterdolphinkiller/the-seed/blob/main/engine/web3d/dive-login.js', '_blank', 'noopener');
      return;
    }
    mod.launchSeedDiveLogin({
      zoneCode: 'NEXUS HUB // 1 UNIT = 1M',
      worldTitle: 'The Seed Core',
      allowCustomId: true
    });
  });
});

// 3. Scroll-aware Sticky HUD Header & Active Section Nav
const header = document.querySelector('.hud-header');
if (header) {
  const onScroll = () => {
    header.classList.toggle('is-scrolled', window.scrollY > 18);
  };
  onScroll();
  window.addEventListener('scroll', onScroll, { passive: true });
}

const navLinks = Array.from(document.querySelectorAll('.nav-links a[href^="#"]'));
const sections = navLinks
  .map((a) => document.querySelector(a.getAttribute('href')))
  .filter(Boolean);

if (sections.length && 'IntersectionObserver' in window) {
  const navObserver = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const id = `#${entry.target.id}`;
        navLinks.forEach((a) => a.classList.toggle('is-active', a.getAttribute('href') === id));
      });
    },
    { rootMargin: '-36% 0px -54% 0px', threshold: 0 }
  );
  sections.forEach((sec) => navObserver.observe(sec));
}

// 4. Cursor-tracking Specular Glow on Chamfered Cards (fine pointer only)
if (FINE_POINTER && !REDUCED) {
  document.querySelectorAll('.card').forEach((card) => {
    let raf = 0;
    card.addEventListener('pointermove', (e) => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        const rect = card.getBoundingClientRect();
        card.style.setProperty('--mx', `${(e.clientX - rect.left).toFixed(1)}px`);
        card.style.setProperty('--my', `${(e.clientY - rect.top).toFixed(1)}px`);
        raf = 0;
      });
    }, { passive: true });
  });
}

// 5. Quickstart Tabs with Sliding Glider + Morphing Copy Button
document.querySelectorAll('[data-tabs]').forEach((group) => {
  const tablist = group.querySelector('[role="tablist"]');
  const buttons = Array.from(group.querySelectorAll('[role="tab"]'));
  const panels = Array.from(group.querySelectorAll('[role="tabpanel"]'));

  let glider = null;
  if (tablist) {
    glider = document.createElement('span');
    glider.className = 'tab-glider';
    glider.setAttribute('aria-hidden', 'true');
    tablist.prepend(glider);
    tablist.classList.add('has-glider');
  }

  function moveGlider(activeBtn) {
    if (!glider || !tablist || !activeBtn) return;
    const listRect = tablist.getBoundingClientRect();
    const btnRect = activeBtn.getBoundingClientRect();
    glider.style.width = `${btnRect.width}px`;
    glider.style.transform = `translateX(${btnRect.left - listRect.left - 5}px)`;
    glider.style.opacity = '1';
  }

  const initial = buttons.find((b) => b.getAttribute('aria-selected') === 'true') || buttons[0];
  requestAnimationFrame(() => moveGlider(initial));
  window.addEventListener('resize', () => {
    const active = buttons.find((b) => b.getAttribute('aria-selected') === 'true');
    moveGlider(active);
  }, { passive: true });

  buttons.forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.getAttribute('aria-controls');
      buttons.forEach((b) => b.setAttribute('aria-selected', String(b === btn)));
      panels.forEach((p) => { p.hidden = p.id !== target; });
      moveGlider(btn);
    });
  });
});

document.querySelectorAll('[data-copy-target]').forEach((btn) => {
  btn.addEventListener('click', async () => {
    const target = document.getElementById(btn.dataset.copyTarget);
    if (!target) return;
    const orig = btn.dataset.origLabel || btn.textContent;
    btn.dataset.origLabel = orig;
    try {
      await navigator.clipboard.writeText(target.textContent.trim());
      btn.textContent = `✓ ${btn.dataset.copiedLabel || 'COPIED'}`;
      btn.classList.add('is-copied');
      setTimeout(() => {
        btn.textContent = orig;
        btn.classList.remove('is-copied');
      }, 1700);
    } catch {
      btn.textContent = 'ERR';
      setTimeout(() => { btn.textContent = orig; }, 1200);
    }
  });
});

// 6. Interactive Seed Nexus Converter Preview (real rules from NEXUS_PROTOCOL.md & social_crafting_v1.yaml)
const NEXUS_PROFILES = {
  winged_fantasy: {
    world_id: 'sky-continent-demo',
    ruleset: 'hybrid_fantasy',
    magic_system: 'arcane_enabled',
    currency_action: 'vaulted_in_origin (origin_vault_ref)',
    skills: [
      ['one_handed_sword', 'melee_blade', 820, 0.95],
      ['parry_deflection', 'aerial_parry', 640, 0.90],
      ['blacksmithing', 'rune_forging', 500, 0.90],
      ['tracking_scouting', 'wind_navigation', 420, 1.0]
    ]
  },
  ballistic_frontier: {
    world_id: 'orbital-frontier-demo',
    ruleset: 'ballistic_scifi',
    magic_system: 'none',
    currency_action: 'vaulted_in_origin (origin_vault_ref)',
    skills: [
      ['one_handed_sword', 'photon_melee_blade', 820, 0.85],
      ['parry_deflection', 'bullet_line_evasion', 640, 0.90],
      ['blacksmithing', 'weapon_engineering', 500, 0.85],
      ['tracking_scouting', 'tactical_recon', 420, 1.0]
    ]
  },
  social_crafting_v1: {
    world_id: 'townplace-archipelago',
    ruleset: 'social_crafting_v1',
    magic_system: 'none',
    currency_action: 'settlement_tokens (receiving_world_rate)',
    skills: [
      ['one_handed_sword', 'one_handed_sword', 820, 0.85],
      ['parry_deflection', 'parry_deflection', 640, 0.85],
      ['blacksmithing', 'blacksmithing', 500, 0.85],
      ['tracking_scouting', 'tracking_scouting', 420, 0.85]
    ]
  }
};

async function sha256Hex(str) {
  if (!crypto?.subtle) return 'preview-unavailable-offline';
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(str));
  return Array.from(new Uint8Array(buf)).map((b) => b.toString(16).padStart(2, '0')).join('');
}

const simSelect = document.getElementById('nexus-target-select');
const simRows = document.getElementById('nexus-skill-rows');
const simJson = document.getElementById('nexus-packet-json');

async function renderNexusSim() {
  if (!simSelect || !simRows || !simJson) return;
  const profile = NEXUS_PROFILES[simSelect.value] || NEXUS_PROFILES.ballistic_frontier;
  const translated = profile.skills.map(([src, dst, raw, ratio]) => ({
    from: src,
    to: dst,
    proficiency: Math.min(1000, Math.round(raw * ratio)),
    ratio
  }));

  simRows.innerHTML = translated
    .map((s) => `
      <div class="sim-row">
        <div class="sim-row-head">
          <code>${s.from} → ${s.to}</code>
          <strong>${s.proficiency} (${Math.round(s.ratio * 100)}%)</strong>
        </div>
        <div class="sim-bar"><span style="width:${(s.proficiency / 10).toFixed(1)}%"></span></div>
      </div>`)
    .join('');

  const payload = {
    schema: 'the-seed/character-conversion/v1',
    source_world: 'vertical-tower-zero-magic',
    destination_world: profile.world_id,
    ruleset: profile.ruleset,
    magic_system: profile.magic_system,
    avatar_id: 'architect-demo-01',
    local_currency: profile.currency_action,
    world_exclusive_items: 'stripped_and_vaulted',
    proficiencies: translated.reduce((acc, s) => { acc[s.to] = s.proficiency; return acc; }, {})
  };
  const digest = await sha256Hex(JSON.stringify(payload));
  simJson.textContent = JSON.stringify({ ...payload, integrity_hash: `sha256:${digest.slice(0, 24)}…` }, null, 2);
}

if (simSelect) {
  simSelect.addEventListener('change', renderNexusSim);
  renderNexusSim();
}

// 7. Tasteful Progressive Scroll-Reveal (only hides below-the-fold items after JS runs)
if (!REDUCED && 'IntersectionObserver' in window) {
  document.documentElement.classList.add('js-reveal');
  const targets = document.querySelectorAll('[data-reveal]');
  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('is-visible');
        observer.unobserve(entry.target);
      });
    },
    { rootMargin: '0px 0px -40px 0px', threshold: 0.06 }
  );
  targets.forEach((el, idx) => {
    const delay = (idx % 3) * 65;
    el.style.transitionDelay = `${delay}ms`;
    const rect = el.getBoundingClientRect();
    if (rect.top < window.innerHeight * 0.92) {
      el.classList.add('is-visible');
    } else {
      observer.observe(el);
    }
  });
}

// 8. Non-blocking live refresh from telemetry.json
(async () => {
  try {
    const res = await fetch(`${BASE_PREFIX}data/telemetry.json`, { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    if (!data?.repo) return;
    document.querySelectorAll('[data-metric="stars"]').forEach((el) => { el.textContent = String(data.repo.stars); });
    document.querySelectorAll('[data-metric="forks"]').forEach((el) => { el.textContent = String(data.repo.forks); });
    document.querySelectorAll('[data-metric="open_prs"]').forEach((el) => { el.textContent = String(data.open_prs.length); });
    document.querySelectorAll('[data-metric="head_sha"]').forEach((el) => { el.textContent = data.repo.head_sha; });
  } catch {
    // Keep pre-rendered static HTML values
  }
})();
