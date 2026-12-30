/* PocketADM - long work on the server (pulling an image, a backup) followed
   from here. The work does not depend on this page: closing the sheet, a locked
   phone or a lost connection only stop the watching. */
"use strict";

/* `onDone` runs once the job succeeded and the sheet is closed. */
function jobModal(title, jobId, note, onDone, { fix = "", success = null } = {}) {
  const finish = onDone || (() => { loadUpdates(true); refreshLive(); });
  const log = el("div", { class: "joblog", tabindex: "0", "aria-label": "Log" });
  const step = el("div", { class: "job-step", role: "status" }, "Starting…");
  const hint = note ? el("div", { class: "muted" }, note) : null;
  const time = el("span", { class: "job-time muted" });
  const mark = el("span", { class: "job-mark run" });
  const end = el("div", {});
  const body = el("div", { class: "job" },
    el("div", { class: "job-head" }, mark, el("div", { class: "job-main" }, step, hint), time),
    log, end);
  const show = () => { openModal(title, body, { guard }); };
  const began = Date.now();
  const clock = setInterval(() => { time.textContent = fmtSeconds((Date.now() - began) / 1000); }, 1000);
  let over = false, watched = true;
  // closing while it runs is fine, but should not leave people wondering
  const guard = async () => {
    if (!over) {
      watched = false;
      toast(`${title} continues in the background`, { action: { label: "Show", run: () => { watched = true; show(); } } });
    } else if (over === "done") setTimeout(finish, 0);
    return true;
  };
  const stop = (state, text) => {
    over = state;
    clearInterval(clock);
    mark.className = "job-mark " + state;
    mark.append(ic(state === "done" ? "check" : "x"));
    step.textContent = text;
    hint?.remove();
    hap(state === "done" ? "success" : "error");
    if (!watched) toast(`${title}: ${text}`, { kind: state === "done" ? "good" : "bad", action: { label: "Show", run: show } });
  };
  show();
  followJob(jobId, log, (line) => { step.textContent = line; }).then((lines) => {
    stop("done", "Done");
    end.append(...(success ? [success(lines)] : []),
      el("button", { class: "btn primary wide", onclick: dismissModal }, "Close"));
    if (!watched) finish();
  }, (e) => {
    stop("bad", e.lost ? "The connection to this job is gone" : "It did not work");
    const tail = log.textContent.split("\n").slice(-14).join("\n");
    end.append(el("div", { class: "card-actions" },
      askAiButton(fix || `A job in PocketADM failed on my server. Job: ${title}. ` +
        `Here is the end of the log:\n\`\`\`\n${tail}\n\`\`\`\nPlease find the cause and fix it.`, "Fix with AI", "wrench"),
      el("button", { class: "btn small iconled", onclick: () => { navigator.clipboard?.writeText(log.textContent); toast("Log copied"); } },
        ic("copy"), " Copy log"),
      el("button", { class: "btn small", onclick: () => { closeModal(); finish(); } }, "Close")));
  });
}

const fmtSeconds = (s) => s < 60 ? `${Math.floor(s)} s` : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")} min`;

/* Show a job's log until it ends; resolves with its lines, rejects when the job
   failed. A broken connection is not a failed job: ask again until the server
   answers, then read the log from the start. */
async function followJob(jobId, box, onLine = () => {}) {
  let lines = [], lost = 0;
  while (true) {
    try {
      lines = await readJob(jobId, box, onLine);
      const last = lines.pop() || "";
      if (last.startsWith("[job done")) return lines;
      if (last.startsWith("[job error")) throw Object.assign(new Error("job failed"), { job: true });
    } catch (e) {
      if (e.job) throw e;
      if (e.status === 404) throw Object.assign(new Error("PocketADM was restarted meanwhile"), { lost: true });
      if (e.message === "unauthorized" || ++lost > 150) throw Object.assign(e, { lost: true });
      if (lost === 2) onLine("Waiting for the server to answer again…");
    }
    await new Promise((r) => setTimeout(r, document.hidden ? 4000 : 2000));
  }
}

async function readJob(jobId, box, onLine) {
  const res = await fetch(`${apiBase()}/api/jobs/${jobId}/stream`, { headers: { Authorization: "Bearer " + state.token } });
  if (!res.ok) throw Object.assign(new Error("stream failed"), { status: res.status });
  const reader = res.body.getReader(), decoder = new TextDecoder(), lines = [];
  // progress lines replace each other instead of filling the log
  const progress = (l) => l && (l.startsWith("Layers ") || l.startsWith("⏳")) ? l[0] : "";
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const parts = buf.split("\n");
    buf = parts.pop();
    for (const line of parts) {
      if (!line) continue;
      if (progress(line) && progress(line) === progress(lines[lines.length - 1])) lines[lines.length - 1] = line;
      else lines.push(line);
      if (!line.startsWith("[job ") && !line.startsWith("⏳")) onLine(line.replace(/^[✓✕◌→\s]+/, "").slice(0, 140));
    }
    const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    box.textContent = lines.filter((l) => !l.startsWith("[job ")).join("\n");
    if (follow) box.scrollTop = box.scrollHeight;
  }
  return lines;
}
