// Copyright 2026 Synapse Malta (Liam Debono)
// SPDX-License-Identifier: Apache-2.0
// Project Memory for OpenClaw.
//
// Turns OpenClaw's plugin hook calls into Project Memory hook events and hands each one to Project Memory
// Setup's hook dispatcher (hook.py --host openclaw), which runs the project's own engine. What goes to the
// dispatcher is identity and numbers only: the chat's session id, the workspace folder, the run id, tool names
// and ids, sizes and token counts. Message text and tool results are never put in an event, written anywhere or
// forwarded.
//
// - A new message from the person (the first before_prompt_build of a run with trigger "user") is recorded as
//   a UserPromptSubmit; Project Memory's answer goes back to the model as prependContext.
// - Each tool call of that turn is counted (PostToolUse), so Project Memory can tell when work has gone on long
//   without a checkpoint.
// - At the end of a turn (before_agent_finalize) a Stop event carries how full the chat is; a checkpoint
//   request in the answer becomes one revise pass, so the agent saves the checkpoint before it finishes.
// - Compaction (before_compaction / after_compaction) is reported; OpenClaw gives plugins no veto there.
// - A chat is the OpenClaw session plus its lifecycle revision: /new and /reset keep the session id but give
//   the session a new revision, so they start a new chat, as a cleared chat does in other apps.
//
// It fails open: any problem, a slow dispatcher (12 s, inside OpenClaw's 15 s hook budget) or an unexpected
// answer returns nothing and OpenClaw carries on. No dependencies, no network, no build step.

import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import { isAbsolute, join } from "node:path";

export const PLUGIN_VERSION = "7.7.0";
export const SOURCE = "project-memory-openclaw";
export const LAUNCHER = join("bin", "project-memory-openclaw.json");
export const WAIT_MS = 12000;
export const MAX_REPLY_BYTES = 65536;
export const MAX_CONTEXT_CHARS = 12000;
export const MAX_REMEMBERED = 256;
export const RETRY_KEY = "project-memory-checkpoint";
export const RETRY_INSTRUCTION =
  "This revision is a Project Memory checkpoint request: make the memory calls it names, then give your final answer again.";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const RUN = /^[A-Za-z0-9][A-Za-z0-9_.:@/+-]{0,127}$/;

function text(value, maximum) {
  return typeof value === "string" && value.length > 0 && value.length <= maximum ? value : null;
}

