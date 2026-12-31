#!/usr/bin/env node
/**
 * The Seed — GitHub Pages Live Telemetry & SEO/GEO/AEO Freshness Bot (MIT)
 * Zero external dependencies (Node.js 20+).
 *
 * Updates strictly from real repository files, git history, and GitHub API:
 *   - docs/data/telemetry.json
 *   - BOT marker slots + JSON-LD dateModified in docs/index.html, docs/en/index.html, docs/ja/index.html
 *   - docs/llms.txt (v2.1, UTF-8 without BOM, no legacy ## Optional)
 *   - docs/llms-full.txt
 *   - docs/index.md, docs/en/index.md, docs/ja/index.md
 *   - docs/sitemap.xml (bidirectional xhtml:link hreflang + honest lastmod)
 *   - docs/feed.xml (Atom 1.0 feed of real commits & open RFC PRs)
 *
 * Honesty guard: computes a deterministic SHA-256 hash of substantive snapshot
 * data and ONLY advances lastmod / dateModified when content genuinely changes.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import crypto from 'node:crypto';
import { execFileSync } from 'node:child_process';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const DOCS = path.join(ROOT, 'docs');
const BASE_URL = 'https://waterdolphinkiller.github.io/the-seed/';
const REPO_SLUG = 'waterdolphinkiller/the-seed';
const REPO_URL = `https://github.com/${REPO_SLUG}`;
const ECOSYSTEM_REPOS = [
  { id: 'world-pack-001', slug: 'waterdolphinkiller/sao-100-floors', name: 'Floating 100-Floor Steel Tower (World-Pack #001)', genre: '100-Floor Action RPG Tower', demo: 'https://waterdolphinkiller.github.io/sao-100-floors/' },
  { id: 'world-pack-002', slug: 'kttcat/ProjectGO', name: 'Townplace (World-Pack #002)', genre: 'Urban Fantasy Archipelago · Social Crafting', demo: 'https://kttcat.github.io/ProjectGO/townplace/' }
];

function escapeHtml(str) {
  return String(str)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function escapeXml(str) {
  return escapeHtml(str);
}

function readUtf8(filePath) {
  return fs.readFileSync(filePath, 'utf8').replace(/^\uFEFF/, '');
}

function writeUtf8NoBom(filePath, content) {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, content.replace(/^\uFEFF/, ''), 'utf8');
}

function countDir(rel, predicate = () => true) {
  const full = path.join(ROOT, rel);
  if (!fs.existsSync(full)) return 0;
  return fs.readdirSync(full, { withFileTypes: true }).filter(predicate).length;
}

function git(args) {
  return execFileSync('git', args, { cwd: ROOT, encoding: 'utf8' }).trim();
}

function loadPreviousTelemetry() {
  const p = path.join(DOCS, 'data', 'telemetry.json');
  if (!fs.existsSync(p)) return null;
  try {
    return JSON.parse(readUtf8(p));
  } catch {
    return null;
  }
}

async function fetchJson(url) {
  const headers = {
    'Accept': 'application/vnd.github+json',
    'User-Agent': 'the-seed-pages-bot/1.0'
  };
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN;
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(url, { headers, signal: AbortSignal.timeout(10000) });
  if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
  return res.json();
}

function recentCommits() {
  const syncSubject = 'chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]';
  const commits = [];
  let tip;
  for (let skip = 0; commits.length < 8; skip += 8) {
    const raw = git(['log', '-n', '8', `--skip=${skip}`, '--format=%h%x1f%cI%x1f%an%x1f%s']);
    if (!raw) break;
    const lines = raw.split(/\r?\n/);
    for (const line of lines) {
      const [sha, date, author, subject] = line.split('\x1f');
      const commit = { sha, date, author, subject, url: `${REPO_URL}/commit/${sha}` };
      tip ??= commit;
      if (author === 'github-actions[bot]' && subject === syncSubject) continue;
      commits.push(commit);
      if (commits.length === 8) break;
    }
    if (lines.length < 8) break;
  }
  // A shallow checkout may contain nothing but the sync commit.
  return commits.length ? commits : [tip];
}

async function collectData() {
  const prev = loadPreviousTelemetry();
  const builders = JSON.parse(readUtf8(path.join(DOCS, 'builders.json')));
  const commits = recentCommits();
  const { sha: headSha, date: headDateIso } = commits[0];
  const syncOnly = prev?.repo?.head_sha === headSha && git(['rev-parse', '--short', 'HEAD']) !== headSha;

  const metrics = {
    sdk_packages: countDir('sdk/python', (d) => d.isDirectory() && d.name !== 'tests'),
    sdk_tests: countDir('sdk/python/tests', (d) => d.isFile() && /^test_.*\.py$/.test(d.name)),
    skill_refs: countDir('kernel/skills/the-seed-kernel/references', (d) => d.isFile() && d.name.endsWith('.md')),
    golden_scenarios: countDir('tests/golden/mistweir', (d) => d.isFile() && d.name.endsWith('.json')),
    compat_cases: countDir('tests/compat/main', (d) => d.isFile() && d.name.endsWith('.exit')),
    templates_core: 10,
    templates_total: countDir('templates', (d) => d.isFile() && d.name !== 'README.md'),
    web3d_modules: countDir('engine/web3d', (d) => d.isFile() && d.name.endsWith('.js')),
    server_launchers: countDir('server', (d) => d.isFile() && /^run_.*\.(sh|ps1)$/.test(d.name)),
    architects: Array.isArray(builders.architects) ? builders.architects.length : 0,
    ecosystem_worlds: ECOSYSTEM_REPOS.length
  };

  let repoLive = prev?.repo ? { ...prev.repo } : { stars: 0, forks: 0, open_issues: 0, pushed_at: headDateIso };
  delete repoLive.head_sha; // Always take the revision from the local checkout.
  let openPrs = Array.isArray(prev?.open_prs) ? prev.open_prs : [];
  let ecosystemLive = Array.isArray(prev?.ecosystem) ? prev.ecosystem : ECOSYSTEM_REPOS.map((w) => ({
    ...w,
    stars: null,
    forks: null,
    pushed_at: null
  }));
  let liveSource = 'cached-or-local';

  if (process.env.OFFLINE !== '1') {
    try {
      const repoJson = await fetchJson(`https://api.github.com/repos/${REPO_SLUG}`);
      repoLive = {
        stars: repoJson.stargazers_count ?? repoLive.stars,
        forks: repoJson.forks_count ?? repoLive.forks,
        open_issues: repoJson.open_issues_count ?? repoLive.open_issues,
        // The bot's own push advances the GitHub timestamp, not the content revision.
        pushed_at: (syncOnly ? prev.repo.pushed_at : repoJson.pushed_at) ?? headDateIso
      };
      const pullsJson = await fetchJson(`https://api.github.com/repos/${REPO_SLUG}/pulls?state=open&per_page=20`);
      openPrs = pullsJson.map((pr) => ({
        number: pr.number,
        title: pr.title,
        author: pr.user?.login || 'unknown',
        draft: Boolean(pr.draft),
        updated_at: pr.updated_at,
        url: pr.html_url
      }));
      const ecoResults = [];
      for (const w of ECOSYSTEM_REPOS) {
        try {
          const ej = await fetchJson(`https://api.github.com/repos/${w.slug}`);
          ecoResults.push({
            ...w,
            stars: ej.stargazers_count ?? null,
            forks: ej.forks_count ?? null,
            pushed_at: ej.pushed_at ?? null
          });
        } catch {
          const old = ecosystemLive.find((item) => item.slug === w.slug);
          ecoResults.push(old || { ...w, stars: null, forks: null, pushed_at: null });
        }
      }
      ecosystemLive = ecoResults;
      liveSource = 'github-api';
    } catch (err) {
      console.warn(`[bot] GitHub API fallback (${err.message})`);
    }
  }

  const substantive = {
    repo: { head_sha: headSha, ...repoLive },
    metrics,
    open_prs: openPrs,
    commits,
    ecosystem: ecosystemLive,
    architects: (builders.architects || []).map((a) => ({
      handle: a.handle,
      tier: a.tier,
      role: a.role,
      card: `./cards/${a.handle}.svg`
    }))
  };

  const contentHash = crypto
    .createHash('sha256')
    .update(JSON.stringify(substantive))
    .digest('hex')
    .slice(0, 16);

  const unchanged = prev?.content_hash === contentHash;
  const dates = [repoLive.pushed_at, ...commits.map(c => c.date), ...openPrs.map(pr => pr.updated_at),
    ...ecosystemLive.map(world => world.pushed_at)];
  const latest = dates.reduce((a, b) => Date.parse(b) > Date.parse(a) ? b : a, headDateIso);
  // A removal or a change in counts may have no timestamp of its own.
  const lastModifiedIso = unchanged && prev?.last_modified ? prev.last_modified
    : Date.parse(latest) <= Date.parse(prev?.last_modified) ? new Date().toISOString() : latest;
  const lastModifiedDate = lastModifiedIso.slice(0, 10);

  return {
    schema: 'the-seed/pages-telemetry/v1',
    base_url: BASE_URL,
    repository: REPO_URL,
    content_hash: contentHash,
    last_modified: lastModifiedIso,
    last_modified_date: lastModifiedDate,
    data_source: liveSource,
    changed: !unchanged,
    ...substantive
  };
}

function replaceSlot(html, name, inner) {
  const re = new RegExp(`(<!-- BOT:START:${name} -->)[\\s\\S]*?(<!-- BOT:END:${name} -->)`);
  if (!re.test(html)) {
    throw new Error(`Missing BOT marker slot: ${name}`);
  }
  return html.replace(re, (_, start, end) => `${start}\n${inner}\n${end}`);
}

function renderRfcList(prs, lang) {
  if (!prs.length) {
    const empty = {
      zh: '目前沒有開啟中的 RFC PR。',
      en: 'No open RFC pull requests right now.',
      ja: '現在オープン中の RFC PR はありません。'
    };
    return `<ul class="feed-list"><li class="feed-item"><span>${escapeHtml(empty[lang])}</span></li></ul>`;
  }
  return `<ul class="feed-list">\n${prs.map((pr) => {
    const cls = pr.draft ? 'draft' : 'open';
    const badge = pr.draft ? 'DRAFT' : 'OPEN';
    const date = (pr.updated_at || '').slice(0, 10);
    return `  <li class="feed-item"><a href="${escapeHtml(pr.url)}" rel="noopener"><span class="pill-tag ${cls}">${badge}</span>#${pr.number} ${escapeHtml(pr.title)}</a><span class="feed-meta">@${escapeHtml(pr.author)} · ${date}</span></li>`;
  }).join('\n')}\n</ul>`;
}

function renderCommitList(commits) {
  return `<ul class="feed-list">\n${commits.map((c) => {
    const date = (c.date || '').slice(0, 10);
    return `  <li class="feed-item"><a href="${escapeHtml(c.url)}" rel="noopener"><code>${escapeHtml(c.sha)}</code><span>${escapeHtml(c.subject)}</span></a><span class="feed-meta">@${escapeHtml(c.author)} · ${date}</span></li>`;
  }).join('\n')}\n</ul>`;
}

function renderEcoStats(eco, lang) {
  const labels = {
    zh: { stars: 'Stars', push: '最近更新' },
    en: { stars: 'Stars', push: 'Last push' },
    ja: { stars: 'Stars', push: '最終更新' }
  }[lang];
  return eco.map((w) => {
    const parts = [];
    if (typeof w.stars === 'number') parts.push(`${labels.stars}: ${w.stars}`);
    if (w.pushed_at) parts.push(`${labels.push}: ${w.pushed_at.slice(0, 10)}`);
    return { id: w.id, text: parts.length ? parts.join(' · ') : 'External Repository' };
  });
}

function renderKpiStrip(data, lang) {
  const L = {
    zh: {
      stars: ['GitHub Stars', '即時遙測'],
      sdk: ['Python SDK', 'theseed 命名空間套件'],
      tests: ['SDK / 黃金測試', '套測試 / 黃金回合'],
      templates: ['標準模板', '10 核心 + 1 搭檔'],
      rfcs: ['開放 RFC PR', '社群草案討論中'],
      worlds: ['認證生態世界', '外部獨立倉庫']
    },
    en: {
      stars: ['GitHub Stars', 'Live telemetry'],
      sdk: ['Python SDK', 'theseed packages'],
      tests: ['SDK / Golden Tests', 'suites / golden turns'],
      templates: ['Starter Templates', '10 core + 1 companion'],
      rfcs: ['Open RFC PRs', 'Active drafts'],
      worlds: ['Ecosystem Worlds', 'Independent repos']
    },
    ja: {
      stars: ['GitHub Stars', 'ライブ取得'],
      sdk: ['Python SDK', 'theseed パッケージ'],
      tests: ['SDK / ゴールデン', 'テスト群 / 回合検証'],
      templates: ['標準テンプレート', 'コア10 + 物語層1'],
      rfcs: ['公開 RFC PR', '草案レビュー中'],
      worlds: ['認定ワールド', '外部独立リポジトリ']
    }
  }[lang];

  return `<div class="kpi-grid">
  <div class="kpi-card gold"><div class="kpi-inner"><span class="kpi-label">${L.stars[0]}</span><span class="kpi-val" data-metric="stars">${data.repo.stars}</span><span class="kpi-note">${L.stars[1]}</span></div></div>
  <div class="kpi-card"><div class="kpi-inner"><span class="kpi-label">${L.sdk[0]}</span><span class="kpi-val">${data.metrics.sdk_packages}</span><span class="kpi-note">${L.sdk[1]}</span></div></div>
  <div class="kpi-card cyan"><div class="kpi-inner"><span class="kpi-label">${L.tests[0]}</span><span class="kpi-val">${data.metrics.sdk_tests} / ${data.metrics.golden_scenarios}</span><span class="kpi-note">${L.tests[1]}</span></div></div>
  <div class="kpi-card"><div class="kpi-inner"><span class="kpi-label">${L.templates[0]}</span><span class="kpi-val">${data.metrics.templates_total}</span><span class="kpi-note">${L.templates[1]}</span></div></div>
  <div class="kpi-card cyan"><div class="kpi-inner"><span class="kpi-label">${L.rfcs[0]}</span><span class="kpi-val" data-metric="open_prs">${data.open_prs.length}</span><span class="kpi-note">${L.rfcs[1]}</span></div></div>
  <div class="kpi-card gold"><div class="kpi-inner"><span class="kpi-label">${L.worlds[0]}</span><span class="kpi-val">${data.metrics.ecosystem_worlds}</span><span class="kpi-note">${L.worlds[1]}</span></div></div>
</div>`;
}

function updateHtmlPage(relPath, lang, data) {
  const full = path.join(DOCS, relPath);
  if (!fs.existsSync(full)) return;
  let html = readUtf8(full);

  // The skill summary and FAQ (including JSON-LD) share the count in all three languages.
  html = html.replace(/(SKILL\.md(?:<\/code>)? (?:與 |and |\+ |と))\d+/g,
    (_, prefix) => prefix + data.metrics.skill_refs);

  html = replaceSlot(html, 'PILL_DATE', `<span>HEAD <code data-metric="head_sha">${escapeHtml(data.repo.head_sha)}</code> · ${escapeHtml(data.last_modified_date)}</span>`);
  html = replaceSlot(html, 'KPI_STRIP', renderKpiStrip(data, lang));
  html = replaceSlot(html, 'BOT_META', `<span>SYNC: <code>${escapeHtml(data.last_modified_date)}</code> · COMMIT: <code>${escapeHtml(data.repo.head_sha)}</code> · SOURCE: <code>${escapeHtml(data.data_source)}</code> · HASH: <code>${escapeHtml(data.content_hash)}</code></span>`);
  html = replaceSlot(html, 'RFC_LIST', renderRfcList(data.open_prs, lang));
  html = replaceSlot(html, 'COMMIT_LIST', renderCommitList(data.commits));

  for (const eco of renderEcoStats(data.ecosystem, lang)) {
    const slotName = eco.id === 'world-pack-001' ? 'ECO_001' : 'ECO_002';
    html = replaceSlot(html, slotName, `<span class="feed-meta">${escapeHtml(eco.text)}</span>`);
  }

  // Keep JSON-LD dateModified honest and synchronized
  html = html.replace(
    /("dateModified"\s*:\s*")\d{4}-\d{2}-\d{2}(")/g,
    `$1${data.last_modified_date}$2`
  );

  writeUtf8NoBom(full, html);
}

function buildLlmsTxt(data) {
  const rfcLines = data.open_prs.length
    ? data.open_prs.map((p) => `- [PR #${p.number}: ${p.title}](${p.url}): ${p.draft ? 'Draft' : 'Open'} RFC by @${p.author} (updated ${p.updated_at.slice(0, 10)})`).join('\n')
    : '- No open RFC pull requests.';

  const ecoLines = data.ecosystem
    .map((w) => `- [${w.name}](${w.demo}): ${w.genre} — source https://github.com/${w.slug}${typeof w.stars === 'number' ? ` (${w.stars} ${w.stars === 1 ? 'star' : 'stars'})` : ''}`)
    .join('\n');

  return `# The Seed

> The Seed is a free, open-source, trademark-free virtual world kernel (MIT / CC BY-SA 4.0) that decouples reusable core engine specs, a cross-platform 11-package Python SDK (theseed), an MCP/Docker server, a Web3D PBR runtime, and the Seed Nexus cross-world avatar conversion protocol from independent community World-Packs.

Base URL: ${BASE_URL}

Live snapshot: HEAD ${data.repo.head_sha} (${data.last_modified_date}) · ${data.repo.stars} GitHub ${data.repo.stars === 1 ? 'star' : 'stars'} · ${data.metrics.sdk_packages} Python SDK packages · ${data.metrics.sdk_tests} SDK test suites · ${data.metrics.golden_scenarios} golden scenarios · ${data.metrics.compat_cases} compatibility cases · ${data.metrics.templates_total} templates (10 core + persona.md companion) · ${data.metrics.web3d_modules} Web3D runtime modules · ${data.metrics.ecosystem_worlds} registered external World-Packs.

## Landing Pages (Trilingual)

- [The Seed (繁體中文)](./): Primary Traditional Chinese hub with live telemetry, Seed Nexus preview, full-dive entry demo, and FAQ.
- [The Seed (English)](./en/): English overview of architecture, frontier technologies, quickstart, open RFCs, and ecosystem worlds.
- [The Seed (日本語)](./ja/): Japanese overview of architecture, Web3D runtime, Python SDK, MCP server, and ecosystem worlds.
- [Markdown Summary (ZH)](./index.md): Concise clean Markdown companion for coding agents and RAG pipelines.
- [Markdown Summary (EN)](./en/index.md): English clean Markdown companion.
- [Markdown Summary (JA)](./ja/index.md): Japanese clean Markdown companion.
- [Full Knowledge Bundle](./llms-full.txt): Concatenated architectural digest covering Kernel, Nexus, SDK invariants, MCP tools, Web3D techniques, templates, and open RFCs.

## Core Documentation & Technical Specs

- [MCP Server Guide](./MCP.md): Read-only/validation JSON-RPC 2.0 stdio MCP tools (seed-mcp); scaffold_zone only returns content and validate_zone_files uses an ephemeral scratch dir so the server never writes to pack files.
- [Web3D World-Pack Techniques v0.1](./techniques/web3d-world-pack-techniques.md): Measured browser 3D optimization notes (grid batching, texel snapping, hysteresis LOD, raycast bounding spheres, rAF frame budget queue, single nightFactor, shared wind field, Gerstner waves).
- [Architect Passports & Rewards](./REWARDS.md): Four-tier honor system (GENESIS, KERNEL_MASTER, WORLD_FOUNDER, SEED_BUILDER) and dynamic SVG passport cards.
- [Architecture Whitepaper](${REPO_URL}/blob/main/ARCHITECTURE.md): 4-layer Engine vs. World-Pack boundary, 1 unit = 1 meter scale, and IP firewall rules.
- [Autonomous World Kernel Spec](${REPO_URL}/blob/main/kernel/KERNEL_SPEC.md): Five-sense physics bus, dynamic ecology equilibrium, telegraphed combat frames, and NPC knowledge boundaries.
- [Seed Nexus Protocol v1.0](${REPO_URL}/blob/main/nexus/NEXUS_PROTOCOL.md): Five conversion laws, proficiency mapping (0–1000), currency/item vaulting, and SHA-256 integrity_hash packets.
- [Core Mechanics Spec](${REPO_URL}/blob/main/systems/CORE_MECHANICS_SPEC.md): Lv.1–100 EXP/HP/DEF formulas, Pre-Motion / Active / Recovery frame protocol, Just Parry, Switch relay.
- [Python SDK README](${REPO_URL}/blob/main/sdk/python/README.md): 11 PEP 420 theseed packages (Python 3.11+, stdlib + PyYAML + markdown-it-py only) with descriptor-pinned anti-symlink IO.
- [SDK Invariants](${REPO_URL}/blob/main/sdk/python/INVARIANTS.md): Every engine choke point and the table-driven test suite that enforces it.
- [Docker Server README](${REPO_URL}/blob/main/server/README.md): seed-server MCP over HTTP with Linux, macOS, and Windows launchers.
- [GM Console README](${REPO_URL}/blob/main/server/gm-console/README.md): the operator's web console beside one server (health, players, usage, prices, records, and the same commands as seed-server play admin), on 127.0.0.1 only.
- [Web Text Client README](${REPO_URL}/blob/main/clients/web/README.md): the static web client of the play API (/play/v1/*), no build step and no external resources, with its local fake server.
- [3D Bridge README](${REPO_URL}/blob/main/clients/bridge3d/README.md): the module that joins a page of this site to the play API (no drawing, no DOM).
- [Scene Shell README](${REPO_URL}/blob/main/clients/shell/README.md): the shell page that holds sign-in and the talk beside a 3D scene in a sandboxed iframe from another origin, with the kit for scene authors and the deploy check.
- [AI Agent Kernel Skill](${REPO_URL}/blob/main/kernel/skills/the-seed-kernel/SKILL.md): Agent skill guide plus ${data.metrics.skill_refs} reference specs verified by test_skill_docs.py.

## Ecosystem Worlds

${ecoLines}

## Open RFC Proposals

${rfcLines}

## Feeds & Discovery

- [Atom Pulse Feed](./feed.xml): Real commit history and open RFC PR feed.
- [Telemetry JSON](./data/telemetry.json): Structured live repository metrics snapshot.
- [XML Sitemap](./sitemap.xml): Canonical trilingual URLs with hreflang alternates.
- [Robots Policy](./robots.txt): Crawler policy allowing search and AI retrieval bots with Content-Signal metadata.
`;
}

function buildLlmsFullTxt(data) {
  const parts = [
    `# The Seed — Full Machine-Readable Technical Digest`,
    ``,
    `> Generated by scripts/update_pages_data.mjs from commit ${data.repo.head_sha} (${data.last_modified_date}).`,
    `> Repository: ${REPO_URL}`,
    `> Site: ${BASE_URL}`,
    ``,
    `## Verified Repository Metrics`,
    `- GitHub Stars: ${data.repo.stars}`,
    `- GitHub Forks: ${data.repo.forks}`,
    `- Open PRs: ${data.open_prs.length}`,
    `- Python SDK packages (theseed namespace, Python 3.11+): ${data.metrics.sdk_packages}`,
    `- Python SDK test suites: ${data.metrics.sdk_tests}`,
    `- AI agent kernel skill references: ${data.metrics.skill_refs}`,
    `- Golden turn scenarios: ${data.metrics.golden_scenarios}`,
    `- Legacy CLI compatibility cases: ${data.metrics.compat_cases}`,
    `- Starter templates: ${data.metrics.templates_total} (${data.metrics.templates_core} core + persona.md narrative companion)`,
    `- Web3D runtime modules: ${data.metrics.web3d_modules}`,
    `- Docker server launchers: ${data.metrics.server_launchers} (Linux, macOS, Windows)`,
    `- Registered external World-Packs: ${data.metrics.ecosystem_worlds}`,
    ``,
    `## Recent Commits on main`,
    ...data.commits.map((c) => `- ${c.sha} (${c.date.slice(0, 10)}) ${c.subject} — ${c.url}`),
    ``,
    `## Open RFC Pull Requests`,
    ...(data.open_prs.length
      ? data.open_prs.map((p) => `- PR #${p.number} [${p.draft ? 'Draft' : 'Open'}] ${p.title} by @${p.author} — ${p.url}`)
      : ['- None'])
  ];

  const embedDocs = [
    ['Kernel Specification', 'kernel/KERNEL_SPEC.md'],
    ['Seed Nexus Protocol v1.0', 'nexus/NEXUS_PROTOCOL.md'],
    ['Roadmap', 'ROADMAP.md'],
    ['Web3D World-Pack Techniques v0.1', 'docs/techniques/web3d-world-pack-techniques.md'],
    ['Ecosystem Registry', 'ECOSYSTEM.md'],
    ['Conversion Profile: social_crafting_v1', 'seed/profiles/social_crafting_v1.md']
  ];

  for (const [title, rel] of embedDocs) {
    const p = path.join(ROOT, rel);
    if (!fs.existsSync(p)) continue;
    parts.push('', `---`, '', `## Source Excerpt: ${title} (\`${rel}\`)`, '', readUtf8(p).trim());
  }

  return parts.join('\n') + '\n';
}

function buildMarkdownCompanion(lang, data) {
  const recent = data.commits.slice(0, 5).map((c) => `- \`${c.sha}\` (${c.date.slice(0, 10)}) ${c.subject}`).join('\n');
  const rfcs = data.open_prs.map((p) => `- [PR #${p.number}: ${p.title}](${p.url})`).join('\n');

  if (lang === 'en') {
    return `# The Seed — Open-Source Virtual World Kernel

> A free, trademark-free open-source virtual world kernel separating reusable core engine specs, a 11-package Python SDK (\`theseed\`), MCP/Docker tooling, Web3D PBR runtime, and Seed Nexus cross-world conversion from independent community World-Packs.

- **Website**: ${BASE_URL}en/
- **Repository**: ${REPO_URL}
- **License**: MIT (code, SDK, server, schemas, scripts, tests); CC BY-SA 4.0 additionally available for \`templates/\`, \`kernel/*.md\`, \`nexus/*.md\`
- **Snapshot**: \`${data.repo.head_sha}\` (${data.last_modified_date}) · ${data.repo.stars} stars · ${data.metrics.sdk_packages} SDK packages · ${data.metrics.ecosystem_worlds} ecosystem worlds

## Core Technologies
1. **11-Package Python SDK (\`theseed\`)**: Python 3.11+, stdlib + PyYAML + markdown-it-py only, descriptor-pinned anti-symlink I/O (\`O_NOFOLLOW\` / Windows handle pinning), strict anti-duplicate-key JSON decoder, enforced invariants (\`sdk/python/INVARIANTS.md\`).
2. **MCP & Docker Server**: Offline \`seed-mcp\` JSON-RPC 2.0 stdio server with read-only/validation tools (\`scaffold_zone\` only returns content; \`validate_zone_files\` verifies in an ephemeral scratch dir — the server never writes to pack files, and the agent writes after passing), plus \`seed-server\` MCP over HTTP Docker image (\`server/run_linux.sh\`, \`run_mac.sh\`, \`run_windows.ps1\`).
   - The player API of a shared world (\`/play/v1\`, served by \`seed-server\`, off by default), the GM console [\`server/gm-console\`](${REPO_URL}/tree/main/server/gm-console), the web text client [\`clients/web\`](${REPO_URL}/tree/main/clients/web), and for 3D scenes the bridge [\`clients/bridge3d\`](${REPO_URL}/tree/main/clients/bridge3d) and the shell page [\`clients/shell\`](${REPO_URL}/tree/main/clients/shell).
3. **Web3D PBR Runtime**: Meshopt \`.glb\` loader with real-time GPU 9-bone procedural auto-skinning, world-space anti-tiling weathering + contact AO shaders, 0%-idle-CPU optical shatter VFX, and zero-dependency Five-Sense Full-Dive login overlay (\`engine/web3d/dive-login.js\`).
4. **Five-Sense Physics Bus & Combat**: \`sensory-bus.schema.yaml\` (sight, hearing, touch/thermoception, smell, taste), \`180–450 ms\` telegraphed action combat frames, Just Parry, Switch relay.
5. **Seed Nexus Protocol v1.0**: Cross-world avatar conversion with \`0–1000\` proficiency scaling, currency/artifact vaulting, and SHA-256 \`integrity_hash\` verification.
6. **IP Firewall & Multi-OS CI**: Automated trademark scan across 9 core directories + Linux/macOS/Windows CI matrix.

## Open RFCs
${rfcs || '- None'}

## Recent Commits
${recent}
`;
  }

  if (lang === 'ja') {
    return `# The Seed — オープンソース仮想世界コアエンジン

> 汎用コアエンジン仕様・11パッケージ構成の Python SDK（\`theseed\`）・MCP/Docker サーバー・Web3D PBR ランタイム・Seed Nexus クロスワールド変換プロトコルを、独立したコミュニティ World-Pack から分離した商標クリーンなオープンソース仮想世界基盤。

- **サイト**: ${BASE_URL}ja/
- **リポジトリ**: ${REPO_URL}
- **ライセンス**: MIT（コード・SDK・サーバー・スキーマ・テスト）。\`templates/\`・\`kernel/*.md\`・\`nexus/*.md\` は CC BY-SA 4.0 でも利用可能
- **スナップショット**: \`${data.repo.head_sha}\` (${data.last_modified_date}) · ${data.repo.stars} stars · SDK ${data.metrics.sdk_packages} パッケージ · 認定ワールド ${data.metrics.ecosystem_worlds} 件

## 主要テクノロジー
1. **11パッケージ Python SDK（\`theseed\`）**: Python 3.11+、標準ライブラリ＋PyYAML＋markdown-it-py のみ、\`O_NOFOLLOW\` / Windows ハンドル固定の安全な I/O、重複キー拒否 JSON デコーダ、\`INVARIANTS.md\` で全不変量をテスト保証。
2. **MCP & Docker サーバー**: 読み取り／検証専用のオフライン JSON-RPC 2.0 stdio \`seed-mcp\`（\`scaffold_zone\` は内容を返すだけ、\`validate_zone_files\` は一時検証のみでサーバー側は書き込まず、合格後にエージェントが書き込み）、HTTP 対応 Docker イメージ \`seed-server\`。
   - 共有ワールドのプレイヤー API（\`/play/v1\`、\`seed-server\` が提供、既定では無効）、GM コンソール [\`server/gm-console\`](${REPO_URL}/tree/main/server/gm-console)、Web テキスト版 [\`clients/web\`](${REPO_URL}/tree/main/clients/web)、3D シーン用のブリッジ [\`clients/bridge3d\`](${REPO_URL}/tree/main/clients/bridge3d) とシェルページ [\`clients/shell\`](${REPO_URL}/tree/main/clients/shell)。
3. **Web3D PBR ランタイム**: Meshopt \`.glb\` GPU 9ボーン自動スキニング、ワールド空間 PBR 風化シェーダー、アイドル負荷0%の光学破片エフェクト、依存ゼロの五感ダイブログイン（\`dive-login.js\`）。
4. **五感物理バス＆予兆戦闘**: 視覚・聴覚・温冷触覚・嗅覚・味覚の \`sensory-bus.schema.yaml\` と \`180–450 ms\` 予兆アクション戦闘フレーム。
5. **Seed Nexus Protocol v1.0**: 熟練度（0–1000）マッピング、通貨・固有装備の隔離保管、SHA-256 \`integrity_hash\` による往復整合性。

## 公開中の RFC
${rfcs || '- なし'}

## 最新コミット
${recent}
`;
  }

  return `# The Seed — 開源虛擬世界核心引擎

> 一套零第三方商標的開源虛擬世界核心引擎，將通用內核規範、11 套件 Python SDK（\`theseed\`）、MCP/Docker 伺服器、Web3D PBR 執行時與 Seed Nexus 跨世界化身轉換協議，與各獨立社群 World-Pack 完全解耦。

- **官方網站**: ${BASE_URL}
- **GitHub 倉庫**: ${REPO_URL}
- **授權**: MIT（程式碼、SDK、伺服器、Schema、腳本與測試）；\`templates/\`、\`kernel/*.md\`、\`nexus/*.md\` 另提供 CC BY-SA 4.0
- **快照**: \`${data.repo.head_sha}\` (${data.last_modified_date}) · ${data.repo.stars} stars · ${data.metrics.sdk_packages} SDK 套件 · ${data.metrics.ecosystem_worlds} 個生態世界

## 前沿核心技術
1. **11 套件跨平台 Python SDK（\`theseed\`）**: Python 3.11+、零重框架依賴（標準庫 + PyYAML + markdown-it-py）、\`O_NOFOLLOW\` / Windows handle 釘選安全 I/O、嚴格拒絕重複鍵的單一 JSON 解碼器與 \`INVARIANTS.md\` 測試鎖定。
2. **MCP 與 Docker 伺服器**: 唯讀／驗證導向的離線 JSON-RPC 2.0 stdio 伺服器 \`seed-mcp\`（\`scaffold_zone\` 僅回傳內容、\`validate_zone_files\` 僅在私有暫存目錄驗證後清除，伺服器端不寫檔；通過後由代理自行寫入），以及支援 HTTP 的 \`seed-server\` Docker 映像（Linux / macOS / Windows 啟動腳本）。
   - 多人共用世界的玩家 API（\`/play/v1\`，\`seed-server\` 提供，預設關閉）、GM 後台 [\`server/gm-console\`](${REPO_URL}/tree/main/server/gm-console)、網頁文字版 [\`clients/web\`](${REPO_URL}/tree/main/clients/web)、3D 場景的橋接 [\`clients/bridge3d\`](${REPO_URL}/tree/main/clients/bridge3d) 與外殼頁 [\`clients/shell\`](${REPO_URL}/tree/main/clients/shell)。
3. **Web3D PBR 執行時**: Meshopt \`.glb\` 即時 GPU 9 骨骼自動綁骨、世界空間反重複風化＋接觸陰影 Shader、閒置 0% CPU/GPU 多邊形消散特效，以及零依賴五感潛行登入過場（\`dive-login.js\`）。
4. **五感物理總線與預判戰鬥**: \`sensory-bus.schema.yaml\`（視/聽/觸溫/嗅/味五感參數）、\`180–450 ms\` 前搖動作幀數、\`Just Parry\` 與 \`Switch\` 輪換機制。
5. **Seed Nexus Protocol v1.0**: 跨世界熟練度（0–1000）無損映射、貨幣與專屬裝備安全封存、SHA-256 \`integrity_hash\` 往復校驗。
6. **自動化 IP 防火牆與三系統 CI**: 掃描 9 個核心目錄防止商標污染，並於 Linux / macOS / Windows（Python 3.11 與 3.x）執行完整測試矩陣。

## 開放討論中的 RFC
${rfcs || '- 目前無'}

## 最新提交紀錄
${recent}
`;
}

function buildSitemapXml(data) {
  const urls = [
    `${BASE_URL}`,
    `${BASE_URL}en/`,
    `${BASE_URL}ja/`
  ];
  const entries = urls.map((loc) => `  <url>
    <loc>${loc}</loc>
    <lastmod>${data.last_modified_date}</lastmod>
    <xhtml:link rel="alternate" hreflang="zh-Hant" href="${BASE_URL}" />
    <xhtml:link rel="alternate" hreflang="en" href="${BASE_URL}en/" />
    <xhtml:link rel="alternate" hreflang="ja" href="${BASE_URL}ja/" />
    <xhtml:link rel="alternate" hreflang="x-default" href="${BASE_URL}" />
  </url>`).join('\n');

  return `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:xhtml="http://www.w3.org/1999/xhtml">
${entries}
</urlset>
`;
}

function buildAtomFeed(data) {
  const commitEntries = data.commits.map((c) => `  <entry>
    <id>tag:waterdolphinkiller.github.io,2026:the-seed:commit:${escapeXml(c.sha)}</id>
    <title>${escapeXml(`[commit ${c.sha}] ${c.subject}`)}</title>
    <link rel="alternate" href="${escapeXml(c.url)}" />
    <updated>${escapeXml(c.date)}</updated>
    <author><name>${escapeXml(c.author)}</name></author>
    <summary type="text">${escapeXml(c.subject)}</summary>
  </entry>`);

  const prEntries = data.open_prs.map((p) => `  <entry>
    <id>tag:waterdolphinkiller.github.io,2026:the-seed:pr:${p.number}</id>
    <title>${escapeXml(`[PR #${p.number}${p.draft ? ' Draft' : ''}] ${p.title}`)}</title>
    <link rel="alternate" href="${escapeXml(p.url)}" />
    <updated>${escapeXml(p.updated_at)}</updated>
    <author><name>${escapeXml(p.author)}</name></author>
    <summary type="text">${escapeXml(`${p.draft ? 'Draft' : 'Open'} RFC pull request by @${p.author}`)}</summary>
  </entry>`);

  return `<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>${BASE_URL}feed.xml</id>
  <title>The Seed — Live Kernel, RFC &amp; Ecosystem Pulse</title>
  <subtitle>Automated feed of real commits and open RFC proposals for The Seed open-source virtual world kernel.</subtitle>
  <link rel="self" type="application/atom+xml" href="${BASE_URL}feed.xml" />
  <link rel="alternate" type="text/html" href="${BASE_URL}" />
  <updated>${escapeXml(data.last_modified)}</updated>
${[...prEntries, ...commitEntries].join('\n')}
</feed>
`;
}

async function main() {
  const data = await collectData();

  writeUtf8NoBom(path.join(DOCS, 'data', 'telemetry.json'), JSON.stringify({
    schema: data.schema,
    base_url: data.base_url,
    repository: data.repository,
    content_hash: data.content_hash,
    last_modified: data.last_modified,
    last_modified_date: data.last_modified_date,
    data_source: data.data_source,
    repo: data.repo,
    metrics: data.metrics,
    open_prs: data.open_prs,
    commits: data.commits,
    ecosystem: data.ecosystem,
    architects: data.architects
  }, null, 2) + '\n');

  updateHtmlPage('index.html', 'zh', data);
  updateHtmlPage('en/index.html', 'en', data);
  updateHtmlPage('ja/index.html', 'ja', data);

  writeUtf8NoBom(path.join(DOCS, 'llms.txt'), buildLlmsTxt(data));
  writeUtf8NoBom(path.join(DOCS, 'llms-full.txt'), buildLlmsFullTxt(data));
  writeUtf8NoBom(path.join(DOCS, 'index.md'), buildMarkdownCompanion('zh', data));
  writeUtf8NoBom(path.join(DOCS, 'en', 'index.md'), buildMarkdownCompanion('en', data));
  writeUtf8NoBom(path.join(DOCS, 'ja', 'index.md'), buildMarkdownCompanion('ja', data));
  writeUtf8NoBom(path.join(DOCS, 'sitemap.xml'), buildSitemapXml(data));
  writeUtf8NoBom(path.join(DOCS, 'feed.xml'), buildAtomFeed(data));

  console.log(`[bot] synced head=${data.repo.head_sha} source=${data.data_source} stars=${data.repo.stars} prs=${data.open_prs.length} changed=${data.changed} hash=${data.content_hash}`);
}

main().catch((err) => {
  console.error('[bot] failed:', err);
  process.exit(1);
});
