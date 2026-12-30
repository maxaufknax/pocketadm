/* PocketADM - the file manager: browse the server's drives and change things,
   with a trash and an undo behind everything that could hurt. */
"use strict";

const FILE_ICONS = { image: "image", video: "film", audio: "music", pdf: "file-text", document: "file-text",
                     archive: "archive", text: "file-code", file: "file" };
const FILE_SORTS = { name: "Name", modified: "Last changed", size: "Size" };

const filesState = {
  path: "", data: null, filter: "", picked: new Set(), picking: false, ticket: 0,
  sort: localStorage.getItem("pocketadm_files_sort") || "name",
  hidden: localStorage.getItem("pocketadm_files_hidden") === "1",
};

const hostPath = (p) => (p || "").replace(/^\/host(?=\/|$)/, "") || "/";
const parentOf = (p) => p.slice(0, p.lastIndexOf("/")) || "/";

function openFiles(path) {
  const target = typeof path === "string" && path ? path : filesState.path;
  filesState.path = target;
  if (state.view === "files") return loadFiles(target);
  pushSheet("files", "Files", () => loadFiles(filesState.path));
  loadFiles(target);
}

/* ------------------------------------------------------------- listing */

async function loadFiles(path, { keep = false } = {}) {
  const box = $("#files-body"), mine = ++filesState.ticket;
  if (path !== filesState.data?.path && !keep) {
    filesState.filter = "";
    filesState.picked.clear();
    filesState.picking = false;
  }
  if (!filesState.data) box.replaceChildren(skeletonRows(8));
  else box.classList.add("busy");
  let r;
  try {
    if (!path) path = (await api("/fs/start")).path || "";
    r = await api(`/fs?files=1&hidden=${filesState.hidden ? 1 : 0}` + (path ? `&path=${encodeURIComponent(path)}` : ""));
  } catch (e) {
    if (mine !== filesState.ticket) return;
    box.classList.remove("busy");
    box.replaceChildren(errorBox("This folder could not be opened", e, () => loadFiles(path),
      path ? el("button", { class: "btn small", onclick: () => loadFiles(parentOf(path)) }, "Go up") : null));
    return;
  }
  if (mine !== filesState.ticket) return;      // a later tap was faster
  const moved = r.path !== filesState.data?.path;
  filesState.path = r.path || "";
  filesState.data = r;
  if (state.view === "files") nav.at("files", filesState.path);
  box.classList.remove("busy");
  renderFiles();
  if (moved) $("#view-files").scrollTop = 0;
}

const reloadFiles = () => loadFiles(filesState.path, { keep: true });

function fileEntries() {
  const r = filesState.data, q = filesState.filter.toLowerCase();
  const by = {
    name: () => 0,                                         // the server sorts by name
    modified: (a, b) => (b.modified || 0) - (a.modified || 0),
    size: (a, b) => (b.size || 0) - (a.size || 0),
  }[filesState.sort];
  const match = (e) => !q || e.name.toLowerCase().includes(q);
  return {
    dirs: r.dirs.filter(match).sort(filesState.sort === "size" ? () => 0 : by),
    files: (r.file_entries || []).filter(match).sort(by),
  };
}

function renderFiles() {
  const box = $("#files-body"), r = filesState.data;
  box.innerHTML = "";
  box.append(filesCrumbs(r));
  if (r.path) box.append(filesToolbar(r));
  const list = el("div", { class: "files-list", id: "files-list" });
  box.append(list, el("div", { class: "files-foot muted", id: "files-foot" }));
  renderFileRows();
  if (r.path) attachDrop(box, r.path);
}

function renderFileRows() {
  const list = $("#files-list"), r = filesState.data;
  if (!list || !r) return;
  const { dirs, files } = fileEntries();
  list.innerHTML = "";
  if (r.parent && !filesState.filter) {
    list.append(el("div", { class: "file-row" },
      el("button", { class: "file-open", onclick: () => loadFiles(r.parent) },
        el("span", { class: "file-ico" }, ic("corner-left-up")), el("span", { class: "file-name" }, ".."))));
  }
  for (const d of dirs) list.append(fileRow(d, true));
  for (const f of files) list.append(fileRow(f, false));
  if (!dirs.length && !files.length) {
    list.append(filesState.filter
      ? emptyBox("search", `Nothing here is called “${filesState.filter}”`, "",
          el("button", { class: "btn small", onclick: () => searchFiles(filesState.filter) }, "Search in all subfolders"))
      : emptyBox("folder-open", "This folder is empty", "Drop files here or tap Upload."));
  }
  const foot = $("#files-foot");
  foot.textContent = r.path
    ? [plural(r.dirs.length, "folder"), plural(r.files, "file"),
       r.hidden && !filesState.hidden ? `${r.hidden} hidden` : "",
       r.free ? `${fmtBytes(r.free)} free on this drive` : "",
       r.truncated ? "long folder: not everything is listed" : ""].filter(Boolean).join(" · ")
    : "";
  renderPickBar();
}

