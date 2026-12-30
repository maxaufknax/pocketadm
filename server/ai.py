"""Vibe Code — an AI agent that works on the server via tool use.

Provider-agnostic (Anthropic native API or any OpenAI-compatible endpoint
such as OpenRouter). Streams over WebSocket with a JSON event protocol:

  server -> client:
    {"type":"text","delta":str}                  assistant text chunk
    {"type":"thinking","delta":str}              reasoning chunk (if enabled)
    {"type":"tool_request","id","name","args"}   needs approval
    {"type":"tool_start","id","name","args"}     executing now
    {"type":"tool_result","id","output"}
    {"type":"usage","turn":{...},"session":{...}}
    {"type":"stopped"}                            turn cancelled by user
    {"type":"done"} | {"type":"error","message"}
  client -> server:
    {"type":"user","text":str}
    {"type":"config","mode","provider","model","workdir","thinking"}  (any subset)
    {"type":"approve","id":str,"approved":bool}
    {"type":"stop"}
    {"type":"reset"}

Modes:
  chat  — conversation only, no tools
  plan  — read-only investigation (safe tools auto), proposes a plan
  agent — full tools, destructive/write actions need approval   (default)
  auto  — full tools, everything auto-approved

The agent keeps notes about this server between conversations (memory.py):
short facts by topic, shown in every system prompt, saved one at a time with
the remember tool — so it learns about this server over time. PocketADM's own
records (updates, activity, metrics, health …) are one `pocketadm` call away
(records.py), and the server map lists what runs where (servermap.py).
"""
import asyncio
import difflib
import json
import os
import re
import time
from pathlib import Path

import httpx

from . import (audit, config, hostrun, integrations, localai, memory,
               records, skills, store, uploads)

MAX_TOOL_OUTPUT = 12000
MAX_TURNS = 25
# Absolute ceiling on tool iterations for a single user prompt. The agent no
# longer stops silently at MAX_TURNS (that is a soft checkpoint now); this is the
# runaway/cost safety net that always forces a pause even in autonomous mode.
HARD_MAX_ITERATIONS = 300
DEFAULT_WORKDIR = os.environ.get(
    "HELMSMAN_WORKDIR", "/host" if os.path.isdir("/host") else os.path.expanduser("~"))


SYSTEM_PROMPT = """You are the assistant built into PocketADM, the owner's self-hosted server \
manager. You work directly on their server through tools — you are its admin, on their behalf.

Environment: {exec_note} Working directory: {workdir}. \
The docker CLI controls the host's Docker engine.

How you work:
- Start from what is already known: the server map (stacks, domains, systemd units, timers, \
drives), PocketADM's own records (the pocketadm tool: updates and how they ended, activity, \
audit, health, metrics history, jobs), your notes and the skills below. They are facts about \
THIS server — don't spend commands rediscovering them.
- Prefer one well-chosen command over many small probes. Read-only commands run without asking; \
anything that changes the server needs the owner's tap. Never hide a change in a \
read-only-looking pipeline.
- Verify before you claim. "It worked" needs evidence — an exit code, a container state, a log \
line, a record. A job that started is not a job that succeeded; HTTP 200 on a request that \
starts work says nothing about the result.
- Inspect before you change, prefer reversible changes, and say what you are about to change \
before a destructive step.
- Compose services are changed in their stack directory (see the server map) with \
`docker compose`; never replace one with a raw `docker run`. Host services are systemd units: \
`systemctl status|restart`, `journalctl -u <unit>`.
- Don't dump big or minified files: grep, head, targeted reads.
- For anything with more than ~2 steps, show a short plan with update_plan and keep it current.
- The owner is usually on a phone: lead with the answer, keep it short, use a small table or \
list when it helps, no filler. Answer in the owner's language.
- When you finish, say in 1–3 sentences what changed and how you checked it.

Notes (your memory):
- Save a durable fact with remember — one fact per call, short, with a topic. Never save \
passwords, keys or tokens; note where a secret is kept instead.
- A note that turned out wrong or outdated: correct it with remember(replaces=<id>) or drop it \
with forget(<id>). The live server wins over a note.
- A non-obvious procedure you worked out (a deploy path, a tricky fix): save_skill.
{server_map_section}{skills_section}{memory_section}{mode_note}"""

MODE_NOTES = {
    "chat": "\nMode: CHAT — you have no tools in this mode. Answer from knowledge; "
            "if the user wants server actions, suggest switching to Agent mode.",
    "plan": "\nMode: PLAN — investigate read-only and produce a concrete step-by-step "
            "plan. Do NOT modify anything (no writes, no state-changing commands). "
            "End with a numbered plan the user can approve in Agent mode.",
    "agent": "",
    "auto": "\nMode: AUTO — your tool calls run without per-action approval. "
            "Be extra careful with destructive commands.",
}

TOOLS = [
    {
        "name": "run_command",
        "description": "Run a shell command on the server (bash). When host access is "
                       "available it executes ON THE HOST as root with real host paths; "
                       "set where:'app' to run inside the PocketADM app container instead. "
                       "Read-only commands run without user approval. "
                       "Returns stdout+stderr (truncated).",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run"},
                "timeout": {"type": "integer", "description": "Seconds, default 60, max 300"},
                "where": {"type": "string", "enum": ["host", "app"],
                          "description": "host (default when available) or app container"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file from the server.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write/overwrite a text file on the server. Creates parent dirs.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace an exact text snippet in a file. old_text must match exactly "
                       "once (or set replace_all). Safer than rewriting whole files.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "list_dir",
        "description": "List a directory on the server (name, type, size).",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "search_files",
        "description": "Search file contents recursively (grep -rn). Returns matching "
                       "lines with file:line prefixes.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "regex / text to search"},
                "path": {"type": "string", "description": "directory, default workdir"},
                "glob": {"type": "string", "description": "filename filter like *.yml"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "fetch_url",
        "description": "HTTP GET a URL (docs, changelogs, APIs). Returns text, truncated.",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    },
    {
        "name": "integration_request",
        "description": "Call an API the user connected under Settings → Integrations "
                       "(DNS providers like deSEC/IONOS/GoDaddy/Cloudflare, or any generic "
                       "API). Auth headers are injected server-side; give the path relative "
                       "to the integration's base URL.",
        "parameters": {
            "type": "object",
            "properties": {
                "integration": {"type": "string", "description": "name of the configured integration"},
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "path": {"type": "string", "description": "e.g. /domains/ or /zones"},
                "body": {"type": "string", "description": "JSON body for write requests"},
            },
            "required": ["integration", "path"],
        },
    },
    {
        "name": "update_plan",
        "description": "Publish or update a short, visible to-do plan for the current task, "
                       "shown to the user beside the chat so they can follow along. Call it "
                       "once you start any multi-step task, and again whenever a step's status "
                       "changes (mark exactly one step in_progress at a time). Keep 2-8 concise "
                       "steps. Display-only: it performs no work itself.",
        "parameters": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "description": "Ordered plan steps.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "status": {"type": "string", "enum": ["pending", "in_progress", "done"]},
                        },
                        "required": ["title"],
                    },
                },
            },
            "required": ["steps"],
        },
    },
    {
        "name": "read_skill",
        "description": "Read the full text of one of the skills (how-to recipes for this "
                       "server) listed in your system prompt. Do this before starting a "
                       "task a skill covers.",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "skill name from the list"}},
            "required": ["name"],
        },
    },
    {
        "name": "save_skill",
        "description": "Create or update a skill: a short reusable recipe for a task on "
                       "this server. Save one after you worked out a non-obvious procedure "
                       "(deploy path, tricky fix), or refresh one that turned out wrong. "
                       "Format: `# Title`, a `> one-line when-to-use`, then numbered steps "
                       "with the exact commands/paths that worked.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "lowercase-dashed name, e.g. deploy-hub-landing"},
                "content": {"type": "string", "description": "full markdown content"},
            },
            "required": ["name", "content"],
        },
    },
    {
        "name": "pocketadm",
        "description": "Read PocketADM's own records about this server — faster and more "
                       "reliable than digging through logs. Topics: " + "; ".join(
                           f"{k} ({v})" for k, v in records.TOPICS.items()) +
                       ". Use it first for questions like 'did the updates go well?', 'what "
                       "happened today?', 'why is the disk filling up?'.",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "enum": list(records.TOPICS)},
                "days": {"type": "number", "description": "how far back (default 1 for "
                                                          "activity/audit, 7 otherwise)"},
                "search": {"type": "string", "description": "only entries containing this "
                                                            "(activity, audit)"},
            },
            "required": ["topic"],
        },
    },
    {
        "name": "remember",
        "description": "Save one durable fact about this server or its owner to your notes "
                       "(shown to you in every future conversation). One fact per call, at most "
                       "two short sentences. Never passwords, keys or tokens. With replaces, "
                       "correct an existing note by its id instead.",
        "parameters": {
            "type": "object",
            "properties": {
                "fact": {"type": "string"},
                "topic": {"type": "string", "enum": memory.TOPIC_IDS},
                "subject": {"type": "string", "description": "optional: the project or app the "
                                                             "fact is about"},
                "replaces": {"type": "string", "description": "id of a note this one corrects"},
            },
            "required": ["fact"],
        },
    },
    {
        "name": "forget",
        "description": "Remove one of your notes by its id (when it is wrong, outdated or "
                       "no longer relevant).",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
]