function count(value) {
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function remember(map, key, value) {
  // Bounded memory: the oldest entries go first.
  if (map.has(key)) map.delete(key);
  map.set(key, value);
  while (map.size > MAX_REMEMBERED) map.delete(map.keys().next().value);
  return value;
}

export function chatSession(sessionId, revision) {
  // The engine's chat key is "openclaw:" + this. Before the session's first reset its lifecycle revision is null.
  const id = text(sessionId, 64);
  if (!id || !UUID.test(id)) return null;
  const rev = text(revision, 64);
  return rev && UUID.test(rev) ? id + "." + rev.toLowerCase() : id;
}

export function eligibleTurn(ctx) {
  // Only the person's own turns: OpenClaw's run trigger "user", and no provenance other than external_user
  // (inter-session deliveries and OpenClaw's own system prompts carry theirs). A heartbeat, cron or memory run
  // has another trigger and is never recorded as the person's message.
  if (!ctx || ctx.trigger !== "user") return false;
  const kind = ctx.inputProvenance && ctx.inputProvenance.kind;
  if (kind !== undefined && kind !== "external_user") return false;
  return Boolean(
    chatSession(ctx.sessionId, null) &&
      text(ctx.workspaceDir, 4096) &&
      isAbsolute(ctx.workspaceDir) &&
      text(ctx.runId, 128) &&
      RUN.test(ctx.runId),
  );
}

// Importance cues, the same rules as Project Memory's engine (memory_v65_priority.cue): a message the person marks
// important, a decision, a change of plan or a milestone gets its own checkpoint. The message is read here, inside
// OpenClaw, and only one closed code leaves the plugin (never a phrase, offset, length or hash).
const CUE_SCAN = 8000;
const CUE_FENCE = /```[\s\S]*?(```|$)/g;
const CUE_QUOTE = /^[ \t]*>.*$/gm;
const CUE_NEGATED = /\b(not|isn'?t|aren'?t|wasn'?t|never|hardly|un)\s*(that\s+|very\s+|really\s+)?(important|crucial|critical)\b/gi;
const CUE_SENTENCES = /(?<=[.!?])\s+|\n+/;
const CUE_PATTERNS = [
  [
    "explicit",
    new RegExp(
      "\\b(this|that)(\\s+is|'s)\\s+(really\\s+|very\\s+|super\\s+|extremely\\s+)?(important|crucial)\\b" +
        "|\\b(this|that|it)(\\s+is|'s)\\s+(really\\s+|very\\s+|super\\s+|extremely\\s+)?(important|crucial|critical)\\s*([.!:]|$)" +
        "|\\bimportant\\s*[:!]|\\b(don'?t|do\\s+not)\\s+forget\\s+(this|that)\\b|\\bremember\\s+this\\b" +
        "|\\b(remember|keep\\s+in\\s+mind)\\s+that\\s*([.!:]|$)|\\bkeep\\s+(this|that)\\s+in\\s+mind\\b|\\bmake\\s+a\\s+note\\s+of\\s+(this|that)\\b" +
        "|\\bfor\\s+the\\s+record\\b|#important\\b|\\bcheckpoint\\s+(this|now)\\b|\\bsave\\s+(your|this|the)\\s+progress\\b",
      "i",
    ),
  ],
  [
    "decision",
    new RegExp(
      "\\b(we|i)(\\s+have|'ve)?\\s+(decided|agreed|settled\\s+on|chosen)\\b(?!\\s+to\\s+(ask|check|wait|see|try|look|test|think)\\b)" +
        "|\\b(final\\s+)?decision\\s*[:\\-]|\\blet'?s\\s+go\\s+with\\b|\\bwe('ll|\\s+will)\\s+go\\s+with\\b|\\bgo\\s+with\\s+option\\b",
      "i",
    ),
  ],
  [
    "steer",
    new RegExp("\\b(from\\s+now\\s+on|from\\s+here\\s+on|change\\s+of\\s+plans?)\\b|^\\s*scratch\\s+that\\s*[,.;:!]|\\bnew\\s+plan\\s*:", "i"),
  ],
  [
    "milestone",
    new RegExp(
      "\\bmilestone\\s*(:|reached\\b|done\\b|hit\\b|complete\\b)|\\b(phase|stage|part|step)\\s+\\w+\\s+(is\\s+)?(now\\s+)?(done|complete|completed|finished)\\b" +
        "|\\bwe(\\s+have|'ve)\\s+(just\\s+|now\\s+)?(shipped|released|launched|deployed)\\b|\\bwe\\s+(just\\s+)?shipped\\b" +
        "|\\b(it|this)(\\s+is|'s|\\s+has\\s+been)\\s+(now\\s+)?(shipped|released|launched|live|deployed|merged)\\b" +
        "|\\bthat'?s\\s+a\\s+wrap\\b",
      "i",
    ),
  ],
];

export function cue(prompt) {
  if (typeof prompt !== "string" || !prompt) return null;
  let body = prompt.slice(0, CUE_SCAN * 2).replace(CUE_FENCE, " ").replace(CUE_QUOTE, " ").slice(0, CUE_SCAN);
  body = body.replace(CUE_NEGATED, " ");
  const sentences = body
    .split(CUE_SENTENCES)
    .map((part) => (part || "").trim())
    .filter((part) => part && !part.endsWith("?"));
  for (const [code, pattern] of CUE_PATTERNS) {
    if (sentences.some((sentence) => pattern.test(sentence))) return code;
  }
  return null;
}

export function usageOf(messages) {
  // The newest assistant message's own usage: how many tokens the chat held for that reply.
  if (!Array.isArray(messages)) return null;
  for (let index = messages.length - 1; index >= 0 && index >= messages.length - 8; index -= 1) {
    const message = messages[index];
    if (!message || message.role !== "assistant" || !message.usage || typeof message.usage !== "object") continue;
    const usage = message.usage;
    const context = usage.contextUsage && typeof usage.contextUsage === "object" ? usage.contextUsage : {};
    const total =
      count(context.totalTokens) ??
      count(usage.totalTokens) ??
      count(usage.total) ??
      [usage.input, usage.cacheRead, usage.cacheWrite, usage.output].map(count).reduce(
        (sum, part) => (sum === null || part === null ? null : sum + part),
        0,
      );
    return total === null ? null : total;
  }
  return null;
}

export function parseReply(stdout) {
  // The dispatcher prints one JSON object; only its "openclaw" part is used, and only as plain text.
  const lines = String(stdout || "").split(/\r?\n/).filter((line) => line.trim());
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    let value;
    try {
      value = JSON.parse(lines[index]);
    } catch {
      continue;
    }
    const reply = value && typeof value === "object" ? value.openclaw : null;
    if (!reply || typeof reply !== "object" || reply.format !== 1) return null;
    return {
      context: text(reply.context, MAX_CONTEXT_CHARS),
      revise: text(reply.revise, MAX_CONTEXT_CHARS),
    };
  }
  return null;
}

