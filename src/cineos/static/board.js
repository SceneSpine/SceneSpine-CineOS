const elements = {
  title: document.querySelector("#project-title"),
  summary: document.querySelector("#project-summary"),
  connection: document.querySelector("#connection"),
  list: document.querySelector("#shot-list"),
  detail: document.querySelector("#shot-detail"),
  characters: document.querySelector("#characters"),
  characterList: document.querySelector("#character-list"),
  exports: document.querySelector("#exports"),
  exportList: document.querySelector("#export-list"),
};

const statuses = {
  planned: ["待提交", "pending"],
  prepared: ["待提交", "pending"],
  submitted: ["已提交", "pending"],
  queued: ["排队中", "pending"],
  running: ["生成中", "pending"],
  awaiting_vendor: ["处理中", "pending"],
  downloading: ["下载中", "pending"],
  unknown: ["待核实", "pending"],
  cancel_requested: ["正在取消", "pending"],
  failed: ["任务失败", "error"],
  canceled: ["已取消", "error"],
  cancelled: ["已取消", "error"],
  succeeded: ["已完成", "ready"],
  complete: ["已完成", "ready"],
  completed: ["已完成", "ready"],
  adopted: ["已采用", "ready"],
  review: ["待审片", "pending"],
  storyboard: ["待生成", ""],
};

const roles = {
  image: "生图", video: "视频", upscale: "超分", voice: "音色", voice_design: "音色设计",
  audio: "音频", still: "参考图", film: "成片",
};

const stages = { setup: "构思", script: "剧本", production: "制作", review: "审片", exported: "已导出" };
let project;
let selectedShot = new URL(location.href).searchParams.get("shot");
let compareAsset;
let navKey;
let detailKey;
let exportsKey;
let charactersKey;