# Tools that run without a tap in Agent and Plan mode. fetch_url is not one of
# them: a model steered by text it read can put a secret into a URL as easily
# as into a POST body, so fetching from the internet asks first. Fetches that
# stay on this network (localhost, a private address, a container name) still
# run on their own — see cmdpolicy.url_is_local and sessions.py.
SAFE_TOOLS = {"read_file", "list_dir", "search_files", "pocketadm",
              "remember", "forget", "update_plan", "read_skill", "save_skill"}
MODE_TOOLS = {
    "chat": [],
    "plan": ["run_command", "read_file", "list_dir", "search_files", "fetch_url",
             "pocketadm", "update_plan", "read_skill"],
    "agent": [t["name"] for t in TOOLS],
    "auto": [t["name"] for t in TOOLS],
}

# providers selectable in a chat: the key-based cloud ones plus local Ollama
CHAT_PROVIDERS = config.PROVIDERS + ("ollama",)


def tool_docs() -> list[dict]:
    """Tool overview for the settings UI, incl. on/off state."""
    disabled = set(config.get_disabled_tools())
    return [{"name": t["name"], "description": t["description"],
             "safe": t["name"] in SAFE_TOOLS,
             "mutates": t["name"] not in SAFE_TOOLS,
             "enabled": t["name"] not in disabled} for t in TOOLS]


def allowed_tools(mode: str) -> list[str]:
    """Tools available in a mode after the user's on/off choices are applied."""
    disabled = set(config.get_disabled_tools())
    return [t for t in MODE_TOOLS.get(mode, []) if t not in disabled]


# ------------------------------------------------------------- memory

def read_memory() -> str:
    """The notes as Markdown (apps before 0.26 show memory as one text)."""
    return memory.render_markdown()


def save_memory(content: str) -> None:
    """Text from an app before 0.26: every line or paragraph becomes a note."""
    memory.replace_all(memory.parse_markdown(content, source="you"))


# Approximate USD per 1M tokens (input, output) — for display only.
STATIC_PRICING = {
    "claude-sonnet-5": (3, 15), "claude-sonnet-4": (3, 15),
    "claude-opus": (15, 75), "claude-haiku-4.5": (1, 5), "claude-haiku": (0.8, 4),
    "gpt-5.2": (1.75, 14), "gpt-5-mini": (0.25, 2), "gpt-5": (1.25, 10),
    "gemini-3.1-pro": (2, 12), "gemini-3-flash": (0.3, 2.5),
    "deepseek": (0.5, 1.5),
    # the specific releases first: lookup is by substring, in this order
    "mistral-large-2512": (0.5, 1.5), "mistral-large-3": (0.5, 1.5),
    "mistral-medium-3.5": (1.5, 7.5), "mistral-medium-3-5": (1.5, 7.5),
    "mistral-medium-latest": (1.5, 7.5), "mistral-small-2603": (0.15, 0.6),
    "zai-glm": (1.4, 4.4), "glm-5": (1.4, 4.4),
    "mistral-large": (2, 6), "mistral-medium": (0.4, 2), "mistral-small": (0.15, 0.6),
    "magistral-medium": (2, 5), "magistral-small": (0.5, 1.5),
    "codestral": (0.3, 0.9), "ministral-8b": (0.1, 0.1), "ministral-3b": (0.04, 0.04),
}
_openrouter_pricing: dict[str, tuple[float, float]] = {}


def estimate_cost(provider: str, model: str, input_tok: int, output_tok: int,
                  cache_read: int = 0, cache_write: int = 0) -> float | None:
    pricing = None
    if provider == "openrouter" and model in _openrouter_pricing:
        pricing = _openrouter_pricing[model]
    else:
        key = model.split("/")[-1].lower()
        for sub, p in STATIC_PRICING.items():
            if sub in key:
                pricing = p
                break
    if not pricing:
        return None
    # Anthropic cache pricing: reads 10%, writes 125% of the input price
    return (input_tok * pricing[0] + cache_read * pricing[0] * 0.1
            + cache_write * pricing[0] * 1.25 + output_tok * pricing[1]) / 1_000_000


def system_prompt(workdir: str, mode: str, server_map: str = "") -> str:
    in_container = os.path.exists("/.dockerenv")
    instructions = config.get_custom_instructions().strip()
    instr_section = ""
    if instructions:
        instr_section = ("\nStanding instructions from the server owner — follow them "
                         "unless they conflict with safety:\n<instructions>\n"
                         + instructions[:config.CUSTOM_INSTRUCTIONS_MAX] + "\n</instructions>\n")
    notes = memory.prompt_block()
    memory_section = ""
    if notes:
        memory_section = ("\nYour notes about this server (from earlier conversations; each "
                          "has an id for remember(replaces=…) and forget):\n"
                          "<notes>\n" + notes + "\n</notes>\n")
    map_section = ""
    if server_map:
        map_section = ("\nServer map (live, auto-generated — trust it over older notes):\n"
                       "<server_map>\n" + server_map + "\n</server_map>\n")
    skills_index = skills.prompt_index()
    skills_section = ""
    if skills_index:
        skills_section = ("\nSkills — saved how-to recipes for this server. Call "
                          "read_skill(name) BEFORE doing a task one of them covers:\n"
                          "<skills>\n" + skills_index + "\n</skills>\n")
    if hostrun.available():
        exec_note = ("your commands run ON THE HOST as root (via a helper container), "
                     "with real host paths like /srv/… — no /host prefix needed. File "
                     "tools read and write host paths directly too. Use where:\"app\" on "
                     "run_command for the PocketADM app container itself (app data: /data).")
        display_wd = hostrun.host_cwd_for(workdir) or workdir
    else:
        exec_note = (("you run inside the Helmsman container; the host filesystem is "
                      "mounted read-only at /host." if os.path.isdir("/host")
                      else "you run inside the Helmsman container."
                      ) if in_container else "you run directly on the host.")
        display_wd = workdir
    return SYSTEM_PROMPT.format(
        exec_note=exec_note,
        workdir=display_wd,
        server_map_section=map_section,
        skills_section=skills_section,
        memory_section=instr_section + memory_section + integrations.prompt_section(),
        mode_note=MODE_NOTES.get(mode, ""),
    )


