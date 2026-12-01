/* Read-only CineOS director board: renders /snapshot and /account from the local viewer. */
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[character]));

  const STAGES = { setup: "构思", script: "剧本", production: "制作", review: "审片", exported: "已导出" };
  const TASK_STATUS = {
    prepared: ["待提交", "wait"], submitted: ["已提交", "active"], queued: ["排队中", "active"],
    running: ["生成中", "active"], awaiting_vendor: ["处理中", "active"], downloading: ["下载中", "active"],
    unknown: ["待核实", "wait"], cancel_requested: ["正在取消", "active"], failed: ["任务失败", "failed"],
    canceled: ["已取消", "failed"], cancelled: ["已取消", "failed"], succeeded: ["已完成", "adopted"],
    complete: ["已完成", "adopted"], completed: ["已完成", "adopted"], adopted: ["已采用", "adopted"],
    review: ["待审片", "review"], storyboard: ["待生成", "wait"],
  };
  const ACTIVE_TASK = new Set(["prepared", "submitted", "queued", "running", "awaiting_vendor", "cancel_requested", "unknown"]);
  const CHIP_TONE = { wait: "", active: "blue", review: "violet", adopted: "green", failed: "red" };
  const ROLE_LABELS = {
    image: "生图", video: "视频", upscale: "超分", voice: "音色", voice_design: "音色设计",
    audio: "音频", still: "参考图", film: "成片",
  };
  const KIND_LABELS = { image: "图片", video: "视频", audio: "音频", voice: "音色", film: "成片", document: "文档" };
  const KEY_URL = "https://scenespine.cn/account/api-keys";
  const WALLET_URL = "https://scenespine.cn/account/wallet";
  const COVER = {
    character: ["cover--char-a", "cover--char-b", "cover--char-c", "cover--char-d"],
    location: ["cover--loc-a", "cover--loc-b", "cover--loc-c"],
    prop: ["cover--prop-a", "cover--prop-b", "cover--prop-c"],
  };

  const state = {
    tab: "board", shot: null, filter: "all", filtersOpen: true,
    collapsedScenes: new Set(),
    cat: "all", kind: "all", query: "",
    asset: null, form: null, compare: null,
  };
  const timeline = { index: 0, playing: false, timer: null, stageKey: "" };
  const keys = {
    script: "", tree: "", shotMonitor: "", shotBar: "", shotBody: "",
    assets: "", detail: "", timelineTrack: "", films: "", account: "",
  };
  let project = null;
  let account = null;
  let pollTimer = null;
  let refreshing = false;

  const isImage = (asset) => Boolean(asset?.media_type?.startsWith("image/"));
  const isVideo = (asset) => Boolean(asset?.media_type?.startsWith("video/"));
  const isAudio = (asset) => Boolean(asset?.media_type?.startsWith("audio/"));
  const isMedia = (asset) => isImage(asset) || isVideo(asset);
  const assetUrl = (id) => `asset/${encodeURIComponent(id)}`;
  const assetById = (id) => (project?.assets || []).find((asset) => asset.id === id) || null;
  const downloadUrl = (id) => `${assetUrl(id)}?download`;

  function formatDuration(value) {
    return Number.isFinite(value) ? `${value} 秒` : "";
  }

  function formatSize(value) {
    if (!Number.isFinite(value) || value < 0) return "";
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
    return `${(value / 1024 / 1024 / 1024).toFixed(2)} GB`;
  }

  function formatTime(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  }

  function shotEntries() {
    if (!project?.scenes) return [];
    return project.scenes.flatMap((scene) => (scene.shots || []).map((shot, index) => ({ scene, shot, index })));
  }

  function shotEntry(id) {
    return shotEntries().find((entry) => entry.shot.id === id) || null;
  }

  function tasksFor(target) {
    return (project?.tasks || []).filter((task) => task.target === target);
  }

  function assetsForShot(shotId) {
    const ids = new Set();
    for (const asset of project?.assets || []) {
      if (asset.target === shotId) ids.add(asset.id);
    }
    for (const task of tasksFor(shotId)) {
      if (task.asset_id) ids.add(task.asset_id);
      for (const id of task.asset_ids || []) ids.add(id);
    }
    return [...ids].map(assetById).filter(Boolean);
  }

  function statusForShot(shot) {
    const tasks = tasksFor(shot.id);
    const active = tasks.find((task) => ACTIVE_TASK.has(task.status));
    if (active) return TASK_STATUS[active.status] || ["处理中", "active"];
    if (shot.adopted_asset_id) return ["已采用", "adopted"];
    if (assetsForShot(shot.id).some((asset) => isVideo(asset))) return ["待审片", "review"];
    const last = tasks[tasks.length - 1];
    if (last) {
      const mapped = TASK_STATUS[last.status] || [last.status, "wait"];
      if (mapped[1] === "failed") return ["生成失败", "failed"];
      if (mapped[1] === "adopted") return ["待审片", "review"];
      return mapped;
    }
    return ["待生成", "wait"];
  }

  function primaryAsset(shot) {
    const adopted = assetById(shot.adopted_asset_id);
    if (isMedia(adopted)) return adopted;
    const candidates = assetsForShot(shot.id).filter(isMedia);
    const videos = candidates.filter(isVideo);
    if (videos.length) return videos[videos.length - 1];
    const images = candidates.filter(isImage);
    return images[images.length - 1] || null;
  }

  function mediaCandidates(shot) {
    const seen = new Set();
    return assetsForShot(shot.id).filter((asset) => {
      if (!isMedia(asset) || seen.has(asset.id)) return false;
      seen.add(asset.id);
      return true;
    });
  }

  function relationsFor(shot) {
    const rows = [];
    const characters = new Map((project?.characters || []).map((item) => [item.id, item]));
    for (const id of shot.character_ids || []) {
      const character = characters.get(id);
      if (!character) continue;
      const form = (character.forms || []).find((item) => item.kind === "default") || (character.forms || [])[0];
      rows.push({
        key: `character:${id}`, type: "character", icon: "i-user", label: character.title,
        sub: form?.name || "未定妆", avatar: String(character.title || "?").slice(0, 1),
      });
    }
    if (shot.location_id) {
      const location = (project?.locations || []).find((item) => item.id === shot.location_id);
      if (location) rows.push({ key: `location:${location.id}`, type: "location", icon: "i-pin", label: location.title, sub: "" });
    }
    for (const id of shot.prop_ids || []) {
      const prop = (project?.props || []).find((item) => item.id === id);
      if (prop) rows.push({ key: `prop:${prop.id}`, type: "prop", icon: "i-box", label: prop.title, sub: "" });
    }
    return rows;
  }

  function mediaMarkup(asset, className = "monitor-media") {
    if (!asset) return "";
    if (isImage(asset)) {
      return `<img class="${className}" src="${esc(assetUrl(asset.id))}" alt="${esc(asset.label)}" loading="lazy">`;
    }
    if (isVideo(asset)) {
      return `<video class="${className}" controls playsinline preload="metadata" src="${esc(assetUrl(asset.id))}"></video>`;
    }
    return "";
  }

  function thumbMarkup(asset) {
    if (isImage(asset)) return `<img src="${esc(assetUrl(asset.id))}" alt="" loading="lazy">`;
    if (isVideo(asset)) return `<video muted playsinline preload="metadata" src="${esc(assetUrl(asset.id))}"></video>`;
    return "";
  }

  function firstMedia(ids) {
    return (ids || []).map(assetById).find(isMedia) || null;
  }

  function entityCover(type, entity) {
    if (type === "character") {
      for (const form of entity.forms || []) {
        const asset = firstMedia([form.adopted_asset_id]) || firstMedia(form.reference_asset_ids);
        if (asset) return asset;
      }
      return null;
    }
    return firstMedia(entity.reference_asset_ids);
  }

  function boundEntityAssetIds() {
    const ids = new Set();
    for (const character of project?.characters || []) {
      if (character.voice_asset_id) ids.add(character.voice_asset_id);
      for (const form of character.forms || []) {
        if (form.adopted_asset_id) ids.add(form.adopted_asset_id);
        for (const id of form.reference_asset_ids || []) ids.add(id);
      }
    }
    for (const location of project?.locations || []) {
      for (const id of location.reference_asset_ids || []) ids.add(id);
    }
    for (const prop of project?.props || []) {
      for (const id of prop.reference_asset_ids || []) ids.add(id);
    }
    return ids;
  }

  function assetItems() {
    if (!project) return [];
    const items = [];
    const bound = boundEntityAssetIds();
    (project.characters || []).forEach((character, index) => {
      items.push({
        key: `character:${character.id}`, cat: "character", type: "角色", kind: "image",
        title: character.title, entity: character, entityType: "character", index, boundToEntity: false,
        coverAsset: entityCover("character", character),
        search: [character.title, character.description, ...(character.forms || []).map((form) => form.name)].join(" ").toLowerCase(),
      });
    });
    (project.locations || []).forEach((location, index) => {
      items.push({
        key: `location:${location.id}`, cat: "location", type: "场景", kind: "image",
        title: location.title, entity: location, entityType: "location", index, boundToEntity: false,
        coverAsset: entityCover("location", location),
        search: [location.title, location.description].join(" ").toLowerCase(),
      });
    });
    (project.props || []).forEach((prop, index) => {
      items.push({
        key: `prop:${prop.id}`, cat: "prop", type: "道具", kind: "image",
        title: prop.title, entity: prop, entityType: "prop", index, boundToEntity: false,
        coverAsset: entityCover("prop", prop),
        search: [prop.title, prop.description].join(" ").toLowerCase(),
      });
    });
    (project.assets || []).forEach((asset, index) => {
      const cat = asset.kind === "film" ? "film"
        : (asset.kind === "audio" || asset.kind === "voice") ? "audio"
          : (asset.kind === "image" || asset.kind === "video") ? "reference" : "misc";
      const kind = asset.kind === "film" ? "video"
        : (asset.kind === "voice" ? "audio" : asset.kind);
      items.push({
        key: `asset:${asset.id}`, cat, type: KIND_LABELS[asset.kind] || asset.kind, kind,
        title: asset.label || asset.id, asset, index, boundToEntity: bound.has(asset.id),
        coverAsset: isMedia(asset) ? asset : null,
        search: [asset.label, KIND_LABELS[asset.kind], asset.target, asset.source_asset_id].join(" ").toLowerCase(),
      });
    });
    return items;
  }

  function filmAssets() {
    return (project?.assets || []).filter((asset) => asset.kind === "film");
  }

  function setConnection(ok) {
    const label = $("#connection");
    const dot = $("#connectionDot");
    if (!label || !dot) return;
    label.textContent = ok
      ? `已同步 ${new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}`
      : "预览服务暂不可用，正在重连";
    dot.className = `dot ${ok ? "dot--green" : "dot--red"}`;
  }

  function renderHeader() {
    const shots = shotEntries();
    const items = assetItems();
    const allViewCount = items.filter((item) => !item.boundToEntity).length;
    const films = filmAssets();
    const adopted = shots.filter((entry) => entry.shot.adopted_asset_id).length;
    const name = $("#projectName");
    if (name) name.textContent = project?.title || "正在读取本地项目";
    const chip = $("#stageChip");
    if (chip) {
      const stage = STAGES[project?.stage];
      chip.hidden = !stage;
      if (stage) $("#stageLabel").textContent = stage;
    }
    if ($("#countScript")) $("#countScript").textContent = project?.script?.version ? `v${project.script.version}` : "0";
    if ($("#countShots")) $("#countShots").textContent = String(shots.length);
    if ($("#countAssets")) $("#countAssets").textContent = String(allViewCount);
    if ($("#countFilms")) $("#countFilms").textContent = String(films.length);
    if ($("#treeSummary")) {
      $("#treeSummary").textContent = `${project?.scenes?.length || 0} 场 · ${shots.length} 镜 · ${adopted} 镜已采用`;
    }
    document.title = project?.title ? `${project.title} · CineOS 导演板` : "CineOS 导演板";
  }

  function parseScriptSections(text) {
    const lines = String(text || "").split(/\r?\n/);
    const sections = [];
    let current = { id: "script-sec-0", title: "剧本概要", lines: [] };
    for (const line of lines) {
      const heading = line.match(/^##\s+(.+)$/);
      if (heading) {
        if (current.lines.some((row) => row.trim())) sections.push(current);
        current = { id: `script-sec-${sections.length + 1}`, title: heading[1].trim(), lines: [] };
      } else {
        current.lines.push(line);
      }
    }
    if (current.lines.some((row) => row.trim()) || !sections.length) sections.push(current);
    return sections;
  }

  function matchStoryboardScene(title) {
    const scenes = project?.scenes || [];
    if (!scenes.length) return null;
    const clean = title.replace(/^场景\s*\d*[：:]\s*/i, "").trim();
    return scenes.find((scene) => {
      const st = String(scene.title || "").trim();
      return st && (title.includes(st) || st.includes(clean) || clean.includes(st));
    }) || null;
  }

  function renderScriptLine(line) {
    const trimmed = line.trim();
    if (!trimmed) return "";
    if (trimmed.startsWith(">")) {
      return `<p class="script-line script-line--quote">${esc(trimmed.replace(/^>\s?/, ""))}</p>`;
    }
    if (trimmed.startsWith("△△")) {
      return `<p class="script-line script-line--key">${esc(trimmed)}</p>`;
    }
    if (trimmed.startsWith("△")) {
      return `<p class="script-line script-line--action">${esc(trimmed)}</p>`;
    }
    if (/^\*\[.+\]\*$/.test(trimmed)) {
      return `<p class="script-line script-line--transition">${esc(trimmed.replace(/^\*|\*$/g, ""))}</p>`;
    }
    return `<p class="script-line script-line--dialogue">${esc(line)}</p>`;
  }

  function renderScript() {
    const script = project?.script;
    const key = JSON.stringify([script, (project?.scenes || []).map((scene) => [scene.id, scene.title, scene.shots?.[0]?.id])]);
    if (key === keys.script) return;
    keys.script = key;
    const outline = $("#scriptOutline");
    const main = $("#scriptMain");
    const summary = $("#scriptSummary");
    if (!outline || !main) return;
    if (!script?.text) {
      if (summary) summary.textContent = "等待写入剧本";
      outline.innerHTML = '<p class="empty-state">Agent 写入剧本后，这里会生成场次目录。</p>';
      main.innerHTML = '<div class="card empty-state-card"><p>当前项目还没有写入剧本。在 Agent 对话里完成大纲和剧本后，执行 <code>script write</code> 即可在这里阅读。</p></div>';
      return;
    }
    const sections = parseScriptSections(script.text);
    const charCount = script.text.replace(/\s+/g, "").length;
    if (summary) summary.textContent = `v${script.version ?? 1} · ${sections.length} 段 · ${charCount} 字`;
    outline.innerHTML = sections.map((section) => `<button class="script-anchor" type="button" data-script-jump="${esc(section.id)}">
      <span>${esc(section.title)}</span>
    </button>`).join("");
    const sectionHtml = sections.map((section) => {
      const matched = matchStoryboardScene(section.title);
      const jumpBtn = matched?.shots?.[0]
        ? `<button class="btn btn--ghost btn--sm" type="button" data-jump-shot="${esc(matched.shots[0].id)}">去对应分镜</button>`
        : "";
      const body = section.lines.map(renderScriptLine).filter(Boolean).join("") || '<p class="quiet">本节暂无正文。</p>';
      return `<article class="script-scene" id="${esc(section.id)}">
        <div class="script-scene-head"><h2>${esc(section.title)}</h2>${jumpBtn}</div>
        <div class="script-lines">${body}</div>
      </article>`;
    }).join("");
    main.innerHTML = `
      <div class="card script-header">
        <div>
          <h1>${esc(project?.title || "项目剧本")} · 剧本 v${esc(script.version ?? 1)}</h1>
          <p>只读阅读视图 · 约 ${charCount} 字 · 共 ${sections.length} 个段落</p>
        </div>
        <div class="script-actions">
          <button class="btn btn--ghost btn--sm" type="button" data-copy-script="1"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制全文</button>
          <button class="btn btn--soft btn--sm" type="button" data-copy-text="${esc(`请根据当前剧本 v${script.version ?? 1} 修改：` )}" data-copy-label="改稿指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制改稿指令</button>
        </div>
      </div>
      <div class="card script-body">${sectionHtml}</div>`;
  }

  function extractCameraSummary(prompt) {
    if (!prompt) return "";
    const parts = [];
    for (const rawLine of String(prompt).split(/\r?\n/)) {
      const line = rawLine.trim();
      if (!line || line.startsWith("反向约束")) continue;
      const match = line.match(/^(\d+(?:\.\d+)?s\s*-\s*\d+(?:\.\d+)?s)\s*[，,]\s*([^，,。\n]+)(?:\s*[，,]\s*([^，,。\n]+))?/);
      if (match) {
        const [, timeRange, second, third] = match;
        const label = third ? `${second.trim()}·${third.trim()}` : second.trim();
        parts.push(`${timeRange.replace(/\s+/g, "")} ${label}`);
      }
    }
    return parts.join(" · ");
  }

  function resolveShotStagingView(scene, shot) {
    const staging = scene?.staging;
    if (!staging || shot?.staging_view === false) return null;
    const views = Array.isArray(staging.views) ? staging.views : [];
    if (!views.length) return null;
    if (typeof shot?.staging_view === "string" && shot.staging_view) {
      return views.find((row) => row.id === shot.staging_view) || null;
    }
    return views.find((row) => row.reference_asset_id) || null;
  }

  function shotReferenceItems(shot, scene) {
    const seenAssets = new Set();
    const ready = [];
    const pending = [];

    function pushAsset(assetId, sourceLabel) {
      if (!assetId || seenAssets.has(assetId)) return;
      const asset = assetById(assetId);
      if (!asset || (!isMedia(asset) && !isAudio(asset))) return;
      seenAssets.add(assetId);
      ready.push({ asset, sourceLabel });
    }

    for (const assetId of shot.reference_asset_ids || []) {
      pushAsset(assetId, "镜头指定");
    }

    const characters = new Map((project?.characters || []).map((item) => [item.id, item]));
    for (const id of shot.character_ids || []) {
      const character = characters.get(id);
      if (!character) continue;
      const forms = character.forms || [];
      const form = forms.find((item) => item.kind === "default") || forms[0] || null;
      const imgId = form?.adopted_asset_id || form?.reference_asset_ids?.[0] || null;
      if (imgId) {
        pushAsset(imgId, `角色 · ${character.title}`);
      } else {
        pending.push({
          jumpKey: `character:${id}`,
          kindLabel: "角色定妆",
          title: character.title,
          hint: "待补定妆图",
        });
      }
      if (character.voice_asset_id) {
        pushAsset(character.voice_asset_id, `音色 · ${character.title}`);
      }
    }

    const activeStagingView = resolveShotStagingView(scene, shot);
    if (activeStagingView?.reference_asset_id) {
      pushAsset(activeStagingView.reference_asset_id, `空间建立图 · ${activeStagingView.label || activeStagingView.id}`);
    }

    if (shot.location_id) {
      const location = (project?.locations || []).find((item) => item.id === shot.location_id);
      if (location) {
        const locImg = location.reference_asset_ids?.[0] || null;
        if (locImg) {
          pushAsset(locImg, `场景 · ${location.title}`);
        } else {
          pending.push({
            jumpKey: `location:${location.id}`,
            kindLabel: "场景概念",
            title: location.title,
            hint: "待补场景图",
          });
        }
      }
    }

    for (const id of shot.prop_ids || []) {
      const prop = (project?.props || []).find((item) => item.id === id);
      if (!prop) continue;
      const propImg = prop.reference_asset_ids?.[0] || null;
      if (propImg) {
        pushAsset(propImg, `道具 · ${prop.title}`);
      } else {
        pending.push({
          jumpKey: `prop:${prop.id}`,
          kindLabel: "关键道具",
          title: prop.title,
          hint: "待补道具图",
        });
      }
    }

    return { ready, pending };
  }

  function renderTree() {
    const entries = shotEntries();
    const collapsedList = [...state.collapsedScenes].sort();
    const key = JSON.stringify([
      entries.map((entry) => [entry.scene.id, entry.scene.title, entry.shot.id, entry.shot.title,
        entry.shot.duration_seconds, statusForShot(entry.shot)]),
      state.shot, state.filter, collapsedList,
    ]);
    if (key === keys.tree) return;
    keys.tree = key;
    const tree = $("#tree");
    if (!tree) return;
    if (!entries.length) {
      tree.innerHTML = '<p class="empty-state">Agent 写入分镜后会在这里显示。</p>';
      return;
    }
    const groups = new Map();
    for (const entry of entries) {
      if (!groups.has(entry.scene.id)) groups.set(entry.scene.id, { scene: entry.scene, entries: [] });
      groups.get(entry.scene.id).entries.push(entry);
    }
    const html = [];
    for (const { scene, entries: rows } of groups.values()) {
      let visible = false;
      const collapsed = state.collapsedScenes.has(scene.id);
      const buttons = rows.map(({ shot }) => {
        const [label, tone] = statusForShot(shot);
        const hidden = state.filter !== "all" && tone !== state.filter;
        if (!hidden) visible = true;
        return `<button class="shot-row${shot.id === state.shot ? " is-active" : ""}" type="button" data-shot="${esc(shot.id)}"${hidden ? " hidden" : ""}>
          <span class="status-dot status-dot--${tone}"></span>
          <span class="shot-main"><span class="shot-title">${esc(shot.title || shot.id)}</span><span class="shot-meta">${esc(label)}${formatDuration(shot.duration_seconds) ? ` · ${esc(formatDuration(shot.duration_seconds))}` : ""}</span></span>
        </button>`;
      }).join("");
      html.push(`<div class="scene-group${collapsed ? " is-collapsed" : ""}"${visible ? "" : " hidden"}><button class="scene-head" type="button" data-scene-toggle="${esc(scene.id)}" aria-expanded="${!collapsed}"><span class="scene-head-left"><svg class="icon icon--sm scene-chevron"><use href="#i-chevron"/></svg><strong>${esc(scene.title || scene.id)}</strong></span><span>${rows.length} 镜</span></button>${buttons}</div>`);
    }
    tree.innerHTML = html.join("");
  }

  function ensureShotScaffold(detail) {
    if (detail.dataset.hasShot === "1") return;
    detail.dataset.hasShot = "1";
    detail.innerHTML = `
      <div id="shotHeadMount"></div>
      <div class="monitor-card card">
        <div id="shotMonitorMount"></div>
        <div class="monitor-bar" id="shotBarMount"></div>
      </div>
      <div id="shotBodyMount"></div>`;
  }

  function renderShot(force = false) {
    const entry = shotEntry(state.shot);
    const detail = $("#shotDetail");
    if (!detail) return;
    if (!entry) {
      if (!force && keys.shotBody === "empty") return;
      detail.dataset.hasShot = "0";
      keys.shotMonitor = "";
      keys.shotBar = "";
      keys.shotBody = "empty";
      detail.innerHTML = '<div class="card empty-state-card"><p>Agent 写入分镜后，可以在这里看镜头、参考素材和生成进度。</p></div>';
      return;
    }
    ensureShotScaffold(detail);
    const { shot, scene, index } = entry;
    const tasks = tasksFor(shot.id);
    const media = mediaCandidates(shot);
    const primary = primaryAsset(shot);
    const compare = state.compare ? assetById(state.compare) : null;
    const comparable = compare && primary && compare.id !== primary.id ? compare : null;
    const refBundle = shotReferenceItems(shot, scene);
    const relations = relationsFor(shot);
    const [statusLabel, statusTone] = statusForShot(shot);

    const monitorKey = JSON.stringify([shot.id, primary?.id || null, comparable?.id || null]);
    if (force || monitorKey !== keys.shotMonitor) {
      keys.shotMonitor = monitorKey;
      const monitorMount = $("#shotMonitorMount");
      if (monitorMount) {
        monitorMount.innerHTML = primary
          ? `<div class="monitor ${comparable ? "is-split" : "has-media"}">
              <span class="monitor-tag">多模态 · 只读</span>
              ${mediaMarkup(primary)}
              ${comparable ? mediaMarkup(comparable) : ""}
            </div>`
          : `<div class="monitor">
              <span class="monitor-tag">多模态 · 只读</span>
              <div class="monitor-empty">
                <span class="monitor-icon"><svg class="icon"><use href="#i-film"/></svg></span>
                <strong>该镜头暂无可预览画面</strong>
                <span>Agent 生成后，候选视频会出现在这里</span>
              </div>
            </div>`;
      }
    }

    const barKey = JSON.stringify([shot.id, shot.adopted_asset_id || null, primary?.id || null, comparable?.id || null, media.map((item) => [item.id, item.label])]);
    if (force || barKey !== keys.shotBar) {
      keys.shotBar = barKey;
      const barMount = $("#shotBarMount");
      if (barMount) {
        let versionBar = '<span class="version-select">版本 <strong>—</strong></span><span>暂无其他候选版本可对比</span>';
        if (media.length > 1) {
          const options = media.map((asset) => `<option value="${esc(asset.id)}"${asset.id === (comparable?.id || primary?.id) ? " selected" : ""}>${esc(asset.label || asset.id)}${asset.id === primary?.id ? "（当前）" : ""}</option>`).join("");
          versionBar = `<label class="version-picker">版本 <select id="versionSelect" aria-label="选择对比版本">${options}</select></label><span>${comparable ? "A/B 对比中" : "只读对比"}</span>`;
        } else if (primary) {
          versionBar = `<span class="version-select">版本 <strong>${esc(primary.label || primary.id)}</strong></span><span>暂无其他候选版本可对比</span>`;
        }
        const actions = [];
        if (comparable && isVideo(primary) && isVideo(comparable)) {
          actions.push('<button class="btn btn--ghost btn--sm" id="syncPlayBtn" type="button">同步播放</button>');
        }
        if (primary && isVideo(primary) && primary.id !== shot.adopted_asset_id) {
          const adoptCmd = `请在 CineOS 中采用镜头 ${shot.id} 的候选视频 ${primary.id}`;
          actions.push(`<button class="btn btn--primary btn--sm" type="button" data-copy-text="${esc(adoptCmd)}" data-copy-label="采用指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制采用指令</button>`);
        }
        barMount.innerHTML = `${versionBar}${actions.length ? `<div class="monitor-bar-actions">${actions.join("")}</div>` : ""}`;
      }
    }

    const bodyKey = JSON.stringify([shot, scene.title, scene.staging || null, index, statusLabel, statusTone, tasks, relations, refBundle, primary?.id || null]);
    if (!force && bodyKey === keys.shotBody) return;
    keys.shotBody = bodyKey;

    const headMount = $("#shotHeadMount");
    if (headMount) {
      headMount.innerHTML = `
        <div class="detail-head">
          <div class="crumbs">${esc(scene.title || scene.id)} · 第 ${index + 1} 镜 · 键盘 ↑/↓ 切镜 · 空格播停</div>
          <div class="title-row"><h1>${esc(shot.title || shot.id)}</h1><span class="chip${CHIP_TONE[statusTone] ? ` chip--${CHIP_TONE[statusTone]}` : ""}">${esc(statusLabel)}</span></div>
          <div class="meta-row">
            <span>${esc(formatDuration(shot.duration_seconds) || "—")}</span><span class="sep"></span>
            <span class="mono">${esc(shot.id)}</span><span class="sep"></span><span>v${esc(shot.version ?? 0)}</span><span class="sep"></span>
            <button class="copy-btn" type="button" data-copy="shot"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制镜头 ID</button>
          </div>
        </div>`;
    }

    const relationHtml = relations.length
      ? relations.map((relation, idx) => `<button class="rel-chip" type="button" data-asset-jump="${esc(relation.key)}">
          ${relation.avatar ? `<span class="avatar avatar--${["a", "b", "c", "d"][idx % 4]}">${esc(relation.avatar)}</span>` : `<svg class="icon icon--sm"><use href="#${relation.icon}"/></svg>`}
          ${esc(relation.label)}${relation.sub ? `<span class="rel-sub">${esc(relation.sub)}</span>` : ""}
        </button>`).join("")
      : '<span class="quiet">未关联角色、场景或道具</span>';

    const quickCmds = [
      `<button class="btn btn--ghost btn--sm" type="button" data-copy-text="${esc(`请修改镜头 ${shot.id}（${shot.title || shot.id}）：`)}" data-copy-label="返修指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制返修指令</button>`,
    ];
    const videoTarget = shot.adopted_asset_id || (primary && isVideo(primary) ? primary.id : null);
    if (videoTarget) {
      quickCmds.push(`<button class="btn btn--ghost btn--sm" type="button" data-copy-text="${esc(`请对镜头 ${shot.id} 的视频 ${videoTarget} 报价并提交 1080p 超分`)}" data-copy-label="超分指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制超分指令</button>`);
    } else {
      quickCmds.push(`<button class="btn btn--ghost btn--sm" type="button" data-copy-text="${esc(`请为镜头 ${shot.id}（${shot.title || shot.id}）报价并生成视频`)}" data-copy-label="生成指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制生成指令</button>`);
    }

    const refCards = [
      ...refBundle.ready.map(({ asset, sourceLabel }) => `<button class="ref-card" type="button" data-asset-jump="asset:${esc(asset.id)}">
        <div class="ref-thumb ref-thumb--a">${thumbMarkup(asset)}<span>${esc(sourceLabel)}</span></div>
        <div class="ref-label"><strong>${esc(asset.label || asset.id)}</strong><span>${esc(KIND_LABELS[asset.kind] || "素材")} · 已就绪</span></div>
      </button>`),
      ...refBundle.pending.map((item) => `<button class="ref-card ref-card--pending" type="button" data-asset-jump="${esc(item.jumpKey)}">
        <div class="ref-thumb ref-thumb--pending"><span class="ref-pending-badge">${esc(item.hint)}</span><span>${esc(item.kindLabel)}</span></div>
        <div class="ref-label"><strong>${esc(item.title)}</strong><span>点击前往资产页补图</span></div>
      </button>`),
    ].join("");
    const refSummaryParts = [];
    if (refBundle.ready.length) refSummaryParts.push(`已就绪 ${refBundle.ready.length}`);
    if (refBundle.pending.length) refSummaryParts.push(`待补 ${refBundle.pending.length}`);
    const refSummaryText = refSummaryParts.length ? `只读 · ${refSummaryParts.join(" · ")}` : "只读 · 0 项";

    const descDialogueCards = [];
    if (shot.description) {
      descDialogueCards.push(`<article class="card info-card"><h2>镜头描述</h2><p>${esc(shot.description)}</p></article>`);
    }
    if (shot.dialogue) {
      descDialogueCards.push(`<article class="card info-card"><h2>台词</h2><p class="dialogue">${esc(shot.dialogue)}</p></article>`);
    }

    const extractedCamera = extractCameraSummary(shot.prompt);
    const cameraText = shot.camera || extractedCamera;
    const cameraAuto = !shot.camera && Boolean(extractedCamera);
    const cameraNotesCards = [];
    if (cameraText) {
      cameraNotesCards.push(`<article class="card info-card"><div class="card-head"><h2>运镜</h2>${cameraAuto ? '<span class="camera-tag">识别自提示词</span>' : ""}</div><p>${esc(cameraText)}</p></article>`);
    }
    if (shot.notes) {
      cameraNotesCards.push(`<article class="card info-card"><h2>备注</h2><p>${esc(shot.notes)}</p></article>`);
    }

    const taskRows = [...tasks].sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || ""))).map((task) => {
      const [label, tone] = TASK_STATUS[task.status] || [task.status, "wait"];
      const note = task.error ? ` · ${esc(task.error)}` : "";
      return `<li><span class="status-dot status-dot--${tone}"></span><span class="task-main"><span class="task-title">${esc(ROLE_LABELS[task.role] || task.role || "生成")}${note}</span><span class="task-meta">${esc(formatTime(task.updated_at || task.created_at))}</span></span><span class="chip${CHIP_TONE[tone] ? ` chip--${CHIP_TONE[tone]}` : ""}">${esc(label)}</span></li>`;
    }).join("");

    const staging = scene?.staging;
    const hasStagingContent = Boolean(
      staging && (
        staging.layout
        || staging.axis
        || (staging.seats || []).length
        || (staging.views || []).length
      ),
    );
    let stagingCardHtml = "";
    if (hasStagingContent) {
      const charMap = new Map((project?.characters || []).map((item) => [item.id, item]));
      const activeView = resolveShotStagingView(scene, shot);
      const metaRows = [];
      if (staging.layout) {
        metaRows.push(`<div class="staging-meta-row"><span>空间布局</span><p>${esc(staging.layout)}</p></div>`);
      }
      if (staging.axis) {
        metaRows.push(`<div class="staging-meta-row"><span>180° 轴线</span><p>${esc(staging.axis)}</p></div>`);
      }
      const seatChips = (staging.seats || []).map((seat) => {
        const person = seat.character_id ? charMap.get(seat.character_id)?.title || seat.character_id : (seat.label || "空位");
        return `<span class="staging-seat"><strong>${esc(seat.position)}</strong><span>${esc(person)}</span></span>`;
      }).join("");
      const viewCards = (staging.views || []).map((view) => {
        const asset = view.reference_asset_id ? assetById(view.reference_asset_id) : null;
        const isCurrent = Boolean(activeView && activeView.id === view.id);
        const badge = isCurrent ? "当前共用机位" : "空间机位";
        if (asset && (isMedia(asset) || isAudio(asset))) {
          return `<button class="staging-view-card${isCurrent ? " is-active" : ""}" type="button" data-asset-jump="asset:${esc(asset.id)}">
            <div class="staging-view-thumb">${thumbMarkup(asset)}<span class="staging-view-badge">${esc(badge)}</span></div>
            <div class="staging-view-body"><strong>${esc(view.label || view.id)}</strong><span>${esc(view.observation || asset.label || "已绑定建立图")}</span></div>
          </button>`;
        }
        return `<div class="staging-view-card staging-view-card--pending">
          <div class="staging-view-thumb staging-view-thumb--pending"><span class="ref-pending-badge">待补带人建立图</span></div>
          <div class="staging-view-body"><strong>${esc(view.label || view.id)}</strong><span>${esc(view.observation || "由 Agent 生成并执行 asset bind-staging 绑定")}</span></div>
        </div>`;
      }).join("");
      const stagingCount = [];
      if ((staging.seats || []).length) stagingCount.push(`${staging.seats.length} 个站位`);
      if ((staging.views || []).length) stagingCount.push(`${staging.views.length} 个机位`);
      const stagingSummary = shot.staging_view === false ? "本镜已停用建立图" : (stagingCount.join(" · ") || "空间基准");
      stagingCardHtml = `<article class="card info-card">
        <div class="card-head"><h2>场次空间调度与建立图</h2><span class="quiet">${esc(stagingSummary)}</span></div>
        ${metaRows.length ? `<div class="staging-meta">${metaRows.join("")}</div>` : ""}
        ${seatChips ? `<div class="staging-seats">${seatChips}</div>` : ""}
        ${viewCards ? `<div class="staging-views">${viewCards}</div>` : ""}
      </article>`;
    }

    const bodyMount = $("#shotBodyMount");
    if (bodyMount) {
      bodyMount.innerHTML = `
        <div class="detail">
          <div class="cmd-strip"><span class="cmd-strip-label">发给 Agent</span>${quickCmds.join("")}</div>
          <div class="relation-row"><span class="relation-label">本镜关联</span>${relationHtml}</div>
          ${descDialogueCards.length ? `<div class="${descDialogueCards.length > 1 ? "info-grid" : ""}">${descDialogueCards.join("")}</div>` : ""}
          <article class="card prompt-card">
            <div class="card-head"><h2>分镜提示词</h2>${shot.prompt ? '<button class="copy-btn" type="button" data-copy="prompt"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制提示词</button>' : ""}</div>
            <p class="prompt-text">${esc(shot.prompt || "Agent 还没有写入分镜提示词。")}</p>
          </article>
          ${cameraNotesCards.length ? `<div class="${cameraNotesCards.length > 1 ? "info-grid" : ""}">${cameraNotesCards.join("")}</div>` : ""}
          ${stagingCardHtml}
          <article class="card info-card">
            <div class="card-head"><h2>参考素材</h2><span class="quiet">${esc(refSummaryText)}</span></div>
            ${refCards ? `<div class="ref-grid">${refCards}</div>` : '<p class="quiet">本镜暂无参考素材。</p>'}
          </article>
          <article class="card info-card">
            <div class="card-head"><h2>生成任务</h2><span class="quiet">按更新时间</span></div>
            ${taskRows ? `<ol class="timeline">${taskRows}</ol>` : '<p class="quiet">本镜还没有生成任务。</p>'}
          </article>
        </div>`;
    }
  }

  function countBy(items) {
    const counts = { all: 0, film: 0, character: 0, location: 0, prop: 0, reference: 0, audio: 0, misc: 0 };
    for (const item of items) {
      counts[item.cat] = (counts[item.cat] || 0) + 1;
      if (!item.boundToEntity) counts.all += 1;
    }
    return counts;
  }

  function coverMarkup(item, index) {
    const label = `<span class="cover-label">${esc(item.type)}</span>`;
    const cover = item.coverAsset;
    if (isImage(cover)) {
      return `<div class="asset-cover">${thumbMarkup(cover)}${label}</div>`;
    }
    if (isVideo(cover)) {
      return `<div class="asset-cover">${thumbMarkup(cover)}${label}<svg class="icon cover-icon"><use href="#i-play"/></svg></div>`;
    }
    if (isAudio(cover) || item.cat === "audio") {
      return `<div class="asset-cover cover--audio">${label}<svg class="icon cover-icon"><use href="#i-audio"/></svg></div>`;
    }
    if (item.cat === "film") {
      return `<div class="asset-cover cover--film">${label}<svg class="icon cover-icon"><use href="#i-film"/></svg></div>`;
    }
    const palette = COVER[item.entityType] || ["cover--ref-a", "cover--ref-b"];
    const tone = palette[index % palette.length];
    const icon = item.cat === "character" ? "i-user" : item.cat === "location" ? "i-pin" : item.cat === "prop" ? "i-box" : "i-folder";
    return `<div class="asset-cover ${tone}">${label}<svg class="icon cover-icon"><use href="#${icon}"/></svg></div>`;
  }

  function cardBody(item) {
    let subtitle = "";
    const chips = [];
    if (item.cat === "character") {
      const character = item.entity;
      const forms = character.forms || [];
      const hasVoice = Boolean(character.voice_asset_id);
      subtitle = `${forms.length} 套形象 · ${hasVoice ? "音色已绑定" : "未绑定音色"}`;
      if (!forms.length) chips.push('<span class="chip chip--amber">缺定妆</span>');
      if (!hasVoice) chips.push('<span class="chip chip--amber">缺音色</span>');
      if (forms.length) chips.push(`<span class="chip">${esc(forms[0].name)}</span>`);
    } else if (item.cat === "location" || item.cat === "prop") {
      const refs = (item.entity.reference_asset_ids || []).length;
      subtitle = `${refs} 张参考`;
      if (!refs) chips.push('<span class="chip chip--amber">缺参考</span>');
      else chips.push(`<span class="chip chip--blue">${refs} 张参考</span>`);
    } else {
      const asset = item.asset;
      subtitle = `${KIND_LABELS[asset.kind] || asset.kind}${asset.size_bytes ? ` · ${formatSize(asset.size_bytes)}` : ""}`;
      if (asset.kind === "film") chips.push('<span class="chip chip--green">成片</span>');
    }
    return `<div class="asset-body"><div class="asset-title"><strong>${esc(item.title || "未命名")}</strong>${chips.slice(0, 2).join("")}</div><div class="asset-sub">${esc(subtitle)}</div>${chips.length > 2 ? `<div class="asset-chips">${chips.slice(2).join("")}</div>` : ""}</div>`;
  }

  function syncFilters() {
    $$(".rail-row").forEach((row) => row.classList.toggle("is-active", row.dataset.cat === state.cat));
    $$(".kind-chip").forEach((chip) => chip.setAttribute("aria-pressed", String(chip.dataset.kind === state.kind)));
    const search = $("#assetSearch");
    if (search && search.value !== state.query) search.value = state.query;
  }

  function visibleAssetItems() {
    const query = state.query.trim().toLowerCase();
    const dedupeInAll = state.cat === "all" && state.kind === "all" && !query;
    return assetItems().filter((item) => {
      if (dedupeInAll && item.boundToEntity) return false;
      const catOk = state.cat === "all" || item.cat === state.cat;
      const kindOk = state.kind === "all" || item.kind === state.kind;
      const queryOk = !query || (item.search || "").includes(query);
      return catOk && kindOk && queryOk;
    });
  }

  function renderAssets(force = false) {
    const items = assetItems();
    const counts = countBy(items);
    for (const node of $$("[data-count]")) node.textContent = String(counts[node.dataset.count] ?? 0);
    if ($("#assetTotal")) $("#assetTotal").textContent = `${counts.all} 项`;
    syncFilters();
    const visible = visibleAssetItems();
    if (!state.asset || !visible.some((item) => item.key === state.asset)) {
      state.asset = visible[0]?.key || null;
      state.form = null;
    }
    const key = JSON.stringify([items, visible.map((item) => item.key), state.asset, state.cat, state.kind, state.query]);
    if (!force && key === keys.assets) {
      renderAssetDetail();
      return;
    }
    keys.assets = key;
    const grid = $("#assetGrid");
    if (grid) {
      grid.innerHTML = visible.length
        ? visible.map((item, index) => `<button class="asset-card${item.key === state.asset ? " is-active" : ""}" type="button" data-asset-key="${esc(item.key)}">${coverMarkup(item, index)}${cardBody(item)}</button>`).join("")
        : '<p class="empty-state">当前筛选下没有资产。Agent 写入角色、场景、道具或素材后会显示在这里。</p>';
    }
    renderAssetDetail();
  }

  function detailCover(item) {
    const cover = item.coverAsset;
    if (isImage(cover)) return `<div class="detail-cover"><img src="${esc(assetUrl(cover.id))}" alt=""> <span>${esc(item.type)} · ${esc(item.title)}</span></div>`;
    if (isVideo(cover)) return `<div class="detail-cover"><video controls muted playsinline preload="metadata" src="${esc(assetUrl(cover.id))}"></video><span>${esc(item.type)} · ${esc(item.title)}</span></div>`;
    const tone = item.cat === "character" ? "cover--char-a" : item.cat === "location" ? "cover--loc-a" : item.cat === "prop" ? "cover--prop-a" : "cover--ref-a";
    return `<div class="detail-cover ${tone}"><span>${esc(item.type)} · ${esc(item.title)}</span></div>`;
  }

  function voiceBlock(character) {
    const voice = assetById(character.voice_asset_id);
    if (!voice) {
      return '<div class="readonly-note"><svg class="icon icon--sm"><use href="#i-alert"/></svg>还没有绑定音色。Agent 可以在对话中生成或绑定参考音色。</div>';
    }
    if (!isAudio(voice)) {
      return '<p class="quiet">音色绑定指向的资产不是音频，请让 Agent 重新绑定。</p>';
    }
    return `<div class="voice-row"><span class="balance-icon"><svg class="icon"><use href="#i-audio"/></svg></span><audio controls preload="metadata" src="${esc(assetUrl(voice.id))}"></audio><span class="voice-meta"><strong>${esc(voice.label || "参考音色")}</strong><span>${esc(KIND_LABELS[voice.kind] || "音频")}</span></span></div>`;
  }

  function renderCharacterDetail(item) {
    const character = item.entity;
    const forms = character.forms || [];
    const selected = forms.find((form) => form.id === state.form) || forms[0] || null;
    const formChips = forms.map((form) => `<button class="form-chip" type="button" data-form="${esc(form.id)}" aria-pressed="${form.id === selected?.id}">${esc(form.name)}</button>`).join("");
    const referenceIds = selected ? [...new Set([...(selected.reference_asset_ids || []), ...(selected.adopted_asset_id ? [selected.adopted_asset_id] : [])])] : [];
    const gallery = referenceIds.map((id, index) => {
      const asset = assetById(id);
      if (!asset) return "";
      const adopted = asset.id === selected?.adopted_asset_id;
      return `<div class="form-card"><div class="form-thumb form-thumb--${["a", "b", "c"][index % 3]}">${thumbMarkup(asset)}<span>${esc(asset.label || asset.id)}</span></div><p>${adopted ? "当前采用 · " : ""}${esc(KIND_LABELS[asset.kind] || "素材")}</p></div>`;
    }).join("");
    const actionBtns = [];
    if (!referenceIds.length) {
      actionBtns.push(`<button class="btn btn--soft btn--sm" type="button" data-copy-text="${esc(`请为角色 ${character.title}（${character.id}）生成定妆图并采用`)}" data-copy-label="补图指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制补图指令</button>`);
    }
    if (!character.voice_asset_id) {
      actionBtns.push(`<button class="btn btn--soft btn--sm" type="button" data-copy-text="${esc(`请为角色 ${character.title}（${character.id}）设计参考音色`)}" data-copy-label="配音指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制配音指令</button>`);
    }
    return `<div class="detail-cover-wrap">${detailCover(item)}</div>
      <div class="detail-head"><div><h2>${esc(character.title)}</h2><p>${forms.length} 套形象 · ${character.voice_asset_id ? "音色已绑定" : "缺音色"}</p></div><span class="chip chip--violet">角色</span></div>
      ${character.description ? `<p class="detail-desc">${esc(character.description)}</p>` : ""}
      ${actionBtns.length ? `<div class="entity-actions">${actionBtns.join("")}</div>` : ""}
      <div class="detail-section"><div class="section-head"><h3>音色</h3><span class="chip ${character.voice_asset_id ? "chip--green" : "chip--amber"}">${character.voice_asset_id ? "已绑定" : "未绑定"}</span></div>${voiceBlock(character)}</div>
      <div class="detail-section"><div class="section-head"><h3>形象与服装</h3><span class="quiet">${forms.length} 套</span></div>
        ${forms.length ? `<div class="form-chips">${formChips}</div>${gallery ? `<div class="form-gallery">${gallery}</div>` : '<p class="quiet">这套形象还没有参考图。</p>'}` : '<p class="quiet">Agent 还没有写入形象或服装参考。</p>'}
      </div>
      <div class="readonly-note"><svg class="icon icon--sm"><use href="#i-lock"/></svg>只读：音色、形象与绑定关系由 Agent 维护，这里只做展示。</div>`;
  }

  function renderEntityDetail(item) {
    const entity = item.entity;
    const refs = (entity.reference_asset_ids || []).map(assetById).filter(Boolean);
    const referenceCards = refs.map((asset, index) => `<div class="ref-card"><div class="ref-thumb ref-thumb--${["a", "b", "c", "d"][index % 4]}">${thumbMarkup(asset)}<span>${esc(KIND_LABELS[asset.kind] || "素材")}</span></div><div class="ref-label"><strong>${esc(asset.label || asset.id)}</strong><span>${esc(KIND_LABELS[asset.kind] || "素材")}</span></div></div>`).join("");
    const cmd = `请为${item.type} ${entity.title}（${entity.id}）生成参考图并采用`;
    return `${detailCover(item)}
      <div class="detail-head"><div><h2>${esc(entity.title)}</h2><p>${refs.length} 张参考</p></div><span class="chip">${esc(item.type)}</span></div>
      ${entity.description ? `<p class="detail-desc">${esc(entity.description)}</p>` : ""}
      ${!refs.length ? `<div class="entity-actions"><button class="btn btn--soft btn--sm" type="button" data-copy-text="${esc(cmd)}" data-copy-label="补图指令"><svg class="icon icon--sm"><use href="#i-copy"/></svg>复制补图指令</button></div>` : ""}
      <div class="detail-section"><div class="section-head"><h3>参考图</h3><span class="quiet">只读</span></div>${referenceCards ? `<div class="ref-grid ref-grid--detail">${referenceCards}</div>` : '<p class="quiet">还没有参考图。</p>'}</div>
      <div class="readonly-note"><svg class="icon icon--sm"><use href="#i-lock"/></svg>只读：${esc(item.type)}的参考图与归属由 Agent 维护。</div>`;
  }

  function renderFileDetail(item) {
    const asset = item.asset;
    let preview = `<div class="detail-cover cover--ref-a"><span>${esc(KIND_LABELS[asset.kind] || asset.kind)}</span></div>`;
    if (isImage(asset)) preview = `<div class="detail-cover"><img src="${esc(assetUrl(asset.id))}" alt=""> <span>${esc(asset.label || asset.id)}</span></div>`;
    else if (isVideo(asset)) preview = `<div class="detail-cover"><video controls playsinline preload="metadata" src="${esc(assetUrl(asset.id))}"></video><span>${esc(asset.label || asset.id)}</span></div>`;
    else if (isAudio(asset)) preview = `<div class="detail-cover cover--audio"><span>${esc(asset.label || asset.id)}</span><svg class="icon cover-icon icon--media"><use href="#i-audio"/></svg></div>`;
    const facts = [
      ["类型", KIND_LABELS[asset.kind] || asset.kind],
      ["大小", formatSize(asset.size_bytes) || "—"],
      ["归属", asset.target || "未归类"],
      ["创建", formatTime(asset.created_at) || "—"],
      ["ID", asset.id],
    ].map(([key, value]) => `<div class="fact"><dt>${esc(key)}</dt><dd>${esc(value)}</dd></div>`).join("");
    const player = isAudio(asset) ? `<audio class="asset-audio" controls preload="metadata" src="${esc(assetUrl(asset.id))}"></audio>` : "";
    return `${preview}
      <div class="detail-head"><div><h2>${esc(asset.label || asset.id)}</h2><p>${esc(KIND_LABELS[asset.kind] || asset.kind)}</p></div><span class="chip">文件</span></div>
      ${asset.description ? `<p class="detail-desc">${esc(asset.description)}</p>` : ""}
      ${player}
      <div class="detail-section"><div class="section-head"><h3>信息</h3></div><dl class="fact-list">${facts}</dl></div>
      <div class="detail-section"><div class="section-head"><h3>下载</h3></div><a class="btn btn--ghost btn--sm" href="${esc(downloadUrl(asset.id))}" download>下载原文件</a></div>
      <div class="readonly-note"><svg class="icon icon--sm"><use href="#i-lock"/></svg>只读：资产内容由 Agent 维护。</div>`;
  }

  function renderAssetDetail() {
    const detail = $("#assetDetail");
    if (!detail) return;
    const item = assetItems().find((entry) => entry.key === state.asset);
    const key = JSON.stringify([item, state.form]);
    if (key === keys.detail) return;
    keys.detail = key;
    if (!item) {
      detail.innerHTML = '<p class="empty-state">选择左侧资产查看详情。</p>';
      return;
    }
    detail.innerHTML = item.cat === "character" ? renderCharacterDetail(item)
      : (item.cat === "location" || item.cat === "prop") ? renderEntityDetail(item)
        : renderFileDetail(item);
  }

  function clearTimelineTimer() {
    if (timeline.timer) {
      window.clearTimeout(timeline.timer);
      timeline.timer = null;
    }
  }

  function stopTimelinePlayback() {
    clearTimelineTimer();
    timeline.playing = false;
    const video = $("#timelineVideo");
    if (video && !video.paused) video.pause();
    const btn = $("#timelineToggleBtn");
    if (btn) btn.innerHTML = '<svg class="icon icon--sm"><use href="#i-play"/></svg>连播粗剪';
  }

  function advanceTimeline(nextIndex, keepPlaying = true) {
    const entries = shotEntries();
    clearTimelineTimer();
    if (!entries.length) return;
    if (nextIndex >= entries.length) {
      stopTimelinePlayback();
      notify("时间线连播完成");
      return;
    }
    timeline.index = Math.max(0, nextIndex);
    timeline.playing = keepPlaying;
    renderTimeline(true);
  }

  function renderTimeline(forceStage = false) {
    const mount = $("#timelinePreview");
    if (!mount) return;
    const entries = shotEntries();
    if (!entries.length) {
      clearTimelineTimer();
      timeline.stageKey = "";
      keys.timelineTrack = "";
      mount.innerHTML = `<div class="timeline-head"><div><h2>时间线连播（粗剪预演）</h2><p>写入分镜并采用镜头视频后，可按顺序连播审节奏。</p></div></div>
        <p class="empty-state">当前项目还没有分镜，暂时无法预览时间线。</p>`;
      return;
    }
    if (timeline.index >= entries.length) timeline.index = 0;
    const current = entries[timeline.index];
    const adopted = current.shot.adopted_asset_id ? assetById(current.shot.adopted_asset_id) : null;
    const playable = adopted && isVideo(adopted) ? adopted : null;
    const adoptedCount = entries.filter((entry) => {
      const a = entry.shot.adopted_asset_id ? assetById(entry.shot.adopted_asset_id) : null;
      return Boolean(a && isVideo(a));
    }).length;
    const totalSeconds = entries.reduce((sum, entry) => sum + (Number(entry.shot.duration_seconds) || 0), 0);

    if (!mount.querySelector("#timelineStage")) {
      mount.innerHTML = `
        <div class="timeline-head">
          <div>
            <h2>时间线连播（粗剪预演）</h2>
            <p id="timelineMeta"></p>
          </div>
          <div class="timeline-controls">
            <button class="btn btn--ghost btn--sm" id="timelinePrevBtn" type="button"><svg class="icon icon--sm"><use href="#i-prev"/></svg>上一镜</button>
            <button class="btn btn--primary btn--sm" id="timelineToggleBtn" type="button"><svg class="icon icon--sm"><use href="#i-play"/></svg>连播粗剪</button>
            <button class="btn btn--ghost btn--sm" id="timelineNextBtn" type="button">下一镜<svg class="icon icon--sm"><use href="#i-next"/></svg></button>
          </div>
        </div>
        <div class="timeline-stage" id="timelineStage"></div>
        <div class="timeline-track" id="timelineTrack"></div>`;
    }

    const meta = $("#timelineMeta");
    if (meta) {
      meta.textContent = `当前：第 ${timeline.index + 1}/${entries.length} 镜 · ${current.shot.title || current.shot.id} · 已采用 ${adoptedCount}/${entries.length} 镜 · 总长约 ${totalSeconds} 秒`;
    }
    const toggleBtn = $("#timelineToggleBtn");
    if (toggleBtn) {
      toggleBtn.innerHTML = timeline.playing
        ? '<svg class="icon icon--sm"><use href="#i-pause"/></svg>暂停连播'
        : '<svg class="icon icon--sm"><use href="#i-play"/></svg>连播粗剪';
    }

    const stageKey = `${current.shot.id}:${playable?.id || "gap"}`;
    const stage = $("#timelineStage");
    if (stage && (forceStage || stageKey !== timeline.stageKey)) {
      timeline.stageKey = stageKey;
      clearTimelineTimer();
      if (playable) {
        stage.innerHTML = `<video id="timelineVideo" controls playsinline preload="auto" src="${esc(assetUrl(playable.id))}"></video>`;
        const video = $("#timelineVideo", stage);
        if (video) {
          video.addEventListener("ended", () => {
            if (timeline.playing) advanceTimeline(timeline.index + 1, true);
          });
          if (timeline.playing) void video.play().catch(() => {});
        }
      } else {
        const nextAdoptedIdx = entries.findIndex((entry, idx) => {
          if (idx <= timeline.index) return false;
          const a = entry.shot.adopted_asset_id ? assetById(entry.shot.adopted_asset_id) : null;
          return Boolean(a && isVideo(a));
        });
        stage.innerHTML = `<div class="timeline-gap">
          <span class="chip chip--amber">未采用镜头占位 · ${esc(formatDuration(current.shot.duration_seconds) || "—")}</span>
          <strong>${esc(current.shot.title || current.shot.id)}</strong>
          <span>${esc(current.shot.description || current.shot.prompt || "该镜头尚未采用视频，粗剪时将按占位跳过")}</span>
          ${nextAdoptedIdx >= 0 ? `<button class="btn btn--soft btn--sm" type="button" data-timeline-jump="${nextAdoptedIdx}">跳到下一已采用镜</button>` : ""}
        </div>`;
        if (timeline.playing) {
          timeline.timer = window.setTimeout(() => advanceTimeline(timeline.index + 1, true), 2000);
        }
      }
    } else if (timeline.playing && playable) {
      const video = $("#timelineVideo");
      if (video && video.paused) void video.play().catch(() => {});
    }

    const trackKey = JSON.stringify([
      entries.map((entry) => [entry.shot.id, entry.shot.title, entry.shot.duration_seconds, entry.shot.adopted_asset_id]),
      timeline.index,
    ]);
    if (trackKey !== keys.timelineTrack) {
      keys.timelineTrack = trackKey;
      const track = $("#timelineTrack");
      if (track) {
        track.innerHTML = entries.map((entry, idx) => {
          const hasVideo = Boolean(entry.shot.adopted_asset_id && isVideo(assetById(entry.shot.adopted_asset_id)));
          const tier = Math.min(5, Math.max(1, Math.round((Number(entry.shot.duration_seconds) || 3) / 3)));
          return `<button class="timeline-seg timeline-seg--${tier}${idx === timeline.index ? " is-active" : ""}${hasVideo ? "" : " is-missing"}" type="button" data-timeline-seg="${idx}">
            <span class="timeline-seg-top"><span class="status-dot status-dot--${hasVideo ? "adopted" : "wait"}"></span><span>${esc(entry.shot.title || entry.shot.id)}</span></span>
            <span class="timeline-seg-meta">${esc(formatDuration(entry.shot.duration_seconds) || "—")} · ${hasVideo ? "已采用" : "占位"}</span>
          </button>`;
        }).join("");
      }
    }
  }

  function renderFilms() {
    renderTimeline(false);
    const films = filmAssets();
    const key = JSON.stringify(films);
    if (key === keys.films) return;
    keys.films = key;
    if ($("#filmCount")) $("#filmCount").innerHTML = `<svg class="icon icon--sm"><use href="#i-film"/></svg>${films.length} 个成片`;
    const grid = $("#filmGrid");
    if (!grid) return;
    grid.innerHTML = films.length
      ? films.map((asset) => `<article class="film-card card">
          <div class="film-cover">${isVideo(asset) ? `<video controls playsinline preload="metadata" src="${esc(assetUrl(asset.id))}"></video>` : '<svg class="icon"><use href="#i-film"/></svg>'}</div>
          <div class="film-body"><div class="film-title"><strong>${esc(asset.label || asset.id)}</strong><a class="icon-btn" href="${esc(downloadUrl(asset.id))}" download aria-label="下载成片"><svg class="icon icon--sm"><use href="#i-download"/></svg></a></div>
          <div class="film-meta">${esc(KIND_LABELS[asset.kind] || asset.kind)}${asset.size_bytes ? ` · ${esc(formatSize(asset.size_bytes))}` : ""}${asset.created_at ? ` · ${esc(formatTime(asset.created_at))}` : ""}</div></div>
        </article>`).join("")
      : '<p class="empty-state">Agent 导出粗剪或正式成片后会显示在这里。</p>';
  }

  function renderAccount() {
    const chip = $("#accountChip");
    if (!chip) return;
    const key = JSON.stringify(account);
    if (key === keys.account) return;
    keys.account = key;
    chip.replaceChildren();
    const icon = document.createElement("span");
    icon.className = "balance-icon";
    icon.innerHTML = '<svg class="icon"><use href="#i-wallet"/></svg>';
    chip.append(icon);
    const copy = document.createElement("div");
    copy.className = "balance-copy";
    const label = document.createElement("span");
    label.className = "balance-label";
    const value = document.createElement("span");
    value.className = "balance-value";
    if (account?.connected) {
      label.textContent = "积分余额";
      value.textContent = Number(account.available_credits).toLocaleString("zh-CN");
    } else if (account?.mode === "custom") {
      label.textContent = "影脉账号";
      value.textContent = "自接渠道";
      value.classList.add("balance-value--muted");
    } else if (account) {
      label.textContent = "影脉账号";
      value.textContent = "未连接";
      value.classList.add("balance-value--muted");
    } else {
      label.textContent = "影脉账号";
      value.textContent = "读取中…";
      value.classList.add("balance-value--muted");
    }
    copy.append(label, value);
    chip.append(copy);
    if (account?.connected) {
      const link = document.createElement("a");
      link.className = "btn btn--primary btn--sm";
      link.href = account.wallet_url || WALLET_URL;
      link.target = "_blank";
      link.rel = "noreferrer";
      link.textContent = "充值";
      chip.append(link);
    } else if (account && account.mode !== "custom") {
      const btn = document.createElement("button");
      btn.className = "btn btn--ghost btn--sm";
      btn.type = "button";
      btn.id = "openConnectBtn";
      btn.textContent = account.has_saved_key ? "管理密钥" : "连接账号";
      chip.append(btn);
    }
    chip.title = account?.message || "";
  }

  function ensureSelection() {
    const entries = shotEntries();
    if (!entries.length) {
      state.shot = null;
    } else if (!entries.some((entry) => entry.shot.id === state.shot)) {
      state.shot = entries[0].shot.id;
      state.compare = null;
    }
    const items = assetItems();
    if (state.asset && !items.some((item) => item.key === state.asset)) state.asset = null;
  }

  function renderAll() {
    renderHeader();
    if (state.tab === "script") renderScript();
    renderTree();
    renderShot();
    if (state.tab === "assets") renderAssets();
    if (state.tab === "films") renderFilms();
    renderAccount();
  }

  function pauseNonActiveMedia(nextTab) {
    if (nextTab !== "board") {
      $$("#shotMonitorMount video").forEach((video) => { if (!video.paused) video.pause(); });
    }
    if (nextTab !== "films") {
      stopTimelinePlayback();
    }
  }

  function setTab(tab) {
    pauseNonActiveMedia(tab);
    state.tab = tab;
    $$(".tab").forEach((button) => button.setAttribute("aria-selected", String(button.dataset.tab === tab)));
    const views = {
      script: $("#view-script"),
      board: $("#view-board"),
      assets: $("#view-assets"),
      films: $("#view-films"),
    };
    Object.entries(views).forEach(([name, node]) => { if (node) node.hidden = name !== tab; });
    const context = {
      script: "只读剧本 · 可按场次目录阅读或跳转到对应分镜",
      board: "只读模式 · 键盘 ↑/↓ 切镜 · 空格播停 · 修改请在 Agent 对话中完成",
      assets: "资产由 Agent 维护 · 「全部视图」已折叠实体绑定文件，切换分类可查原文件",
      films: "支持逐镜连播预演粗剪节奏 · 导出成片可在下方下载",
    };
    if ($("#tabContext")) $("#tabContext").textContent = context[tab] || context.board;
    if (tab === "script") renderScript();
    if (tab === "assets") renderAssets();
    if (tab === "films") renderFilms();
  }

  function openAsset(key) {
    state.asset = key;
    state.form = null;
    state.cat = "all";
    state.kind = "all";
    state.query = "";
    setTab("assets");
    renderAssets(true);
    window.setTimeout(() => $("#assetDetail")?.scrollIntoView({ behavior: "smooth", block: "nearest" }), 0);
  }

  function selectAsset(key) {
    state.asset = key;
    state.form = null;
    renderAssets(true);
  }

  function legacyCopy(text) {
    try {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.className = "sprite";
      document.body.append(area);
      area.focus();
      area.select();
      area.setSelectionRange(0, area.value.length);
      const ok = document.execCommand("copy");
      area.remove();
      return Boolean(ok);
    } catch {
      return false;
    }
  }

  function showCopyFallback(text, label) {
    const modal = $("#copyFallbackModal");
    const box = $("#copyFallbackInput");
    const desc = $("#copyFallbackDesc");
    if (!modal || !box) {
      notify("当前环境不支持剪贴板，请手动选中文本");
      return;
    }
    if (desc) desc.textContent = `当前预览环境限制了自动剪贴板写入，请按 Cmd+C / Ctrl+C 复制「${label}」：`;
    box.value = text;
    modal.hidden = false;
    window.setTimeout(() => {
      box.focus();
      box.select();
    }, 0);
  }

  function copyText(text, label) {
    if (!text) return;
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text)
        .then(() => notify(`${label}已复制`))
        .catch(() => {
          if (legacyCopy(text)) notify(`${label}已复制`);
          else showCopyFallback(text, label);
        });
      return;
    }
    if (legacyCopy(text)) notify(`${label}已复制`);
    else showCopyFallback(text, label);
  }

  function openConnectModal() {
    const modal = $("#connectModal");
    if (!modal) return;
    const link = $("#connectKeyLink");
    if (link) link.href = account?.key_url || KEY_URL;
    const status = $("#connectModalStatus");
    if (status) {
      status.hidden = true;
      status.classList.remove("is-error");
      status.textContent = "";
      if (account?.has_saved_key) {
        status.hidden = false;
        status.textContent = account?.message || "本机已保存 API Key（~/.config/scenespine/api_key）。";
      }
    }
    const input = $("#connectKeyInput");
    if (input) input.value = "";
    modal.hidden = false;
    window.setTimeout(() => input?.focus(), 0);
  }

  function closeModal(id) {
    const modal = document.getElementById(id);
    if (modal) modal.hidden = true;
  }

  async function saveAccountKey(event) {
    event.preventDefault();
    const input = $("#connectKeyInput");
    const submit = $("#connectKeySubmit");
    const status = $("#connectModalStatus");
    const key = (input?.value || "").trim();
    if (!key) {
      if (status) {
        status.hidden = false;
        status.classList.add("is-error");
        status.textContent = "请先粘贴影脉 API Key。";
      }
      input?.focus();
      return;
    }
    if (submit) submit.disabled = true;
    try {
      const response = await fetch("account/key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: key }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok || !payload.ok) {
        throw new Error(payload.error || "保存失败，请检查密钥格式。");
      }
      if (payload.account) {
        account = payload.account;
        renderAccount();
      } else {
        await loadAccount();
      }
      if (input) input.value = "";
      if (status) {
        status.hidden = false;
        status.classList.remove("is-error");
        status.textContent = account?.connected
          ? `已保存并连接成功！当前可用积分：${Number(account.available_credits).toLocaleString("zh-CN")}`
          : `API Key 已保存到 ${payload.saved_path}。${account?.message || "若尚未安装媒体 Skill，可复制下方指令发给 Agent 安装。"}`;
      }
      notify("API Key 已保存到本机");
    } catch (error) {
      if (status) {
        status.hidden = false;
        status.classList.add("is-error");
        status.textContent = error?.message || "保存失败，请稍后重试。";
      }
    } finally {
      if (submit) submit.disabled = false;
    }
  }

  let toastTimer = null;
  function notify(message) {
    const toast = $("#toast");
    if (!toast) return;
    toast.textContent = message;
    toast.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => toast.classList.remove("is-on"), 1600);
  }

  async function loadAccount() {
    try {
      const response = await fetch("account", { cache: "no-store" });
      if (!response.ok) throw new Error("account unavailable");
      account = await response.json();
    } catch {
      account = {
        connected: false, mode: "official", available_credits: null,
        wallet_url: WALLET_URL, key_url: KEY_URL, message: "余额服务暂不可用，请打开钱包查看。",
      };
    }
    renderAccount();
  }

  async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
      const response = await fetch("snapshot", { cache: "no-store" });
      if (!response.ok) throw new Error("snapshot unavailable");
      project = await response.json();
      ensureSelection();
      renderAll();
      setConnection(true);
    } catch {
      setConnection(false);
    } finally {
      refreshing = false;
      clearTimeout(pollTimer);
      pollTimer = window.setTimeout(refresh, document.hidden ? 5000 : 1800);
    }
  }

  function visibleShots() {
    return shotEntries().filter(({ shot }) => state.filter === "all" || statusForShot(shot)[1] === state.filter);
  }

  function stepShot(delta) {
    const list = visibleShots();
    if (!list.length) return;
    const idx = list.findIndex((entry) => entry.shot.id === state.shot);
    const next = idx < 0 ? 0 : Math.max(0, Math.min(list.length - 1, idx + delta));
    if (list[next].shot.id === state.shot) return;
    state.shot = list[next].shot.id;
    state.compare = null;
    renderTree();
    renderShot(true);
  }

  function toggleSplitSync() {
    const videos = $$("#shotMonitorMount video");
    if (!videos.length) return;
    if (videos.length === 1) {
      if (videos[0].paused) void videos[0].play().catch(() => {});
      else videos[0].pause();
      return;
    }
    const [v1, v2] = videos;
    const shouldPlay = v1.paused || v2.paused;
    if (shouldPlay) {
      v2.currentTime = v1.currentTime || 0;
      void v1.play().catch(() => {});
      void v2.play().catch(() => {});
    } else {
      v1.pause();
      v2.pause();
    }
  }

  function bindEvents() {
    $$(".tab").forEach((button) => button.addEventListener("click", () => setTab(button.dataset.tab)));
    $("#treeFilterToggle")?.addEventListener("click", () => {
      state.filtersOpen = !state.filtersOpen;
      const chips = $("#filterChips");
      const btn = $("#treeFilterToggle");
      if (chips) chips.hidden = !state.filtersOpen;
      if (btn) btn.setAttribute("aria-expanded", String(state.filtersOpen));
    });
    $("#tree")?.addEventListener("click", (event) => {
      const toggle = event.target.closest("[data-scene-toggle]");
      if (toggle) {
        const sceneId = toggle.dataset.sceneToggle;
        if (state.collapsedScenes.has(sceneId)) state.collapsedScenes.delete(sceneId);
        else state.collapsedScenes.add(sceneId);
        renderTree();
        return;
      }
      const row = event.target.closest("[data-shot]");
      if (!row) return;
      state.shot = row.dataset.shot;
      state.compare = null;
      renderTree();
      renderShot(true);
    });
    $("#connectKeyForm")?.addEventListener("submit", (event) => {
      void saveAccountKey(event);
    });
    $$(".filter-chip").forEach((chip) => chip.addEventListener("click", () => {
      state.filter = chip.dataset.filter;
      $$(".filter-chip").forEach((item) => item.setAttribute("aria-pressed", String(item === chip)));
      renderTree();
    }));
    $(".asset-rail")?.addEventListener("click", (event) => {
      const row = event.target.closest("[data-cat]");
      if (!row) return;
      state.cat = row.dataset.cat;
      renderAssets(true);
    });
    $$(".kind-chip").forEach((chip) => chip.addEventListener("click", () => {
      state.kind = chip.dataset.kind;
      renderAssets(true);
    }));
    $("#assetSearch")?.addEventListener("input", (event) => {
      state.query = event.target.value;
      renderAssets(true);
    });
    $("#assetGrid")?.addEventListener("click", (event) => {
      const card = event.target.closest("[data-asset-key]");
      if (card) selectAsset(card.dataset.assetKey);
    });
    $("#assetDetail")?.addEventListener("click", (event) => {
      const chip = event.target.closest("[data-form]");
      if (!chip) return;
      state.form = chip.dataset.form;
      renderAssetDetail();
    });
    document.addEventListener("click", (event) => {
      if (event.target.closest("#openConnectBtn")) {
        openConnectModal();
        return;
      }
      if (event.target.closest("#copyConnectAgentBtn")) {
        copyText("请先运行 env check 检查并安装 scenespine-media，然后帮我配置影脉 API Key。", "配置指令");
        return;
      }
      const closeBtn = event.target.closest("[data-close-modal]");
      if (closeBtn) {
        closeModal(closeBtn.dataset.closeModal);
        return;
      }
      if (event.target.classList?.contains("modal-backdrop")) {
        event.target.hidden = true;
        return;
      }
      if (event.target.closest("#syncPlayBtn")) {
        toggleSplitSync();
        return;
      }
      if (event.target.closest("#timelinePrevBtn")) {
        advanceTimeline(timeline.index - 1, timeline.playing);
        return;
      }
      if (event.target.closest("#timelineNextBtn")) {
        advanceTimeline(timeline.index + 1, timeline.playing);
        return;
      }
      if (event.target.closest("#timelineToggleBtn")) {
        if (timeline.playing) {
          stopTimelinePlayback();
        } else {
          timeline.playing = true;
          renderTimeline(false);
          const video = $("#timelineVideo");
          if (video) void video.play().catch(() => {});
          else if (!timeline.timer) {
            timeline.timer = window.setTimeout(() => advanceTimeline(timeline.index + 1, true), 2000);
          }
        }
        return;
      }
      const seg = event.target.closest("[data-timeline-seg]");
      if (seg) {
        advanceTimeline(Number(seg.dataset.timelineSeg), timeline.playing);
        return;
      }
      const tJump = event.target.closest("[data-timeline-jump]");
      if (tJump) {
        advanceTimeline(Number(tJump.dataset.timelineJump), true);
        return;
      }
      const sJump = event.target.closest("[data-script-jump]");
      if (sJump) {
        document.getElementById(sJump.dataset.scriptJump)?.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
      }
      const shotJump = event.target.closest("[data-jump-shot]");
      if (shotJump) {
        state.shot = shotJump.dataset.jumpShot;
        state.compare = null;
        setTab("board");
        renderTree();
        renderShot(true);
        return;
      }
      const jump = event.target.closest("[data-asset-jump]");
      if (jump) {
        openAsset(jump.dataset.assetJump);
        return;
      }
      const copyCmd = event.target.closest("[data-copy-text]");
      if (copyCmd) {
        copyText(copyCmd.dataset.copyText, copyCmd.dataset.copyLabel || "指令");
        return;
      }
      if (event.target.closest("[data-copy-script]")) {
        copyText(project?.script?.text || "", "剧本全文");
        return;
      }
      const copy = event.target.closest("[data-copy]");
      if (copy) {
        const shot = shotEntry(state.shot)?.shot;
        if (!shot) return;
        copyText(copy.dataset.copy === "prompt" ? shot.prompt : shot.id, copy.dataset.copy === "prompt" ? "提示词" : "镜头 ID ");
      }
    });
    document.addEventListener("change", (event) => {
      if (event.target.id !== "versionSelect") return;
      const shot = shotEntry(state.shot)?.shot;
      if (!shot) return;
      const primary = primaryAsset(shot);
      const value = event.target.value;
      state.compare = value && value !== primary?.id ? value : null;
      renderShot(true);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        $$(".modal-backdrop").forEach((modal) => { modal.hidden = true; });
        return;
      }
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const tag = event.target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || event.target?.isContentEditable) return;
      if (state.tab !== "board") return;
      if (event.key === "ArrowUp") {
        event.preventDefault();
        stepShot(-1);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        stepShot(1);
      } else if (event.key === " ") {
        const video = $("#shotMonitorMount video");
        if (video) {
          event.preventDefault();
          toggleSplitSync();
        }
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) return;
      void refresh();
      void loadAccount();
    });
  }

  bindEvents();
  setTab("board");
  void refresh();
  void loadAccount();
  window.setInterval(loadAccount, 60000);
})();