function fileRow(entry, isDir) {
  const r = filesState.data;
  const name = r.path ? entry.name : hostPath(entry.path);
  const open = () => isDir ? loadFiles(entry.path) : openFileWorkbench(entry);
  const picked = filesState.picked.has(entry.path);
  const pick = () => {
    picked ? filesState.picked.delete(entry.path) : filesState.picked.add(entry.path);
    renderFileRows();
  };
  const facts = [isDir ? "" : fmtBytes(entry.size), entry.modified ? timeAgo(entry.modified) : "",
                 entry.link ? "link" : "", entry.drive ? "drive" : ""].filter(Boolean).join(" · ");
  return el("div", { class: "file-row" + (picked ? " picked" : "") },
    filesState.picking ? el("input", { type: "checkbox", class: "file-pick", "aria-label": `Select ${name}`,
      ...(picked ? { checked: "" } : {}), onchange: pick }) : null,
    el("button", { class: "file-open", onclick: (e) => {
      if (filesState.picking || e.ctrlKey || e.metaKey) { filesState.picking = true; pick(); } else open();
    } },
      el("span", { class: "file-ico" + (isDir ? " dir" : "") }, ic(isDir ? "folder" : FILE_ICONS[entry.kind] || "file")),
      el("span", { class: "file-main" }, el("span", { class: "file-name" }, name),
        facts ? el("span", { class: "file-facts" }, facts) : null)),
    r.path && !filesState.picking ? el("button", { class: "file-kebab", "aria-label": `Actions for ${name}`,
      onclick: () => fileMenu(entry, isDir) }, ic("more-horizontal")) : null);
}

function filesToolbar(r) {
  const find = el("input", { type: "search", class: "files-find", placeholder: "Filter this folder",
    value: filesState.filter, "aria-label": "Filter this folder" });
  find.addEventListener("input", () => { filesState.filter = find.value.trim(); renderFileRows(); });
  find.addEventListener("keydown", (e) => { if (e.key === "Enter" && find.value.trim()) searchFiles(find.value.trim()); });
  const button = (icon, label, onclick) =>
    el("button", { class: "btn small iconled", onclick }, ic(icon), el("span", {}, label));
  return el("div", { class: "files-toolbar" },
    button("plus", "New", () => actionSheet("New", [
      { label: "Folder", icon: "folder-plus", onclick: () => newFolderPrompt(r.path) },
      { label: "Text file", icon: "file-plus", onclick: () => newFilePrompt(r.path) }])),
    button("upload", "Upload", () => pickUploads(r.path)),
    button("terminal", "Terminal", () => openTerminalWithCommand("cd " + shellQuote(r.path))),
    button("sliders-horizontal", "View", filesViewMenu),
    find);
}

function filesViewMenu() {
  const set = (key, value, store) => () => {
    filesState[key] = value;
    localStorage.setItem(store, value === true ? "1" : value || "0");
    key === "hidden" ? reloadFiles() : renderFileRows();
  };
  actionSheet("View", [
    { label: "Select several", icon: "check-circle-2", onclick: () => { filesState.picking = true; renderFileRows(); } },
    { label: "What takes up space here", icon: "bar-chart-3", onclick: () => showFolderUsage(filesState.path) },
    { label: "Trash", icon: "trash-2", onclick: openTrash },
    { sep: true },
    ...Object.entries(FILE_SORTS).map(([key, label]) => ({
      label: `Sort by ${label.toLowerCase()}`, icon: filesState.sort === key ? "check" : "list",
      onclick: set("sort", key, "pocketadm_files_sort") })),
    { sep: true },
    { label: filesState.hidden ? "Hide hidden files" : "Show hidden files", icon: "eye",
      onclick: set("hidden", !filesState.hidden, "pocketadm_files_hidden") },
  ]);
}