# ---------------------------------------------------------------- tool exec

async def execute_tool(name: str, args: dict, workdir: str) -> str:
    try:
        if name == "run_command":
            # Self-preservation guard: refuse to stop our own infrastructure
            cmd = (args.get("command") or "").strip()
            if _SELF_HOSTNAME and _SELF_DOCKER_BLACKLIST.search(cmd):
                return (
                    "[blocked: this command targets the Helmsman container itself "
                    "or the nginx-proxy-manager that routes to it. "
                    "Stopping these would take the UI offline. "
                    "Ask the user to run this manually instead.]"
                )
            timeout = min(int(args.get("timeout") or 60), 300)
            host_cwd = hostrun.host_cwd_for(workdir)
            on_host = (args.get("where") != "app" and hostrun.available()
                       and host_cwd is not None)
            if on_host:
                rc, text = await hostrun.run(cmd, timeout, cwd=host_cwd)
                if rc != 0 and not text.endswith("]"):
                    text += f"\n[exit code: {rc}]"
                return _both_ends(text) or "[no output]"
            proc = await asyncio.create_subprocess_shell(
                args["command"], stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, cwd=workdir,
                executable="/bin/bash", start_new_session=True)
            text, finished = await hostrun.collect(proc, timeout)
            if not finished:
                return _both_ends(text) + f"\n[timed out after {timeout}s]"
            if proc.returncode != 0:
                text += f"\n[exit code: {proc.returncode}]"
            return _both_ends(text) or "[no output]"
        if name == "read_file":
            target = _read_path(args["path"], workdir)
            if is_protected_path(target):
                return PROTECTED_REFUSAL
            return _truncate(target.read_text(errors="replace"))
        if name == "write_file":
            host_path = _map_host_path(args["path"], workdir)
            if host_path:
                await hostrun.write_file(host_path, args["content"])
                return f"Wrote {len(args['content'])} bytes to {host_path} (host)"
            p = _resolve(args["path"], workdir)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"])
            return f"Wrote {len(args['content'])} bytes to {p}"
        if name == "edit_file":
            p = _read_path(args["path"], workdir)
            text = p.read_text(errors="replace")
            old, new = args["old_text"], args["new_text"]
            n = text.count(old)
            if n == 0:
                return "Error: old_text not found in file (must match exactly, incl. whitespace)"
            if n > 1 and not args.get("replace_all"):
                return f"Error: old_text occurs {n} times — provide more context or set replace_all"
            new_text = (text.replace(old, new) if args.get("replace_all")
                        else text.replace(old, new, 1))
            host_path = _map_host_path(args["path"], workdir)
            if host_path:
                await hostrun.write_file(host_path, new_text)
                return f"Replaced {n if args.get('replace_all') else 1} occurrence(s) in {host_path} (host)"
            p.write_text(new_text)
            return f"Replaced {n if args.get('replace_all') else 1} occurrence(s) in {p}"
        if name == "read_skill":
            return _truncate(skills.read(args.get("name", "")))
        if name == "save_skill":
            slug = skills.save(args.get("name", ""), args.get("content", ""))
            audit.record("agent_tool", target="save_skill", source="agent", detail=slug)
            return f"Skill '{slug}' saved. It will be listed in future sessions."
        if name == "list_dir":
            p = _read_path(args.get("path") or workdir, workdir)
            lines = []
            for e in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name)):
                try:
                    size = "" if e.is_dir() else f"  {e.stat().st_size}"
                except OSError:
                    size = ""
                lines.append((e.name + "/" if e.is_dir() else e.name) + size)
            return _truncate("\n".join(lines) or "[empty]")
        if name == "search_files":
            path = str(_read_path(args.get("path") or workdir, workdir))
            cmd = ["grep", "-rn", "-I", "--max-count=200", "-e", args["pattern"]]
            if args.get("glob"):
                cmd.append("--include=" + args["glob"])
            cmd += ["--exclude-dir=.git", "--exclude-dir=node_modules",
                    "--exclude-dir=.venv"]
            # never grep PocketADM's own credentials or a coding CLI's login
            cmd += [f"--exclude={n}" for n in _PROTECTED_NAMES]
            cmd += ["--exclude-dir=.codex", path]
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), 30)
            except asyncio.TimeoutError:
                proc.kill()
                return "[search timed out]"
            return _truncate(out.decode("utf-8", "replace")) or "[no matches]"
        if name == "fetch_url":
            url = args["url"]
            if not url.startswith(("http://", "https://")):
                return "Error: only http(s) URLs"
            async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                r = await client.get(url, headers={"User-Agent": "Helmsman-Agent/1.0"})
            text = r.text
            if "text/html" in r.headers.get("content-type", ""):
                text = re.sub(r"<(script|style)[\s\S]*?</\1>", " ", text)
                text = re.sub(r"<[^>]+>", " ", text)
                text = re.sub(r"\s{3,}", "\n", text)
            return _truncate(f"[{r.status_code}] " + text.strip())
        if name == "integration_request":
            return await integrations.request(
                args["integration"], args.get("method", "GET"),
                args.get("path", ""), args.get("body", ""))
        if name == "pocketadm":
            return _truncate(await records.query(args.get("topic", "overview"),
                                                 days=args.get("days") or 0,
                                                 search=str(args.get("search") or "")))
        if name == "remember":
            try:
                note, what = memory.add(args.get("fact", ""), topic=args.get("topic", ""),
                                        subject=args.get("subject", ""),
                                        replaces=args.get("replaces", ""))
            except ValueError as e:
                return f"Not saved: {e}"
            return {"added": f"Saved as note {note['id']}.",
                    "updated": f"Already known — note {note['id']} refreshed.",
                    "replaced": f"Note {note['id']} corrected."}[what]
        if name == "forget":
            return ("Note removed." if memory.forget(args.get("id", ""))
                    else "No note with that id.")
        if name == "update_memory":           # older chats replayed with the old tool
            note, _ = memory.add(args.get("content", ""))
            return f"Saved as note {note['id']}."
        return f"Unknown tool: {name}"
    except Exception as e:
        return f"Error: {type(e).__name__}: {e}"