export function readLauncher(dataFolder, readFile = readFileSync, stat = statSync) {
  // Setup writes this small file at every Install / update: the installed release's Python and hook.py.
  // Read on every call, so an update needs no change in OpenClaw.
  const folder = text(dataFolder, 4096);
  if (!folder || !isAbsolute(folder)) return null;
  try {
    const value = JSON.parse(readFile(join(folder, LAUNCHER), "utf8"));
    if (!value || value.format !== 1) return null;
    const python = text(value.python, 4096);
    const hook = text(value.hook, 4096);
    if (!python || !hook || !isAbsolute(python) || !isAbsolute(hook)) return null;
    if (!stat(python).isFile() || !stat(hook).isFile()) return null;
    return { python, hook };
  } catch {
    return null;
  }
}

export function projectFolder(cwd, stat = statSync) {
  // A workspace with no Project Memory in it costs one file check and no process.
  try {
    return stat(join(cwd, "project_memory", "scripts", "continuity_hook.py")).isFile();
  } catch {
    return false;
  }
}

export function runDispatcher(launcher, event, cwd, deadline, spawnImpl = spawn, now = Date.now) {
  // One dispatcher run. Resolves to the parsed reply or null; never rejects.
  return new Promise((resolve) => {
    const left = deadline - now();
    if (!launcher || left < 200) {
      resolve(null);
      return;
    }
    let child;
    let settled = false;
    let size = 0;
    const chunks = [];
    const finish = (value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (value === null && child && child.exitCode === null) {
        try {
          child.kill("SIGKILL");
        } catch {
          // Already gone.
        }
      }
      resolve(value);
    };
    const timer = setTimeout(() => finish(null), left);
    try {
      child = spawnImpl(launcher.python, ["-E", "-s", launcher.hook, "--host", "openclaw"], {
        cwd,
        env: process.env,
        stdio: ["pipe", "pipe", "ignore"],
        windowsHide: true,
      });
    } catch {
      finish(null);
      return;
    }
    child.on("error", () => finish(null));
    child.stdout.on("data", (chunk) => {
      size += chunk.length;
      if (size > MAX_REPLY_BYTES) {
        finish(null);
        return;
      }
      chunks.push(chunk);
    });
    child.on("close", (code) => {
      if (code !== 0) {
        finish(null);
        return;
      }
      finish(parseReply(Buffer.concat(chunks).toString("utf8")));
    });
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify(event));
  });
}