function filesCrumbs(r) {
  const crumbs = el("nav", { class: "ws-crumbs files-crumbs", "aria-label": "Folder path" });
  const roots = r.roots || [];
  const root = roots.find((x) => r.path === x || r.path.startsWith(x === "/" ? "/" : x + "/"));
  if (roots.length !== 1 || !root) {
    crumbs.append(el("button", { class: "iconled", onclick: () => openRoots() }, ic("hard-drive"), " Places"));
  }
  if (!root) return crumbs;
  // the server knows its own names for paths; the root is what is left of this one
  const below = root === "/" ? r.path : r.path.slice(root.length);
  const rootName = (r.display || "").endsWith(below) ? r.display.slice(0, r.display.length - below.length) || "/" : hostPath(root);
  if (roots.length !== 1) crumbs.append(el("span", { class: "muted" }, "›"));
  crumbs.append(el("button", { class: roots.length === 1 ? "iconled" : "", onclick: () => loadFiles(root) },
    roots.length === 1 ? ic("hard-drive") : null, " " + rootName));
  let acc = root === "/" ? "" : root;
  for (const seg of r.path.slice(root.length).split("/").filter(Boolean)) {
    acc += "/" + seg;
    const target = acc;
    crumbs.append(el("span", { class: "muted" }, "›"), el("button", { onclick: () => loadFiles(target) }, seg));
  }
  return crumbs;
}

/* The list of allowed folders, for a server that limits PocketADM to some. */
async function openRoots() {
  try { filesState.data = await api("/fs"); } catch (e) { return failed("", e); }
  filesState.path = "";
  renderFiles();
}

/* --------------------------------------------------------- several files */

function renderPickBar() {
  $("#files-pickbar")?.remove();
  if (!filesState.picking) return;
  const paths = [...filesState.picked], n = paths.length;
  const act = (icon, label, run, danger) => el("button", { class: "btn small iconled" + (danger ? " danger" : ""),
    ...(n ? {} : { disabled: "" }), onclick: run }, ic(icon), el("span", {}, label));
  $("#files-body").append(el("div", { class: "files-pickbar", id: "files-pickbar" },
    el("span", { class: "files-count" }, n ? `${n} selected` : "Tap what you want to select"),
    act("folder", "Move", () => moveFiles(paths, false)),
    act("copy", "Copy", () => moveFiles(paths, true)),
    act("trash-2", "Delete", () => deletePaths(paths, plural(n, "item")), true),
    el("button", { class: "btn small", onclick: stopPicking }, "Done")));
}

function stopPicking() {
  filesState.picking = false;
  filesState.picked.clear();
  renderFileRows();
}

function moveFiles(paths, copy) {
  openFolderPicker({
    title: copy ? "Copy to…" : "Move to…", start: filesState.path,
    chooseLabel: (shown) => `${copy ? "Copy" : "Move"} to ${shown}`,
    onChoose: (dest) => runMove(paths, dest, copy, false),
  });
}

async function runMove(paths, dest, copy, overwrite) {
  toast(copy ? "Copying…" : "Moving…", { ms: 60000 });
  try {
    const r = await postJson("/fs/move", { paths, dest, action: copy ? "copy" : "move", overwrite });
    stopPicking();
    const back = !copy && !overwrite && paths.every((p) => parentOf(p) === parentOf(paths[0]));
    toast(`${plural(paths.length, "item")} ${copy ? "copied" : "moved"} to ${hostPath(dest)}`, { kind: "good",
      action: back ? { label: "Undo", run: () => runMove(
        paths.map((p) => dest.replace(/\/$/, "") + "/" + p.split("/").pop()), parentOf(paths[0]), false, false) } : null });
    reloadFiles();
    return r;
  } catch (e) {
    if (e.status === 409 && !overwrite && /exist/i.test(e.message)) {
      if (await sure("Replace what is there?", `${e.message}. Replacing keeps no copy of the old version.`, "Replace")) {
        return runMove(paths, dest, copy, true);
      }
      return $("#toast")?.classList.remove("show");
    }
    failed(copy ? "Not copied" : "Not moved", e);
  }
}

/* ------------------------------------------------------- one file's menu */