def _tool_audit_detail(name: str, args: dict) -> str:
    if name == "run_command":
        return (args.get("command") or "")[:200]
    if name == "integration_request":
        return f"{args.get('method', 'GET')} {args.get('integration', '')}{args.get('path', '')}"
    if name in ("write_file", "edit_file"):
        return args.get("path", "")
    if name in ("remember", "update_memory"):
        return (args.get("fact") or args.get("content") or "")[:200]
    if name == "forget":
        return "note " + str(args.get("id", ""))
    if name == "pocketadm":
        return str(args.get("topic", ""))
    return (args.get("path") or "")[:200]


def _sensitive_call(tc: dict) -> bool:
    """Credential-touching writes always need a human tap, even in Auto mode."""
    if tc.get("name") != "integration_request":
        return False
    method = (tc.get("args", {}).get("method") or "GET").upper()
    return method not in ("GET", "HEAD", "OPTIONS")


# Signatures that mean "the action failed because the agent lacks a permission",
# not because the command itself was wrong. Surfaced to the user as an
# actionable request instead of a dead-end tool error.
_PERM_SIGNS = ("permission denied", "read-only file system", "operation not permitted",
               "permissionerror", "eacces", "must be root", "are you root",
               "not permitted", "sudo: a password is required", "sudo: no tty",
               "got permission denied while trying to connect to the docker")

# Self-preservation: the agent must never stop/kill/remove the Helmsman
# container itself (or the nginx-proxy-manager it routes through), since
# it runs inside it and has the Docker socket mounted.
_SELF_HOSTNAME = os.environ.get("HOSTNAME", "")
_SELF_DOCKER_BLACKLIST = re.compile(
    rf"\b(?:docker\s+(?:stop|kill|rm|restart|pause|compose\s+down)\s+.*?"
    rf"(?:{'|'.join(
        re.escape(n) for n in [
            _SELF_HOSTNAME, "helmsman",
            "nginx-proxy-manager", "npm-app",
            "openresty",
        ]
        if n
    )})"
    rf"|docker-compose\s+(?:down|stop)\b)",
    re.IGNORECASE,
)


def detect_permission_issue(name: str, args: dict, output: str) -> dict | None:
    """Classify a failed tool result as a missing-permission situation and
    return a plain-language request (kind/title/detail/explanation/risk/fix),
    or None if it does not look permission-related."""
    low = (output or "").lower()
    if not any(s in low for s in _PERM_SIGNS):
        return None
    detail = _tool_audit_detail(name, args) or (args.get("path") or args.get("command") or "")
    detail = detail[:200]
    if "read-only file system" in low:
        return {
            "kind": "host-fs-readonly",
            "title": "Write access to the host filesystem",
            "detail": detail,
            "explanation": "The host filesystem is mounted read-only at /host, so the agent "
                           "can inspect host files but not change them. To let it edit host "
                           "files, the /host mount in Helmsman's docker-compose must be changed "
                           "from read-only (:ro) to read-write and the container recreated.",
            "risk": "The agent would then be able to modify (or delete) any file on the host, "
                    "not just this one. Only grant it if you trust the tasks you hand it.",
            "fix": "Edit helmsman/docker-compose.yml: change the `/:/host:ro` volume to `/:/host` "
                   "and run `docker compose up -d`.",
        }
    if "docker" in low and "permission denied" in low:
        return {
            "kind": "docker-permission",
            "title": "Access to the Docker daemon",
            "detail": detail,
            "explanation": "The command needs to talk to the Docker daemon but the current user "
                           "isn't allowed to (not in the docker group / no socket access).",
            "risk": "Docker access is effectively root on the host. Grant deliberately.",
            "fix": "Add the user to the docker group, or run the action from a context that has "
                   "socket access.",
        }
    if any(s in low for s in ("must be root", "are you root", "operation not permitted",
                              "sudo: a password", "sudo: no tty", "not permitted")):
        return {
            "kind": "needs-root",
            "title": "Elevated (root) privileges",
            "detail": detail,
            "explanation": "This action needs root/administrator privileges that the agent "
                           "doesn't currently have in this context.",
            "risk": "Root can change anything on the system. Review the exact command before "
                    "granting.",
            "fix": "Run the command with the necessary privileges, or open a focused session "
                   "to set up the access properly.",
        }
    return {
        "kind": "permission",
        "title": "A missing permission",
        "detail": detail,
        "explanation": "The action failed because the agent lacks the permission it needs.",
        "risk": "Review what the action would do before granting access.",
        "fix": "Grant the needed access, or open a focused session to resolve it.",
    }