export function createPlugin(options = {}) {
  const spawnImpl = options.spawn || spawn;
  const readFile = options.readFile || readFileSync;
  const stat = options.stat || statSync;
  const now = options.now || Date.now;
  const runs = new Map(); // runId -> {revision, captured, revised, chat, cwd}
  const sessions = new Map(); // sessionId -> {revision, start, window, source, model}

  function session(id) {
    return sessions.get(id) || remember(sessions, id, {});
  }

  function envelope(name, chat, cwd, ctx, extra) {
    const openclaw = { format: 1, source: SOURCE, plugin_version: PLUGIN_VERSION };
    if (text(ctx && ctx.agentId, 128)) openclaw.agent_id = ctx.agentId;
    if (text(ctx && ctx.runId, 128)) openclaw.run_id = ctx.runId;
    if (text(ctx && ctx.sessionKey, 1024)) {
      openclaw.session_key_sha256 = createHash("sha256").update(ctx.sessionKey).digest("hex");
    }
    return { hook_event_name: name, session_id: chat, cwd, openclaw, ...extra };
  }

  function register(api) {
    const config = (api && api.pluginConfig) || {};
    const call = (event, cwd, deadline) =>
      projectFolder(cwd, stat)
        ? runDispatcher(readLauncher(config.dataFolder, readFile, stat), event, cwd, deadline, spawnImpl, now)
        : Promise.resolve(null);

    api.on("before_model_resolve", (event, ctx) => {
      // The only hook that names the session's lifecycle revision (new after /new and /reset).
      try {
        if (!ctx || !chatSession(ctx.sessionId, null) || !text(ctx.runId, 128)) return undefined;
        const revision = text(ctx.sessionLifecycleRevision, 64);
        session(ctx.sessionId).revision = revision;
        const run = runs.get(ctx.runId) || remember(runs, ctx.runId, {});
        run.revision = revision;
      } catch {
        // Fail open.
      }
      return undefined;
    });

    api.on("session_start", (event, ctx) => {
      // No workspace here: the start is reported with the session's next message from the person.
      try {
        const id = (event && event.sessionId) || (ctx && ctx.sessionId);
        if (!chatSession(id, null)) return undefined;
        const from = event && event.resumedFrom;
        session(id).start = from ? (from === id ? "clear" : "resume") : "startup";
      } catch {
        // Fail open.
      }
      return undefined;
    });

    api.on("model_call_started", (event, ctx) => {
      // The chat's window as OpenClaw resolved it (model config, fixed contracts and runtime discovery).
      try {
        const id = (event && event.sessionId) || (ctx && ctx.sessionId);
        const budget = count(event && event.contextTokenBudget);
        if (!chatSession(id, null) || budget === null) return undefined;
        const item = session(id);
        item.window = budget;
        item.source = text(event.contextWindowSource, 64);
        item.model = text(event.model, 256);
      } catch {
        // Fail open.
      }
      return undefined;
    });

    api.on(
      "before_prompt_build",
      async (event, ctx) => {
        try {
          if (!eligibleTurn(ctx)) return undefined;
          const run = runs.get(ctx.runId) || remember(runs, ctx.runId, {});
          // OpenClaw calls this hook again inside the same run for its own re-prompts (an empty answer, a revise
          // pass): only the run's first call is the person's message.
          if (run.captured) return undefined;
          run.captured = true;
          const item = session(ctx.sessionId);
          const revision = run.revision !== undefined ? run.revision : item.revision;
          const chat = chatSession(ctx.sessionId, revision);
          run.chat = chat;
          run.cwd = ctx.workspaceDir;
          const deadline = now() + WAIT_MS;
          const parts = [];
          if (item.start) {
            const start = await call(
              envelope("SessionStart", chat, ctx.workspaceDir, ctx, { source: item.start }),
              ctx.workspaceDir,
              deadline,
            );
            item.start = null;
            if (start && start.context) parts.push(start.context);
          }
          // The message itself stays here: only its importance cue (a closed code) is sent, when it has one.
          const words = typeof event?.currentUserMessage === "string" ? event.currentUserMessage : event?.prompt;
          const marked = cue(words);
          const prompt = await call(
            envelope("UserPromptSubmit", chat, ctx.workspaceDir, ctx, {
              message_id: ctx.runId,
              ...(marked ? { priority_cue: marked } : {}),
            }),
            ctx.workspaceDir,
            deadline,
          );
          if (prompt && prompt.context) parts.push(prompt.context);
          if (!parts.length) return undefined;
          return { prependContext: parts.join("\n\n").slice(0, MAX_CONTEXT_CHARS) };
        } catch {
          return undefined;
        }
      },
      { timeoutMs: 14000 },
    );

    api.on(
      "before_agent_finalize",
      async (event, ctx) => {
        try {
          const runId = (ctx && ctx.runId) || (event && event.runId);
          const run = runs.get(runId);
          // Only runs whose message this plugin recorded, and one revise pass per run at most.
          if (!run || !run.captured || run.revised || !run.chat || !ctx || ctx.trigger !== "user") return undefined;
          const item = sessions.get(ctx.sessionId) || {};
          const usage = { used_tokens: usageOf(event && event.messages), window_tokens: item.window ?? null };
          if (item.source) usage.window_source = item.source;
          if (item.model) usage.model = item.model;
          const reply = await call(
            envelope("Stop", run.chat, run.cwd, ctx, { stop_hook_active: false, usage, event_id: "stop-" + runId }),
            run.cwd,
            now() + WAIT_MS,
          );
          if (!reply || !reply.revise) return undefined;
          run.revised = true;
          return {
            action: "revise",
            reason: reply.revise,
            retry: { instruction: RETRY_INSTRUCTION, idempotencyKey: RETRY_KEY, maxAttempts: 1 },
          };
        } catch {
          return undefined;
        }
      },
      { timeoutMs: 14000 },
    );

    api.on("after_tool_call", async (event, ctx) => {
      // Counts a tool call of the person's turn (its name, id and the size of its result, never the result).
      // OpenClaw gives this hook no way to answer, so a checkpoint request it causes waits for the turn's end.
      try {
        const runId = (ctx && ctx.runId) || (event && event.runId);
        const run = runs.get(runId);
        const name = text((event && event.toolName) || (ctx && ctx.toolName), 256);
        const id = text((event && event.toolCallId) || (ctx && ctx.toolCallId), 256);
        if (!run || !run.captured || !run.chat || !name || !id) return undefined;
        let size = 0;
        try {
          size = Buffer.byteLength(JSON.stringify(event.result === undefined ? null : event.result) || "", "utf8");
        } catch {
          size = 0;
        }
        await call(
          envelope("PostToolUse", run.chat, run.cwd, ctx, {
            tool_name: name,
            tool_call_id: id,
            tool_response_bytes: Math.min(size, 2 ** 31),
          }),
          run.cwd,
          now() + WAIT_MS,
        );
      } catch {
        // Fail open.
      }
      return undefined;
    });

    const compaction = (name) => async (event, ctx) => {
      // Reported so recovery starts at the right place; no answer is used (OpenClaw has no veto here).
      try {
        if (!ctx || !text(ctx.workspaceDir, 4096) || !isAbsolute(ctx.workspaceDir)) return undefined;
        if (!chatSession(ctx.sessionId, null)) return undefined;
        if (name === "PostCompact" && count(event && event.compactedCount) === 0) return undefined;
        const item = sessions.get(ctx.sessionId);
        if (!item) return undefined; // a session this plugin has not seen a message from
        const chat = chatSession(ctx.sessionId, item.revision);
        await call(envelope(name, chat, ctx.workspaceDir, ctx, { trigger: "auto" }), ctx.workspaceDir, now() + WAIT_MS);
      } catch {
        // Fail open.
      }
      return undefined;
    };
    api.on("before_compaction", compaction("PreCompact"));
    api.on("after_compaction", compaction("PostCompact"));
  }

  return {
    id: "project-memory",
    name: "Project Memory",
    description:
      "Records each new message from the person in projects set up with Project Memory and asks for checkpoints. Never forwards message text.",
    register,
    _state: { runs, sessions },
  };
}

export default createPlugin();