function fileMenu(entry, isDir) {
  const actions = [];
  if (isDir) {
    actions.push({ label: "Download as .zip", icon: "download", onclick: () => downloadPath(entry.path, true) },
      { label: "What takes up space here", icon: "bar-chart-3", onclick: () => showFolderUsage(entry.path) },
      { label: "Open in the terminal", icon: "terminal", onclick: () => openTerminalWithCommand("cd " + shellQuote(entry.path)) },
      { label: "Attach to chat", icon: "sparkles", onclick: () => {
        attachFolderContext(entry.path, hostPath(entry.path)); showView("vibe"); } });
  } else {
    actions.push({ label: "Download", icon: "download", onclick: () => downloadPath(entry.path) },
      { label: "Attach to chat", icon: "sparkles", onclick: () => {
        attachFileContext(entry.path, hostPath(entry.path)); showView("vibe"); } });
    if (/\.(zip|tar|tgz|tar\.\w+|gz)$/i.test(entry.name)) {
      actions.push({ label: "Unpack here", icon: "package-open", onclick: () => extractArchive(entry) });
    }
  }
  actions.push({ sep: true },
    { label: "Rename", icon: "pen-line", onclick: () => renamePrompt(entry, isDir) },
    { label: "Move to…", icon: "folder", onclick: () => moveFiles([entry.path], false) },
    { label: "Copy to…", icon: "copy", onclick: () => moveFiles([entry.path], true) },
    { label: "Copy path", icon: "clipboard", onclick: () => {
      navigator.clipboard?.writeText(hostPath(entry.path)); toast("Path copied"); } },
    { label: "Permissions", icon: "lock", onclick: () => chmodPrompt(entry, isDir) },
    { sep: true },
    { label: "Delete", icon: "trash-2", danger: true, onclick: () => deletePaths([entry.path], `“${entry.name}”`) });
  actionSheet(entry.name, actions);
}

const nameCheck = (value) => !value ? "Enter a name."
  : value.includes("/") ? "A name cannot contain “/”."
  : value === "." || value === ".." ? "This name is reserved." : "";

async function newFilePrompt(dir) {
  const a = await ask({ title: "New text file", ok: "Create",
    input: { label: "Name", placeholder: "notes.txt", check: nameCheck } });
  if (!a) return;
  const path = dir.replace(/\/$/, "") + "/" + a.value;
  try {
    await postJson("/fs/write", { path, content: "", create: true });
    await reloadFiles();
    openFileWorkbench({ name: a.value, path, kind: "text" });
  } catch (e) { failed("Not created", e); }
}

async function newFolderPrompt(dir) {
  const a = await ask({ title: "New folder", ok: "Create", input: { label: "Name", check: nameCheck } });
  if (!a) return;
  try { await postJson("/fs/mkdir", { path: dir, name: a.value }); reloadFiles(); }
  catch (e) { failed("Not created", e); }
}

async function renamePrompt(entry, isDir) {
  const a = await ask({ title: `Rename “${entry.name}”`, ok: "Rename",
    input: { label: "New name", value: entry.name, stem: !isDir, check: nameCheck } });
  if (!a || a.value === entry.name) return;
  try { await postJson("/fs/rename", { path: entry.path, name: a.value }); reloadFiles(); }
  catch (e) { failed("Not renamed", e); }
}

/* Deleting asks nothing: it goes to the trash and offers to bring it back. Only
   where a drive cannot have a trash does it have to be final, and says so. */
async function deletePaths(paths, what) {
  try {
    const r = await postJson("/fs/delete", { paths, trash: true });
    stopPicking();
    hap("light");
    toast(`${what} moved to the trash`, { action: { label: "Undo", run: () => restoreTrash(r.trash) } });
  } catch (e) {
    if (e.code !== "no-trash") return failed("Not deleted", e);
    if (!(await sure(`Delete ${what} for good?`, "This drive has no trash. It cannot be undone.", "Delete for good"))) return;
    try { await postJson("/fs/delete", { paths }); stopPicking(); toast(`${what} deleted`); }
    catch (err) { return failed("Not deleted", err); }
  }
  reloadFiles();
}

async function restoreTrash(ids) {
  try {
    const r = await postJson("/fs/trash/restore", { ids });
    toast(r.restored.length === 1 ? `Back at ${r.restored[0].display}` : `${r.restored.length} items are back`, { kind: "good" });
  } catch (e) { failed("Not restored", e); }
  if (state.view === "files") reloadFiles();
}