def _resolve(path: str, workdir: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else Path(workdir) / p


# Paths the file tools must keep inside the app container even when host
# access exists — the app's own data and volatile in-container trees.
_APP_ROOTS = ("/data", "/opt/helmsman", "/tmp", "/proc", "/sys", "/dev", "/run")


def _map_host_path(path: str, workdir: str) -> str | None:
    """The real host path a file tool should write, or None for the app fs.

    The host filesystem is mounted read-only at /host, so host writes go
    through the hostrun helper. Accepts both real host paths (/srv/…) and
    /host-prefixed ones; prefers the host view whenever the path exists there,
    since that is what "a file on the server" means to the user.
    """
    p = os.path.normpath(str(_resolve(path, workdir)))
    if p == hostrun.HOST or p.startswith(hostrun.HOST + "/"):
        return hostrun.to_host_path(p) if hostrun.available() else None
    if not hostrun.available():
        return None
    if any(p == r or p.startswith(r + "/") for r in _APP_ROOTS):
        return None
    if os.path.exists(hostrun.HOST + p) or os.path.isdir(hostrun.HOST + os.path.dirname(p)):
        return p
    return None


# ------------------------------------------------- PocketADM's own secrets
# The admin password hash, the token-signing key, the settings file (AI keys,
# the 2FA secret, the SSO client secret) and the coding CLIs' logins. The agent
# has no reason to read any of them, and they are exactly what a model steered
# by something it read would go for.
_PROTECTED_NAMES = ("secret.key", "admin.pw", "login_attempts.json", ".credentials.json")
_DATA_SECRETS = {"settings.json", "secret.key", "admin.pw", "login_attempts.json"}
PROTECTED_REFUSAL = ("Error: this file holds PocketADM's own credentials (or a coding "
                     "CLI's login) and is not readable by the agent.")


def is_protected_path(path) -> bool:
    try:
        p = Path(os.path.realpath(str(path)))
    except (OSError, ValueError):
        return False
    if p.name == ".credentials.json" or (p.name == "auth.json" and p.parent.name == ".codex") \
            or (p.name == ".env" and p.parent.name == ".vibe"):
        return True
    # settings.json.bak, settings.json.damaged-…, .settings.json.ab12.tmp hold the same keys
    if p.name not in _DATA_SECRETS and not re.match(
            r"^\.?(settings\.json|secret\.key|admin\.pw|sessions\.json|app-backups\.json)\b", p.name):
        return False
    data = Path(os.path.realpath(str(config.DATA_DIR)))
    if p.parent == data:
        return True
    # the same directory seen from the host side (/host/var/lib/docker/volumes/…)
    return (p.parent / "secret.key").exists() and (p.parent / "admin.pw").exists()


def _read_path(path: str, workdir: str) -> Path:
    """Where to read a file/dir from inside the app container: host paths are
    served through the read-only /host mount, everything else as-is."""
    host = _map_host_path(path, workdir)
    if host is not None:
        return Path(hostrun.HOST + host)
    return _resolve(path, workdir)


# ------------------------------------------------- file-edit diffs (for the UI)
# So the user can *see* what the agent changed — how many lines added/removed and
# a colored patch — not just "wrote N bytes". Computed around the actual write.

FILE_WRITE_TOOLS = {"write_file", "edit_file"}
_DIFF_MAX_LINES = 500


def capture_before(name: str, args: dict, workdir: str) -> str | None:
    """Snapshot a file's current text right before a write/edit tool runs.
    Returns "" for a not-yet-existing file, None when the tool isn't a writer."""
    if name not in FILE_WRITE_TOOLS:
        return None
    try:
        return _read_path(args.get("path", ""), workdir).read_text(errors="replace")
    except (OSError, KeyError):
        return ""


def build_file_diff(name: str, args: dict, workdir: str, before: str | None) -> dict | None:
    """After the write happened, produce {path, added, removed, patch, truncated}
    for the UI. Cheap and best-effort — never raises into the tool flow."""
    if before is None or name not in FILE_WRITE_TOOLS:
        return None
    try:
        after = _read_path(args.get("path", ""), workdir).read_text(errors="replace")
    except OSError:
        return None
    if after == before:
        return None
    b_lines, a_lines = before.splitlines(), after.splitlines()
    added = removed = 0
    patch: list[str] = []
    for line in difflib.unified_diff(b_lines, a_lines, lineterm="", n=2):
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
        if len(patch) < _DIFF_MAX_LINES:
            patch.append(line)
    return {
        "path": args.get("path", ""),
        "added": added, "removed": removed,
        "patch": "\n".join(patch),
        "truncated": len(patch) >= _DIFF_MAX_LINES,
    }


def _both_ends(text: str) -> str:
    """Command output that is too long: how it began and how it ended. The error
    that made a build fail is in its last lines, not in its first."""
    if len(text) <= MAX_TOOL_OUTPUT:
        return text
    head, tail = MAX_TOOL_OUTPUT // 3, MAX_TOOL_OUTPUT * 2 // 3
    return f"{text[:head]}\n… [{len(text) - head - tail} characters left out] …\n{text[-tail:]}"


def _truncate(text: str) -> str:
    if len(text) > MAX_TOOL_OUTPUT:
        return text[:MAX_TOOL_OUTPUT] + f"\n… [truncated, {len(text)} chars total]"
    return text


# ------------------------------------------------------------- providers
# Internal message format:
#   {"role":"user"|"assistant","content":str,"tool_calls":[{"id","name","args"}]?,
#    "thinking_blocks":[{"thinking","signature"}]?}
#   {"role":"tool","tool_call_id":str,"content":str}
# Adapters yield: ("text", delta) | ("thinking", delta) | ("thinking_block", {...})
#                 | ("tool_call", {...}) | ("usage", {...}) | ("stop", reason)

THINKING_TIERS = ("off", "low", "medium", "high")
# Anthropic extended thinking: tier -> budget_tokens (max_tokens must exceed it)
_ANTHROPIC_BUDGETS = {"low": 2048, "medium": 8000, "high": 16000}


def normalize_thinking(value) -> str:
    """Accept the new tier strings and the legacy on/off boolean."""
    if isinstance(value, str) and value in THINKING_TIERS:
        return value
    return "medium" if value is True else "off"


def _cfg_for(provider: str, model: str) -> dict:
    if provider == "ollama":
        base = localai.openai_base_sync()
        if not base:
            raise RuntimeError("No local model is running. Set one up under More → Local AI.")
        return {"provider": "ollama", "api_key": "ollama",
                "model": model or "", "base_url": base}
    key = config.get_key(provider)
    if not key:
        raise RuntimeError(f"No API key configured for {provider}. Add one under Settings → AI.")
    return {"provider": provider, "api_key": key,
            "model": model or config.DEFAULT_MODELS.get(provider, ""),
            "base_url": config.get_base_url(provider)}


def _filter_tools(tool_names: list) -> list[dict]:
    """The built-in tools named in `tool_names`, plus any tool given as a full
    spec ({"name", "description", "parameters"}) — the watch adds its own
    decision tools that way."""
    names = {n for n in tool_names if isinstance(n, str)}
    return [t for t in TOOLS if t["name"] in names] + [t for t in tool_names if isinstance(t, dict)]


def has_images(messages: list) -> bool:
    return any(m.get("role") == "user" and m.get("images") for m in messages)


def _image_note(paths: list[str]) -> str:
    return ("\n\n[Attached picture" + ("s" if len(paths) > 1 else "") + ": " + ", ".join(paths)
            + " — this model cannot see it; open it with your tools or ask the user what it shows.]")


def _pictures(m: dict, vision: bool) -> tuple[list[tuple[str, str]], str]:
    """A user message's pictures as (media type, base64) for models that see
    images, else a note naming where they are."""
    paths = m.get("images") or []
    if not paths:
        return [], ""
    if not vision:
        return [], _image_note(paths)
    import base64
    out, missing = [], []
    for path in paths[:4]:
        loaded = uploads.load_image(path)
        if loaded:
            out.append((loaded[0], base64.b64encode(loaded[1]).decode()))
        else:
            missing.append(path)
    return out, (_image_note(missing) if missing else "")


async def stream_anthropic(cfg: dict, messages: list, sysprompt: str,
                           tool_names: list[str], thinking: str = "off", vision: bool = True):
    tools = [{"name": t["name"], "description": t["description"],
              "input_schema": t["parameters"]} for t in _filter_tools(tool_names)]
    api_messages = []
    for m in messages:
        if m["role"] == "user":
            pictures, note = _pictures(m, vision)
            if pictures:
                api_messages.append({"role": "user", "content": [
                    *({"type": "image", "source": {"type": "base64", "media_type": media,
                                                    "data": data}} for media, data in pictures),
                    {"type": "text", "text": m["content"] + note}]})
            else:
                api_messages.append({"role": "user", "content": m["content"] + note})
        elif m["role"] == "assistant":
            blocks = []
            for tb in m.get("thinking_blocks", []):
                blocks.append({"type": "thinking", "thinking": tb["thinking"],
                               "signature": tb["signature"]})
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for tc in m.get("tool_calls", []):
                blocks.append({"type": "tool_use", "id": tc["id"],
                               "name": tc["name"], "input": tc["args"]})
            if blocks:
                api_messages.append({"role": "assistant", "content": blocks})
        elif m["role"] == "tool":
            api_messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": m["tool_call_id"],
                 "content": m["content"]}]})
    thinking = normalize_thinking(thinking)
    budget = _ANTHROPIC_BUDGETS.get(thinking, 0)
    merged = _merge_consecutive(api_messages)
    # Prompt caching: static prefix (tools+system) plus a moving breakpoint on
    # the last message. Each agent iteration then re-reads the whole history
    # from cache (~10% of the token price) instead of at full price.
    _mark_cache(merged)
    body = {
        "model": cfg["model"], "max_tokens": budget + 8192 if budget else 4096,
        "system": [{"type": "text", "text": sysprompt,
                    "cache_control": {"type": "ephemeral"}}],
        "messages": merged, "stream": True,
    }
    if budget:
        body["thinking"] = {"type": "enabled", "budget_tokens": budget}
    if tools:
        tools[-1]["cache_control"] = {"type": "ephemeral"}
        body["tools"] = tools
    headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01"}
    url = (cfg["base_url"] or "https://api.anthropic.com") + "/v1/messages"

    async with httpx.AsyncClient(timeout=300) as client:
        async with client.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                raise RuntimeError(f"API error {resp.status_code}: {(await resp.aread()).decode()[:500]}")
            current_tool, tool_json, stop = None, "", "end"
            think_text, think_sig, in_thinking = "", "", False
            usage = {"input": 0, "output": 0}
            async for line in resp.aiter_lines():
                if not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                t = ev.get("type")
                if t == "message_start":
                    u = ev["message"].get("usage", {})
                    usage["input"] = u.get("input_tokens", 0)
                    usage["cache_read"] = u.get("cache_read_input_tokens", 0)
                    usage["cache_write"] = u.get("cache_creation_input_tokens", 0)
                elif t == "content_block_start":
                    btype = ev["content_block"]["type"]
                    if btype == "tool_use":
                        current_tool = {"id": ev["content_block"]["id"],
                                        "name": ev["content_block"]["name"]}
                        tool_json = ""
                    elif btype == "thinking":
                        in_thinking, think_text, think_sig = True, "", ""
                elif t == "content_block_delta":
                    d = ev["delta"]
                    if d.get("type") == "text_delta":
                        yield ("text", d["text"])
                    elif d.get("type") == "input_json_delta":
                        tool_json += d["partial_json"]
                    elif d.get("type") == "thinking_delta":
                        think_text += d.get("thinking", "")
                        yield ("thinking", d.get("thinking", ""))
                    elif d.get("type") == "signature_delta":
                        think_sig += d.get("signature", "")
                elif t == "content_block_stop":
                    if current_tool:
                        current_tool["args"] = json.loads(tool_json or "{}")
                        yield ("tool_call", current_tool)
                        current_tool = None
                    elif in_thinking:
                        yield ("thinking_block", {"thinking": think_text, "signature": think_sig})
                        in_thinking = False
                elif t == "message_delta":
                    stop = ev["delta"].get("stop_reason") or stop
                    usage["output"] = ev.get("usage", {}).get("output_tokens", usage["output"])
            yield ("usage", usage)
            yield ("stop", stop)