function item(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function nameOf(asset) {
  return asset.label || asset.id;
}

function isMedia(asset, type) {
  return asset?.media_type?.startsWith(`${type}/`);
}

function assetUrl(asset) {
  return `asset/${encodeURIComponent(asset.id)}`;
}

function statusBadge(status) {
  const [label, tone] = statuses[status] || [status || "待处理", ""];
  const badge = item("span", label, "status");
  badge.dataset.tone = tone;
  return badge;
}

function targetTasks(targetId) {
  return project.tasks.filter((task) => task.target === targetId);
}

function targetAssets(targetId, tasks) {
  const outputIds = new Set(tasks.flatMap((task) => [task.asset_id, ...(task.asset_ids || [])]));
  return project.assets.filter((asset) => asset.target === targetId || outputIds.has(asset.id));
}

function shotStatus(shot, tasks, assets) {
  const active = tasks.find((task) => statuses[task.status]?.[1] === "pending");
  if (active) return active.status;
  if (shot.adopted_asset_id) return "adopted";
  if (assets.some((asset) => isMedia(asset, "video"))) return "review";
  return tasks.at(-1)?.status || "storyboard";
}

function duration(shot) {
  return Number.isFinite(shot.duration_seconds) ? `${shot.duration_seconds} 秒` : "";
}

function media(asset, { controls = false } = {}) {
  let result;
  if (isMedia(asset, "image")) {
    result = item("img");
    result.alt = nameOf(asset);
    result.loading = "lazy";
  } else if (isMedia(asset, "video") || isMedia(asset, "audio")) {
    result = item(isMedia(asset, "video") ? "video" : "audio");
    result.preload = "metadata";
    result.controls = controls;
  }
  if (result) result.src = assetUrl(asset);
  return result;
}

function download(asset) {
  const a = item("a", "下载");
  a.href = `${assetUrl(asset)}?download`;
  a.download = "";
  a.setAttribute("aria-label", `下载 ${nameOf(asset)}`);
  return a;
}

function selectShot(shotId) {
  selectedShot = shotId;
  compareAsset = undefined;
  const url = new URL(location.href);
  url.searchParams.set("shot", shotId);
  history.replaceState(null, "", url);
  render();
}

function showNavigation(rows) {
  const key = JSON.stringify([rows, selectedShot]);
  if (key === navKey) return;
  navKey = key;
  const focusId = elements.list.contains(document.activeElement) ? document.activeElement.dataset.shot : undefined;
  const buttons = [];
  const nodes = rows.map(({ scene, shots }) => {
    const group = item("div", undefined, "scene-block");
    group.append(item("h3", scene.title || scene.id, "scene-header"));
    if (!shots.length) group.append(item("p", "本场暂无镜头", "empty-state"));
    for (const { shot, status } of shots) {
      const button = item("button", undefined, "shot-button");
      button.type = "button";
      button.dataset.shot = shot.id;
      button.setAttribute("aria-current", String(shot.id === selectedShot));
      button.addEventListener("click", () => selectShot(shot.id));
      const line = item("span", undefined, "shot-meta");
      line.append(statusBadge(status));
      if (duration(shot)) line.append(item("span", duration(shot)));
      button.append(item("span", shot.title || shot.id, "shot-name"), line);
      buttons.push(button);
      group.append(button);
    }
    return group;
  });
  elements.list.replaceChildren(...(nodes.length ? nodes : [item("p", "Agent 写入分镜后会在这里显示。", "empty-state")]));
  if (focusId) buttons.find((button) => button.dataset.shot === focusId)?.focus({ preventScroll: true });
}

function figure(asset, caption) {
  const node = item("figure");
  const player = media(asset, { controls: true });
  const label = item("figcaption", undefined, "quiet");
  label.append(item("span", caption || nameOf(asset)), download(asset));
  if (player) node.append(player);
  node.append(label);
  return node;
}

function section(title, content) {
  const node = item("section", undefined, "shot-section");
  node.append(item("h3", title), content);
  return node;
}

function mediaList(assets, className = "asset-list", adoptedId) {
  const list = item("ul", undefined, className);
  for (const asset of assets) {
    const row = item("li");
    const player = media(asset, { controls: true });
    if (player?.tagName === "IMG") row.append(player);
    row.append(item("span", nameOf(asset)));
    if (adoptedId === asset.id) row.append(" · ", statusBadge("adopted"));
    if (player) row.append(" · ", download(asset));
    if (player && player.tagName !== "IMG") row.append(player);
    list.append(row);
  }
  return list;
}

function showShot(entry, assetsById) {
  if (!entry) {
    if (detailKey !== "empty") {
      detailKey = "empty";
      elements.detail.replaceChildren(item("p", "在对话中创建分镜后，可以在这里看镜头、参考素材和生成进度。", "empty-state"));
    }
    return;
  }
  const { shot, status } = entry;
  const tasks = targetTasks(shot.id);
  const candidates = targetAssets(shot.id, tasks);
  const references = (shot.reference_asset_ids || []).map((id) => assetsById.get(id)).filter((asset) => asset?.media_type);
  const adopted = assetsById.get(shot.adopted_asset_id);
  const videos = candidates.filter((asset) => isMedia(asset, "video"));
  const primary = adopted?.media_type ? adopted : videos.at(-1) || candidates.find((asset) => isMedia(asset, "image"));
  const comparison = videos.find((asset) => asset.id === compareAsset && asset.id !== primary?.id);
  const key = JSON.stringify([shot, status, tasks, candidates, references, adopted, comparison]);
  if (key === detailKey) return;
  detailKey = key;

  const heading = item("div", undefined, "shot-head");
  const headingText = item("div");
  const meta = item("div", undefined, "shot-meta");
  meta.append(statusBadge(status), item("span", duration(shot)), item("span", shot.id));
  headingText.append(item("h2", shot.title || shot.id), meta);
  heading.append(headingText);
  if (navigator.clipboard) {
    const copy = item("button", "复制镜头 ID", "id-action");
    copy.type = "button";
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(shot.id);
        copy.textContent = "已复制";
      } catch (_) {
        copy.textContent = shot.id;
      }
    });
    heading.append(copy);
  }

  const monitor = item("div", undefined, comparison ? "monitor is-split" : "monitor");
  if (primary) {
    monitor.append(figure(primary, primary.id === adopted?.id ? `已采用 · ${nameOf(primary)}` : nameOf(primary)));
    if (comparison) monitor.append(figure(comparison, nameOf(comparison)));
  } else {
    monitor.append(item("p", "该镜头暂无可预览画面", "monitor-placeholder"));
  }
  const nodes = [heading, monitor];
  const comparable = videos.filter((asset) => asset.id !== primary?.id);
  if (comparable.length) {
    const label = item("label", "对比版本", "version-picker");
    const select = item("select");
    const blank = item("option", "关闭对比");
    blank.value = "";
    select.append(blank);
    for (const asset of comparable) {
      const option = item("option", nameOf(asset));
      option.value = asset.id;
      select.append(option);
    }
    select.value = comparison?.id || "";
    select.addEventListener("change", () => {
      compareAsset = select.value;
      render();
      elements.detail.querySelector("select")?.focus({ preventScroll: true });
    });
    label.append(select);
    nodes.push(label);
  }
  if (shot.description || shot.prompt) nodes.push(section("镜头描述", item("p", shot.description || shot.prompt, "text-block")));
  if (shot.dialogue) nodes.push(section("台词", item("p", shot.dialogue, "text-block")));
  if (references.length) nodes.push(section("参考素材", mediaList(references, "asset-list reference-grid")));
  const audio = candidates.filter((asset) => isMedia(asset, "audio"));
  if (audio.length) nodes.push(section("候选音色与音轨", mediaList(audio)));
  if (tasks.length) {
    const list = item("ul", undefined, "task-list");
    for (const task of tasks) {
      const row = item("li");
      row.append(item("span", roles[task.role] || task.role || "生成"), " · ", statusBadge(task.status));
      list.append(row);
    }
    nodes.push(section("生成任务", list));
  }
  elements.detail.replaceChildren(...nodes);
}