/* Read/write/run for owner, group and everybody, instead of guessing "644". */
async function chmodPrompt(entry, isDir) {
  const bits = [...(entry.mode || "").slice(1, 10).padEnd(9, "-")].map((c) => c !== "-" && c !== "S" && c !== "T");
  const boxes = bits.map((on, i) => {
    const b = el("input", { type: "checkbox", "aria-label":
      `${["Owner", "Group", "Everyone"][Math.floor(i / 3)]} may ${["read", "write", isDir ? "enter" : "run"][i % 3]}` });
    b.checked = on;
    return b;
  });
  const deep = el("input", { type: "checkbox" });
  const octal = () => [0, 3, 6].map((i) => boxes.slice(i, i + 3)
    .reduce((n, b, k) => n + (b.checked ? [4, 2, 1][k] : 0), 0)).join("");
  const shown = el("code", {}, octal());
  boxes.forEach((b) => b.addEventListener("change", () => { shown.textContent = octal(); }));
  const status = el("p", { class: "error hidden" });
  const row = (label, i) => el("tr", {}, el("th", {}, label), ...boxes.slice(i, i + 3).map((b) => el("td", {}, b)));
  openModal("Permissions", el("div", {},
    el("p", { class: "muted", style: "margin-bottom:10px" }, hostPath(entry.path),
      entry.owner ? ` · belongs to ${entry.owner}` : ""),
    el("table", { class: "perm-table" },
      el("tr", {}, el("th", {}), el("th", {}, "Read"), el("th", {}, "Write"), el("th", {}, isDir ? "Enter" : "Run")),
      row("Owner", 0), row("Group", 3), row("Everyone", 6)),
    el("p", { class: "muted", style: "margin:10px 0" }, "As a number: ", shown),
    isDir ? el("label", { class: "switch-row" }, deep, el("span", {}, "Also for everything inside")) : null,
    status,
    el("button", { class: "btn primary wide", onclick: async function () {
      this.disabled = true;
      try {
        await postJson("/fs/chmod", { path: entry.path, mode: octal(), recursive: deep.checked });
        closeModal(); toast("Permissions changed", { kind: "good" }); reloadFiles();
      } catch (e) { status.textContent = e.message; status.classList.remove("hidden"); this.disabled = false; }
    } }, "Save")));
}

async function extractArchive(entry) {
  toast("Unpacking…", { ms: 60000 });
  try {
    const r = await postJson("/fs/extract", { path: entry.path });
    toast(`Unpacked to ${r.display}`, { kind: "good" }); reloadFiles();
  } catch (e) { failed("Not unpacked", e); }
}

/* ----------------------------------------------------- down and up again */

/* A link the browser can open by itself: it streams to disk instead of filling
   the memory, and shows its own progress. */
async function fileLink(path, { download = false, zip = false } = {}) {
  const r = await postJson("/fs/link", { path, download, zip });
  return apiBase() + r.url;
}

async function downloadPath(path, zip = false) {
  if (zip) toast("Packing the folder…", { ms: 60000 });
  try {
    const a = el("a", { href: await fileLink(path, { download: true, zip }), download: "" });
    document.body.append(a); a.click(); a.remove();
    toast(zip ? "The download starts once the zip is ready" : "Download started");
  } catch (e) { failed("Not downloaded", e); }
}

function pickUploads(dir) {
  if (state.me?.demo) return toast("The demo is read-only");
  const input = el("input", { type: "file", multiple: "", class: "hidden" });
  input.addEventListener("change", () => { uploadFiles(dir, [...input.files]); input.remove(); });
  document.body.append(input);
  input.click();
}