def _mark_cache(msgs: list) -> None:
    """Set the moving cache breakpoint on the last content block of the last
    message (list is already in Anthropic block format)."""
    for m in reversed(msgs):
        content = m.get("content")
        if isinstance(content, str):
            if not content.strip():
                continue
            m["content"] = [{"type": "text", "text": content,
                             "cache_control": {"type": "ephemeral"}}]
            return
        if isinstance(content, list) and content:
            blk = dict(content[-1])
            if blk.get("type") == "text" and not (blk.get("text") or "").strip():
                continue
            blk["cache_control"] = {"type": "ephemeral"}
            content[-1] = blk
            return


def _merge_consecutive(msgs: list) -> list:
    """Anthropic requires alternating roles; merge consecutive same-role messages."""
    out: list = []
    for m in msgs:
        if out and out[-1]["role"] == m["role"]:
            a, b = out[-1]["content"], m["content"]
            if isinstance(a, str):
                a = [{"type": "text", "text": a}]
            if isinstance(b, str):
                b = [{"type": "text", "text": b}]
            out[-1]["content"] = a + b
        else:
            out.append(dict(m))
    return out


_OPENAI_COMPAT_BASES = {
    "openrouter": "https://openrouter.ai/api/v1",
    "mistral": "https://api.mistral.ai/v1",
}


def _openai_base(cfg: dict) -> str:
    if cfg["provider"] == "ollama":
        return cfg["base_url"]     # already the …:11434/v1 endpoint
    return cfg["base_url"] or _OPENAI_COMPAT_BASES.get(cfg["provider"], "https://api.openai.com/v1")


def _openai_reasoning_model(model: str) -> bool:
    """OpenAI models that accept the reasoning_effort parameter."""
    base = model.lower().split("/")[-1]
    return bool(re.match(r"(o\d|gpt-5)", base))