function showCharacters(assetsById) {
  const entries = project.characters.map((character) => {
    const tasks = targetTasks(character.id);
    const candidates = targetAssets(character.id, tasks).filter((asset) => isMedia(asset, "audio"));
    const adopted = assetsById.get(character.voice_asset_id);
    if (isMedia(adopted, "audio") && !candidates.some((asset) => asset.id === adopted.id)) candidates.unshift(adopted);
    return { character, tasks, candidates };
  });
  const key = JSON.stringify(entries);
  if (key === charactersKey) return;
  charactersKey = key;
  elements.characters.hidden = !entries.length;
  const nodes = entries.map(({ character, tasks, candidates }) => {
    const node = item("div", undefined, "character");
    node.append(item("h3", character.title || character.id));
    if (candidates.length) node.append(mediaList(candidates, "asset-list", character.voice_asset_id));
    if (tasks.length) node.append(statusBadge(tasks.at(-1).status));
    if (!candidates.length && !tasks.length) node.append(item("p", "暂无参考音色", "quiet"));
    return node;
  });
  elements.characterList.replaceChildren(...nodes);
}

function showExports() {
  const assets = project.assets.filter((asset) => asset.kind === "film" && isMedia(asset, "video"));
  const key = JSON.stringify(assets);
  if (key === exportsKey) return;
  exportsKey = key;
  elements.exports.hidden = !assets.length;
  elements.exportList.replaceChildren(mediaList(assets));
}

function render() {
  const assetsById = new Map(project.assets.map((asset) => [asset.id, asset]));
  const rows = project.scenes.map((scene) => ({
    scene,
    shots: scene.shots.map((shot) => {
      const tasks = targetTasks(shot.id);
      return { shot, status: shotStatus(shot, tasks, targetAssets(shot.id, tasks)) };
    }),
  }));
  const shots = rows.flatMap((row) => row.shots);
  const current = shots.find(({ shot }) => shot.id === selectedShot) || shots[0];
  if (current?.shot.id !== selectedShot) {
    selectedShot = current?.shot.id;
    compareAsset = undefined;
  }
  const adopted = shots.filter(({ shot }) => shot.adopted_asset_id).length;
  const stage = stages[project.stage];
  elements.title.textContent = project.title;
  elements.summary.textContent = [stage, `${rows.length} 场`, `${shots.length} 镜`, `${adopted} 镜已采用`].filter(Boolean).join(" · ");
  document.title = `${project.title} · CineOS 导演板`;
  showNavigation(rows);
  showShot(current, assetsById);
  showCharacters(assetsById);
  showExports();
}

async function refresh() {
  try {
    const response = await fetch("snapshot", { cache: "no-store" });
    if (!response.ok) throw new Error("Could not load project");
    project = await response.json();
    render();
    elements.connection.textContent = "本地预览 · 只读";
    elements.connection.dataset.offline = "false";
  } catch (_) {
    elements.connection.textContent = "预览服务暂不可用，正在重连";
    elements.connection.dataset.offline = "true";
  }
  window.setTimeout(refresh, document.hidden ? 5000 : 1800);
}

refresh();