function attachDrop(box, dir) {
  const files = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  let depth = 0;
  const over = (on) => box.classList.toggle("dropping", on);
  box.ondragenter = (e) => { if (files(e)) { e.preventDefault(); depth++; over(true); } };
  box.ondragover = (e) => { if (files(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } };
  box.ondragleave = () => { if (--depth <= 0) { depth = 0; over(false); } };
  box.ondrop = (e) => {
    if (!files(e)) return;
    e.preventDefault(); depth = 0; over(false);
    // a folder has no content of its own to send
    const dropped = [...e.dataTransfer.items].filter((i) => !i.webkitGetAsEntry?.()?.isDirectory).map((i) => i.getAsFile());
    if (dropped.length < e.dataTransfer.items.length) toast("Folders are not uploaded. Pack them into a zip first.", { kind: "bad" });
    uploadFiles(dir, dropped.filter(Boolean));
  };
}

/* One after the other, with a bar and a way to stop. */
async function uploadFiles(dir, files) {
  if (!files.length) return;
  if (state.me?.demo) return toast("The demo is read-only");
  const total = files.reduce((n, f) => n + f.size, 0);
  const label = el("div", { class: "up-label" }), fill = el("div", {}), stop = new AbortController();
  const card = el("div", { class: "upload-card", role: "status" }, label, el("div", { class: "bar" }, fill),
    el("button", { class: "iconbtn", "aria-label": "Cancel the upload", onclick: () => stop.abort() }, ic("x")));
  document.body.append(card);
  let sent = 0, done = 0;
  const problems = [];
  for (const [i, f] of files.entries()) {
    const progress = (now) => {
      const pct = total ? Math.min(100, (sent + now) / total * 100) : 100;
      fill.style.width = pct + "%";
      label.textContent = `${files.length > 1 ? `${i + 1} of ${files.length} · ` : ""}${f.name} · ` +
        (now >= f.size ? "saving…" : `${Math.round(pct)}%`);
    };
    progress(0);
    try {
      try { await uploadOne(dir, f, false, progress, stop.signal); }
      catch (e) {
        if (e.status !== 409) throw e;
        if (await sure(`Replace “${f.name}”?`, "A file with this name is already in this folder.", "Replace")) {
          await uploadOne(dir, f, true, progress, stop.signal);
        } else done--;
      }
      done++;
    } catch (e) {
      if (stop.signal.aborted) break;
      problems.push(`${f.name}: ${e.message}`);
    }
    sent += f.size;
  }
  card.remove();
  if (stop.signal.aborted) toast(done ? `Stopped. ${plural(done, "file")} arrived.` : "Upload cancelled, nothing was changed");
  else if (problems.length) failed(`${plural(problems.length, "file")} not uploaded`, new Error(problems[0]));
  else if (done) toast(`${plural(done, "file")} uploaded`, { kind: "good" });
  if (state.view === "files" && filesState.path === dir) reloadFiles();
}

function uploadOne(dir, file, overwrite, progress, signal) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", `${apiBase()}/api/fs/upload?path=${encodeURIComponent(dir)}&name=${encodeURIComponent(file.name)}` +
      (overwrite ? "&overwrite=true" : ""));
    x.setRequestHeader("Authorization", "Bearer " + state.token);
    x.setRequestHeader("Content-Type", file.type || "application/octet-stream");
    x.upload.onprogress = (e) => progress(e.loaded);
    x.onload = () => {
      if (x.status < 300) return resolve();
      let msg = x.status === 413 ? "the proxy in front of this server refuses files this large" : `Error ${x.status}`;
      try { msg = JSON.parse(x.responseText).detail || msg; } catch {}
      reject(Object.assign(new Error(msg), { status: x.status }));
    };
    x.onerror = () => reject(new Error("the connection was lost, nothing was changed"));
    x.onabort = () => reject(new Error("cancelled"));
    signal.addEventListener("abort", () => x.abort(), { once: true });
    if (signal.aborted) return x.abort();
    x.send(file);
  });
}

/* ------------------------------------------------- open, look at, edit */