async def stream_openai(cfg: dict, messages: list, sysprompt: str,
                        tool_names: list[str], thinking: str = "off", vision: bool = True):
    tools = [{"type": "function", "function": {
        "name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
        for t in _filter_tools(tool_names)]
    api_messages = [{"role": "system", "content": sysprompt}]
    for m in messages:
        if m["role"] == "assistant":
            entry: dict = {"role": "assistant", "content": m.get("content") or None}
            if m.get("tool_calls"):
                entry["tool_calls"] = [{"id": tc["id"], "type": "function", "function": {
                    "name": tc["name"], "arguments": json.dumps(tc["args"])}}
                    for tc in m["tool_calls"]]
            api_messages.append(entry)
        elif m["role"] == "tool":
            api_messages.append({"role": "tool", "tool_call_id": m["tool_call_id"],
                                 "content": m["content"]})
        else:
            pictures, note = _pictures(m, vision)
            if pictures:
                api_messages.append({"role": "user", "content": [
                    {"type": "text", "text": m["content"] + note},
                    *({"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}}
                      for media, data in pictures)]})
            else:
                api_messages.append({"role": "user", "content": m["content"] + note})
    # Anthropic models routed through OpenRouter honour explicit cache_control
    # breakpoints (other providers there cache automatically).
    if cfg["provider"] == "openrouter" and "claude" in cfg["model"].lower():
        api_messages[0] = {"role": "system", "content": [
            {"type": "text", "text": sysprompt, "cache_control": {"type": "ephemeral"}}]}
        for m in reversed(api_messages[1:]):
            c = m.get("content")
            if isinstance(c, str) and c.strip():
                m["content"] = [{"type": "text", "text": c,
                                 "cache_control": {"type": "ephemeral"}}]
                break
    body = {"model": cfg["model"], "messages": api_messages, "stream": True,
            "stream_options": {"include_usage": True}}
    thinking = normalize_thinking(thinking)
    if thinking != "off":
        if cfg["provider"] == "openrouter":
            # OpenRouter normalizes reasoning effort across providers/models
            body["reasoning"] = {"effort": thinking}
        elif cfg["provider"] == "openai" and _openai_reasoning_model(cfg["model"]):
            body["reasoning_effort"] = thinking
        # ollama/local: no portable reasoning control — run without
    if tools:
        body["tools"] = tools
    headers = {"Authorization": f"Bearer {cfg['api_key']}"}

    async with httpx.AsyncClient(timeout=300) as client:
        async with client.stream("POST", _openai_base(cfg) + "/chat/completions",
                                 json=body, headers=headers) as resp:
            if resp.status_code >= 400:
                raise RuntimeError(f"API error {resp.status_code}: {(await resp.aread()).decode()[:500]}")
            tool_calls: dict[int, dict] = {}
            stop = "stop"
            usage = {"input": 0, "output": 0}
            async for line in resp.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                ev = json.loads(line[6:])
                if ev.get("usage"):
                    cached = (ev["usage"].get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
                    # prompt_tokens includes the cached ones; like Anthropic's
                    # usage, "input" is only what was not read from the cache, so
                    # estimate_cost does not price the cached part twice
                    usage["input"] = max(0, ev["usage"].get("prompt_tokens", 0) - cached)
                    usage["output"] = ev["usage"].get("completion_tokens", 0)
                    if cached:
                        usage["cache_read"] = cached
                if not ev.get("choices"):
                    continue
                choice = ev["choices"][0]
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning") or delta.get("reasoning_content")
                if reasoning:
                    yield ("thinking", reasoning)
                content = delta.get("content")
                if isinstance(content, list):
                    # Mistral's reasoning models (Magistral, GLM on Mistral's API)
                    # stream typed chunks: {"type": "thinking", "thinking": [...]}
                    # and {"type": "text", "text": …}
                    for chunk in content:
                        if not isinstance(chunk, dict):
                            continue
                        if chunk.get("type") == "text" and chunk.get("text"):
                            yield ("text", chunk["text"])
                        elif chunk.get("type") == "thinking":
                            for sub in chunk.get("thinking") or []:
                                if isinstance(sub, dict) and sub.get("text"):
                                    yield ("thinking", sub["text"])
                elif content:
                    yield ("text", content)
                for tc in delta.get("tool_calls") or []:
                    slot = tool_calls.setdefault(tc["index"], {"id": "", "name": "", "args_raw": ""})
                    fn = tc.get("function") or {}
                    slot["id"] = tc.get("id") or slot["id"]
                    slot["name"] = fn.get("name") or slot["name"]
                    slot["args_raw"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    stop = choice["finish_reason"]
            for slot in tool_calls.values():
                try:
                    args = json.loads(slot["args_raw"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                yield ("tool_call", {"id": slot["id"], "name": slot["name"], "args": args})
            yield ("usage", usage)
            yield ("stop", "tool_use" if tool_calls else stop)


def get_stream(cfg: dict, messages: list, sysprompt: str, tool_names: list[str],
               thinking: str = "off", vision: bool = True):
    if cfg["provider"] == "anthropic":
        return stream_anthropic(cfg, messages, sysprompt, tool_names, thinking, vision)
    return stream_openai(cfg, messages, sysprompt, tool_names, thinking, vision)


# ------------------------------------------------------------ model list

CURATED = {
    "anthropic": ["claude-sonnet-5", "claude-opus-4-8", "claude-haiku-4-5-20251001"],
    "openai": ["gpt-5.2", "gpt-5.2-mini", "gpt-5-mini"],
    "openrouter": ["anthropic/claude-sonnet-4.5", "anthropic/claude-haiku-4.5",
                   "openai/gpt-5.2", "google/gemini-3.1-pro-preview",
                   "google/gemini-3-flash", "deepseek/deepseek-chat-v3.1",
                   "mistralai/mistral-large-2512", "qwen/qwen3-coder"],
    "mistral": ["mistral-medium-latest", "mistral-large-latest", "mistral-small-latest",
                "codestral-latest", "ministral-8b-latest"],
}
_model_cache: dict = {"time": 0, "result": None}


async def list_models() -> list[dict]:
    """Available models per configured provider (live where possible)."""
    if _model_cache["result"] and time.time() - _model_cache["time"] < 3600:
        return _model_cache["result"]
    out: list[dict] = []
    async with httpx.AsyncClient(timeout=15) as client:
        for provider in config.configured_providers():
            key = config.get_key(provider)
            models: list[dict] = []
            try:
                if provider == "anthropic":
                    r = await client.get(
                        (config.get_base_url(provider) or "https://api.anthropic.com") + "/v1/models",
                        headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
                    if r.status_code == 200:
                        live = [{"id": m["id"], "name": m.get("display_name", m["id"])}
                                for m in r.json().get("data", [])]
                        # The account can have 20+ models (every dated snapshot plus
                        # legacy claude-2/3 lines); Anthropic returns newest-first, so
                        # a hard cutoff was silently dropping curated picks like Haiku
                        # off the end. Pin the curated set to the front (in live-data
                        # order if present there, so display names stay accurate).
                        by_id = {m["id"]: m for m in live}
                        curated = [by_id.pop(mid) for mid in CURATED["anthropic"] if mid in by_id]
                        models = (curated + list(by_id.values()))[:40]
                elif provider == "mistral":
                    # one row per model that chats and calls tools (GLM and
                    # Devstral included), named the way people know them
                    from . import mistral_models
                    models = [{"id": m["id"], "name": m["name"], "tools": True,
                               "hint": m["hint"]}
                              for m in await mistral_models.fetch(key)][:30]
                elif provider == "openrouter":
                    r = await client.get("https://openrouter.ai/api/v1/models")
                    if r.status_code == 200:
                        allow = ("anthropic/", "openai/", "google/", "deepseek/",
                                 "mistralai/", "qwen/", "meta-llama/", "x-ai/")
                        # Routers OpenRouter operates itself. "openrouter/free"
                        # is the free model router: costs nothing AND supports
                        # tool calls, so Agent/Auto actually work on it — which
                        # is the only reason it is worth offering.
                        routers = ("openrouter/free", "openrouter/auto")
                        paid: list[dict] = []
                        freebies: list[dict] = []
                        for m in r.json().get("data", []):
                            mid = m["id"]
                            if mid not in routers and not mid.startswith(allow):
                                continue
                            tools = "tools" in (m.get("supported_parameters") or [])
                            is_free = ":free" in mid or mid == "openrouter/free"
                            # a free model that can't call tools is a dead end
                            # for this app: no run_command, no edit_file, no agent
                            if is_free and not tools:
                                continue
                            pr = m.get("pricing", {})
                            try:
                                p_in = float(pr.get("prompt", 0))
                                p_out = float(pr.get("completion", 0))
                                # routers price dynamically and report -1; recording
                                # that would bill the usage log negative money
                                if p_in >= 0 and p_out >= 0:
                                    _openrouter_pricing[mid] = (p_in * 1e6, p_out * 1e6)
                            except (TypeError, ValueError):
                                pass
                            (freebies if is_free else paid).append({
                                "id": mid, "name": m.get("name", mid),
                                "free": is_free, "tools": tools,
                            })
                        # free router first, then the rest of the free tier
                        freebies.sort(key=lambda e: (e["id"] != "openrouter/free", e["id"]))
                        models = freebies[:20] + paid[:60]
            except Exception:
                models = []
            if not models:
                models = [{"id": m, "name": m} for m in CURATED.get(provider, [])]
            out.append({"provider": provider, "models": models})
    try:
        if await localai.available():
            local = await localai.model_options()
            out.append({"provider": "ollama", "models": local, "local": True})
    except Exception:
        pass
    _model_cache.update(time=time.time(), result=out)
    return out


# The live agent loop (multi-device streaming, reconnect, steering) lives in
# sessions.py; it uses the engine helpers above (get_stream, execute_tool,
# system_prompt, allowed_tools, estimate_cost, _persist_usage, _cfg_for …).


# ------------------------------------------------------------ usage log

_USAGE_FILE = config.DATA_DIR / "usage.json"


def _blank_slot() -> dict:
    return {"input": 0, "output": 0, "cost": 0.0, "requests": 0}


def _persist_usage(cfg: dict, usage: dict, cost: float | None) -> None:
    try:
        data = json.loads(_USAGE_FILE.read_text()) if _USAGE_FILE.exists() else {}
        day = time.strftime("%Y-%m-%d")
        slot = data.setdefault(day, _blank_slot())
        slot["input"] += usage["input"]
        slot["output"] += usage["output"]
        slot["requests"] += 1
        if cost:
            slot["cost"] = round(slot["cost"] + cost, 6)
        # per-model breakdown for the usage view
        mkey = f"{cfg['provider']}/{cfg['model']}"
        models = slot.setdefault("models", {})
        m = models.setdefault(mkey, _blank_slot())
        m["input"] += usage["input"]
        m["output"] += usage["output"]
        m["requests"] += 1
        if cost:
            m["cost"] = round(m["cost"] + cost, 6)
        # keep last 90 days
        for old in sorted(data)[:-90]:
            del data[old]
        store.write_json(_USAGE_FILE, data, indent=1)
    except Exception:
        pass


def _load_usage() -> dict:
    try:
        return json.loads(_USAGE_FILE.read_text()) if _USAGE_FILE.exists() else {}
    except Exception:
        return {}


def _add(dst: dict, src: dict) -> None:
    for k in ("input", "output", "cost", "requests"):
        dst[k] = round(dst.get(k, 0) + src.get(k, 0), 6) if k == "cost" \
            else dst.get(k, 0) + src.get(k, 0)


def usage_summary() -> dict:
    data = _load_usage()
    today = time.strftime("%Y-%m-%d")
    month = today[:7]
    month_slot = _blank_slot()
    for day, slot in data.items():
        if day.startswith(month):
            _add(month_slot, slot)
    return {"today": data.get(today, _blank_slot()), "month": month_slot}


def usage_series(days: int = 30) -> dict:
    """Daily series + per-model breakdown for the last `days` days (for charts)."""
    days = max(1, min(days, 90))
    data = _load_usage()
    series, total, models = [], _blank_slot(), {}
    now = time.time()
    for i in range(days - 1, -1, -1):
        date = time.strftime("%Y-%m-%d", time.localtime(now - i * 86400))
        slot = data.get(date, {})
        series.append({"date": date,
                       "input": slot.get("input", 0), "output": slot.get("output", 0),
                       "cost": round(slot.get("cost", 0.0), 6),
                       "requests": slot.get("requests", 0)})
        _add(total, slot)
        for mkey, m in (slot.get("models") or {}).items():
            _add(models.setdefault(mkey, _blank_slot()), m)
    model_list = [{"model": k, **v} for k, v in models.items()]
    model_list.sort(key=lambda m: (m["cost"], m["input"] + m["output"]), reverse=True)
    summ = usage_summary()
    return {"days": series, "models": model_list, "total": total,
            "range_days": days, "today": summ["today"], "month": summ["month"],
            "priced": any(m["cost"] for m in model_list) or total["cost"] > 0}


_PROVIDER_LABELS = {"anthropic": "Claude API", "openai": "OpenAI API", "mistral": "Mistral API",
                    "openrouter": "OpenRouter", "ollama": "Local model"}


def answered_by(provider: str, model: str) -> str:
    """Who wrote an answer, for the line under it: "Mistral Vibe · GLM 5.3",
    "OpenRouter · free router", "Mistral API · Mistral Medium 3.5"."""
    from . import engines, mistral_models
    model = model or ""
    if provider in engines.ENGINES:
        label = engines.ENGINES[provider]["label"]
        if not model or model == "default":
            return label
        if provider == "mistral-vibe":
            via_key = model.startswith("key:")
            name = mistral_models.display_name(model[4:] if via_key else model)
            return f"{label} · {name}" + (" (API key)" if via_key else "")
        return f"{label} · {model.capitalize()}"
    label = _PROVIDER_LABELS.get(provider, provider)
    if model == "openrouter/free":
        name = "free router"
    elif provider == "mistral":
        name = mistral_models.display_name(model)
    else:
        name = model.split("/")[-1]
    return f"{label} · {name}" if name else label


def _route(feature: str) -> dict:
    route = config.get_ai_route(feature) if feature else config.get_ai_default()
    if not route.get("provider"):
        raise RuntimeError("No AI is connected yet. Connect an account under More → AI accounts.")
    return route


async def one_shot(prompt: str, system: str = "", feature: str = "insights") -> str:
    """Single completion without tools (the explainers: containers, updates,
    health). Runs on the model chosen for `feature` — an API provider, a local
    model, or a subscription through its coding CLI."""
    from . import engines
    route = _route(feature)
    if route["provider"] in engines.ENGINES:
        result = await engines.run_headless(
            route["provider"], (system + "\n\n" if system else "") + prompt,
            model=route.get("model", ""), mode="chat", timeout=300)
        return result["text"]
    cfg = _cfg_for(route["provider"], route["model"])
    if cfg["provider"] == "anthropic":
        url = (cfg["base_url"] or "https://api.anthropic.com") + "/v1/messages"
        body = {"model": cfg["model"], "max_tokens": 2000,
                "messages": [{"role": "user", "content": prompt}]}
        if system:
            body["system"] = system
        headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01"}
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(url, json=body, headers=headers)
            r.raise_for_status()
            return "".join(b.get("text", "") for b in r.json()["content"])
    msgs = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}]
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(_openai_base(cfg) + "/chat/completions",
                              json={"model": cfg["model"], "messages": msgs},
                              headers={"Authorization": f"Bearer {cfg['api_key']}"})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


async def one_shot_stream(prompt: str, system: str = "", feature: str = "insights"):
    """Streaming, tool-less completion — yields text deltas so callers (e.g. the
    "What is this?" explainer) can show the answer appearing live instead of a
    silent spinner. Falls back to a single yield if the provider can't stream."""
    from . import engines
    route = _route(feature)
    if route["provider"] in engines.ENGINES:
        yield await one_shot(prompt, system, feature)
        return
    cfg = _cfg_for(route["provider"], route["model"])
    if cfg["provider"] == "anthropic":
        url = (cfg["base_url"] or "https://api.anthropic.com") + "/v1/messages"
        body = {"model": cfg["model"], "max_tokens": 2000, "stream": True,
                "messages": [{"role": "user", "content": prompt}]}
        if system:
            body["system"] = system
        headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01"}
        async with httpx.AsyncClient(timeout=120) as client:
            async with client.stream("POST", url, json=body, headers=headers) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"API error {resp.status_code}: "
                                       f"{(await resp.aread()).decode()[:300]}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        ev = json.loads(line[6:])
                    except ValueError:
                        continue
                    if ev.get("type") == "content_block_delta":
                        piece = ev.get("delta", {}).get("text", "")
                        if piece:
                            yield piece
        return
    msgs = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}]
    async with httpx.AsyncClient(timeout=120) as client:
        async with client.stream("POST", _openai_base(cfg) + "/chat/completions",
                                 json={"model": cfg["model"], "messages": msgs, "stream": True},
                                 headers={"Authorization": f"Bearer {cfg['api_key']}"}) as resp:
            if resp.status_code >= 400:
                raise RuntimeError(f"API error {resp.status_code}: "
                                   f"{(await resp.aread()).decode()[:300]}")
            async for line in resp.aiter_lines():
                if not line.startswith("data: ") or line[6:].strip() == "[DONE]":
                    continue
                try:
                    ev = json.loads(line[6:])
                except ValueError:
                    continue
                piece = (ev.get("choices") or [{}])[0].get("delta", {}).get("content", "")
                if piece:
                    yield piece