async function openFileWorkbench(f) {
  const frame = el("div", { class: "fileedit" });
  frame.append(skeletonRows(5));
  openModal(f.name, frame);
  $("#modal").classList.add("modal-tall", "modal-wide");
  const head = el("div", { class: "file-path mono" }, hostPath(f.path));
  const tools = (...extra) => el("div", { class: "card-actions file-tools" }, ...extra,
    el("button", { class: "btn small iconled", onclick: () => downloadPath(f.path) }, ic("download"), " Download"),
    el("button", { class: "btn small iconled", onclick: async () => {
      if (!(await dismissModal())) return;
      attachFileContext(f.path, hostPath(f.path)); showView("vibe");
    } }, ic("sparkles"), " Attach to chat"));
  const media = { image: "img", video: "video", audio: "audio" }[f.kind];
  if (media || f.kind === "pdf") {
    try {
      const url = await previewUrl(f);
      const view = f.kind === "pdf"
        ? el("a", { class: "btn wide iconled", href: url, target: "_blank", rel: "noopener" }, ic("external-link"), " Open the PDF")
        : el(media, { class: "file-media", src: url, ...(media === "img" ? { alt: f.name } : { controls: "", playsinline: "" }) });
      view.addEventListener("error", () => view.replaceWith(
        emptyBox("file", "This format cannot be shown in the browser", "Download it to open it in an app.")));
      frame.replaceChildren(head, view, tools());
    } catch (e) { frame.replaceChildren(head, errorBox("The file could not be opened", e, () => openFileWorkbench(f))); }
    return;
  }
  loadText(false);

  async function loadText(full) {
    let r;
    try { r = await api(`/fs/read?path=${encodeURIComponent(f.path)}${full ? "&full=1" : ""}`); }
    catch (e) { return frame.replaceChildren(head, errorBox("The file could not be opened", e, () => loadText(full))); }
    if (r.binary) {
      return frame.replaceChildren(head, emptyBox("file", "This is not a text file",
        `${fmtBytes(r.size)}. Download it to open it in an app.`), tools());
    }
    if (r.truncated) {
      // never editable: saving would cut the file off where the preview ends
      return frame.replaceChildren(head,
        el("div", { class: "note" }, `This file is ${fmtBytes(r.size)}. You see the beginning. `,
          r.editable_size === false ? "It is too large to edit here." :
            el("button", { class: "linkish", onclick: (e) => { e.target.textContent = "loading…"; loadText(true); } }, "Load all of it to edit")),
        el("pre", { class: "file-view" }, r.content), tools());
    }
    editText(r, full);
  }

  function editText(r, whole) {
    const area = el("textarea", { class: "fileedit-area", spellcheck: "false", autocapitalize: "off",
      autocomplete: "off", "aria-label": `Content of ${f.name}` });
    area.value = r.content;
    let saved = area.value, modified = r.modified, busy = false;
    const status = el("span", { class: "muted file-status", role: "status" });
    const save = el("button", { class: "btn small primary iconled", disabled: "", onclick: () => store() }, ic("save"), " Save");
    const dirty = () => area.value !== saved;
    area.addEventListener("input", () => {
      save.disabled = !dirty() || busy;
      status.textContent = dirty() ? "not saved yet" : "";
    });
    async function store(force) {
      if (busy) return;
      busy = true; save.disabled = true; status.textContent = "saving…";
      const text = area.value;
      try {
        const w = await postJson("/fs/write", { path: f.path, content: text,
          expected_modified: force ? null : modified, whole });
        saved = text; modified = w.modified;
        status.replaceChildren("saved", ...(w.version ? [" · ", el("button", { class: "linkish", onclick: () => undo(w.version) }, "undo")] : []));
        hap("light");
      } catch (e) {
        status.textContent = "";
        if (e.status === 409) {
          const a = await ask({ title: "The file changed meanwhile", icon: "alert-triangle",
            text: "Somebody else, or a program, saved it since you opened it.", ok: "Save mine anyway", cancel: "Keep looking" });
          if (a) { busy = false; return store(true); }
        } else failed("Not saved", e);
      }
      busy = false; save.disabled = !dirty();
    }
    async function undo(version) {
      try { await postJson("/fs/restore", { version }); toast("The version before is back", { kind: "good" }); loadText(whole); }
      catch (e) { failed("Not undone", e); }
    }
    area.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); if (dirty()) store(); }
      if (e.key === "Tab" && !e.shiftKey && !e.ctrlKey && !e.altKey) {     // code needs its tabs; Esc leaves the field
        e.preventDefault(); e.stopPropagation();
        area.setRangeText("\t", area.selectionStart, area.selectionEnd, "end");
        area.dispatchEvent(new Event("input"));
      }
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); save.disabled ? $("#modal-close").focus() : save.focus(); }
    });
    sheet.guard = async () => !dirty() || !area.isConnected ||
      sure("Close without saving?", "Your changes to this file are lost.", "Discard changes");
    frame.replaceChildren(head, area, tools(save), status);
  }
}

/* Same server: a link, so large videos can be scrubbed. Another server in the
   list: the page may not embed its files, so fetch the bytes. */
async function previewUrl(f) {
  if (!apiBase()) return fileLink(f.path);
  if (f.size > 40 * 1024 * 1024) throw new Error("Too large for a preview, download it instead.");
  const res = await fetch(`${apiBase()}/api/fs/raw?path=${encodeURIComponent(f.path)}`,
    { headers: { Authorization: "Bearer " + state.token } });
  if (!res.ok) throw new Error(`Error ${res.status}`);
  const url = URL.createObjectURL(await res.blob());
  window.addEventListener("pocketadm-modal-closed", () => URL.revokeObjectURL(url), { once: true });
  return url;
}

/* --------------------------------------------------------------- trash */

async function openTrash() {
  const body = el("div", {}, skeletonRows(4));
  openModal("Trash", body);
  render();
  async function render() {
    let r;
    try { r = await api("/fs/trash"); }
    catch (e) { return body.replaceChildren(errorBox("The trash could not be opened", e, render)); }
    if (!r.items.length) {
      return body.replaceChildren(emptyBox("trash-2", "The trash is empty",
        `Deleted files stay here for ${r.keep_days} days before they are gone for good.`));
    }
    body.replaceChildren(
      el("div", { class: "row-inline", style: "margin-bottom:10px;justify-content:space-between" },
        el("span", { class: "muted" }, `${plural(r.items.length, "item")} · ${fmtBytes(r.total)} · kept for ${r.keep_days} days`),
        el("button", { class: "btn small danger", onclick: async () => {
          if (!(await sure("Empty the trash?", `${plural(r.items.length, "item")} cannot be brought back afterwards.`, "Delete for good"))) return;
          try { await postJson("/fs/trash/empty", { ids: null }); } catch (e) { failed("Not emptied", e); }
          render();
        } }, "Empty trash")),
      el("div", { class: "files-list" }, ...r.items.map((t) => el("div", { class: "file-row" },
        el("div", { class: "file-open static" },
          el("span", { class: "file-ico" + (t.dir ? " dir" : "") }, ic(t.dir ? "folder" : FILE_ICONS[t.kind] || "file")),
          el("span", { class: "file-main" }, el("span", { class: "file-name" }, t.name),
            el("span", { class: "file-facts" }, [t.folder, timeAgo(t.deleted), t.size != null ? fmtBytes(t.size) : ""]
              .filter(Boolean).join(" · ")))),
        el("button", { class: "btn small", onclick: async function () {
          this.disabled = true; await restoreTrash([t.id]); render();
        } }, "Restore"),
        el("button", { class: "file-kebab", "aria-label": `Delete ${t.name} for good`, onclick: async () => {
          if (!(await sure(`Delete “${t.name}” for good?`, "It cannot be brought back afterwards.", "Delete for good"))) return;
          try { await postJson("/fs/trash/empty", { ids: [t.id] }); } catch (e) { failed("Not deleted", e); }
          render();
        } }, ic("x"))))));
  }
}

/* -------------------------------------------------- search and space use */

async function searchFiles(q) {
  const base = filesState.path, body = el("div", {}, skeletonRows(5));
  openModal(`“${q}” in ${hostPath(base)}`, body);
  try {
    const r = await api(`/fs/search?path=${encodeURIComponent(base)}&q=${encodeURIComponent(q)}`);
    if (!r.hits.length) return body.replaceChildren(emptyBox("search", "Nothing found", "Names are searched, not what is inside the files."));
    body.replaceChildren(
      el("p", { class: "muted", style: "margin-bottom:8px" }, plural(r.hits.length, "hit") + (r.complete ? "" : ", and possibly more")),
      el("div", { class: "files-list" }, ...r.hits.map((h) => el("div", { class: "file-row" },
        el("button", { class: "file-open", onclick: () => {
          closeModal();
          h.dir ? loadFiles(h.path) : loadFiles(parentOf(h.path)).then(() => openFileWorkbench(h));
        } },
          el("span", { class: "file-ico" + (h.dir ? " dir" : "") }, ic(h.dir ? "folder" : FILE_ICONS[h.kind] || "file")),
          el("span", { class: "file-main" }, el("span", { class: "file-name" }, h.name),
            el("span", { class: "file-facts" }, hostPath(parentOf(h.path)))))))));
  } catch (e) { body.replaceChildren(errorBox("The search did not work", e, () => searchFiles(q))); }
}

async function showFolderUsage(path) {
  const body = el("div", {}, el("p", { class: "muted", style: "margin-bottom:10px" }, "Measuring, large folders take a moment…"), skeletonRows(6));
  openModal("What takes up space", body);
  try {
    const r = await api("/fs/usage?path=" + encodeURIComponent(path));
    const items = r.children.slice(0, 40).filter((c) => c.bytes > 0);
    const loose = r.total - r.children.reduce((n, c) => n + c.bytes, 0);
    if (loose > 1024 * 1024 && r.children.length < 60) items.push({ name: "Files directly in this folder", bytes: loose });
    items.sort((a, b) => b.bytes - a.bytes);
    const most = Math.max(1, ...items.map((c) => c.bytes));
    body.replaceChildren(
      el("p", { class: "muted", style: "margin-bottom:10px" }, `${hostPath(path)} · ${fmtBytes(r.total)}` + (r.partial ? " so far, it was too much to measure completely" : "")),
      items.length ? el("div", { class: "files-list" }, ...items.map((c) => el("div", { class: "file-row" },
        el("button", { class: "file-open", onclick: () => {
          if (c.path) showFolderUsage(c.path); else { closeModal(); openFiles(path); }
        } },
          el("span", { class: "file-ico" + (c.path ? " dir" : "") }, ic(c.path ? "folder" : "file")),
          el("span", { class: "file-main" }, el("span", { class: "file-name" }, c.name),
            el("span", { class: "use-bar" }, el("span", { style: `width:${Math.max(1, c.bytes / most * 100)}%` }))),
          el("span", { class: "file-size" }, fmtBytes(c.bytes)))))) : emptyBox("folder-open", "This folder is empty"));
  } catch (e) { body.replaceChildren(errorBox("Could not be measured", e, () => showFolderUsage(path))); }
}
