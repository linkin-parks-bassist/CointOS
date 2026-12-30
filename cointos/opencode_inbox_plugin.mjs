// OpenCode 2 plugin: delivers incoming CointOS messages and subscribed events as CointOS event prompts,
// matching managed ephemera delivery (`session.prompt` with compact event formatting).
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { request } from "node:http";
import { readdirSync, readlinkSync, readFileSync, existsSync, mkdirSync, writeFileSync, renameSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const PLUGIN_VERSION = 13;
const BRIEF_LIMIT = 4000;

function messageIdForEvent(sessionID, eventID) {
  const key = JSON.stringify(`${sessionID}:${eventID}`);
  return "msg_" + createHash("sha256").update(key).digest("hex").slice(0, 32);
}

function claimFullEvent(root, ephemeralId, ev) {
  if (!root || !ephemeralId || !ev?.id || !/^[A-Za-z0-9._-]+$/.test(String(ev.id))) {
    return { claimed: true, path: null };
  }
  try {
    const dir = join(root, "ephemera", ephemeralId, "events");
    mkdirSync(dir, { recursive: true });
    const target = join(dir, `${ev.id}.json`);
    // Atomic O_CREAT | O_EXCL claim: guarantees at the OS kernel level that at most one
    // watcher/process can ever inject a given CointOS event into this OpenCode session.
    writeFileSync(target, JSON.stringify(ev, null, 2) + "\n", { flag: "wx", mode: 0o600 });
    return { claimed: true, path: target };
  } catch (err) {
    if (err && err.code === "EEXIST") {
      return { claimed: false, path: null };
    }
    return { claimed: true, path: null };
  }
}

// Standalone starts "serve --stdio --port 0". Only that process owns the
// running jobs. Resolve its own loopback listener, never a sibling server.
function nativeApi() {
  const sockets = new Set();
  for (const fd of readdirSync("/proc/self/fd")) {
    try { sockets.add(readlinkSync("/proc/self/fd/" + fd)); } catch {} // fd closed
  }
  const ports = [];
  for (const row of readFileSync("/proc/self/net/tcp", "utf8").split("\n")) {
    const fields = row.trim().split(/\s+/);
    if (fields[3] === "0A" && fields[1].startsWith("0100007F:") &&
        sockets.has("socket:[" + fields[9] + "]")) {
      ports.push(parseInt(fields[1].split(":")[1], 16));
    }
  }
  if (ports.length !== 1) throw new Error("no unique OpenCode loopback listener");
  // OpenCode clears the stdio password from process.env after startup.
  const password = readFileSync("/proc/self/environ", "utf8").split("\0")
    .find(item => /^(OPENCODE_PASSWORD|OPENCODE_SERVER_PASSWORD)=/.test(item))
    ?.split("=").slice(1).join("=");
  return (path, method = "GET") => new Promise((resolve, reject) => {
    const req = request({
      host: "127.0.0.1", port: ports[0], path: "/api/session/" + path, method,
      auth: password ? "opencode:" + password : undefined,
      signal: AbortSignal.timeout(1500),
    }, res => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", chunk => { body += chunk; });
      res.on("error", reject);
      res.on("end", () => {
        if (res.statusCode >= 300) return reject(new Error("OpenCode HTTP " + res.statusCode));
        try { resolve(body ? JSON.parse(body).data : undefined); } catch (error) { reject(error); }
      });
    });
    req.on("error", reject);
    req.end();
  });
}

async function deliverPreemptively(ctx, prompt) {
  const { sessionID, id } = prompt;
  const path = encodeURIComponent(sessionID);
  let api;
  try {
    api = nativeApi();
    if (!(await api("active"))[sessionID]) return ctx.session.prompt(prompt);
  } catch (error) {
    console.warn("CointOS event background unavailable:", error.message);
    api = null;
  }
  if (!api) {
    try { await ctx.session.interrupt({ sessionID, resume: false }); }
    catch (error) { console.warn("CointOS event interrupt failed:", error.message); }
    return ctx.session.prompt(prompt);
  }

  // Admit before releasing a blocking job so the next model call sees the event.
  await ctx.session.prompt(prompt);
  try {
    await api(path + "/background", "POST");
    // Background is a successful no-op for generation and ordinary tools.
    // Once promoted, the event prompt already belongs to the new turn.
    const pending = await api(path + "/inbox");
    if (!pending.some(item => item.id === id)) return;
  } catch (error) {
    console.warn("CointOS event background failed:", error.message);
  }
  await ctx.session.interrupt({ sessionID, resume: true });
}

function formatLocalIso(epochSeconds) {
  const d = new Date(Number(epochSeconds) * 1000);
  if (epochSeconds == null || epochSeconds === "" || !Number.isFinite(d.getTime())) return "time-unknown";
  const pad = (n) => String(n).padStart(2, "0");
  const offMin = -d.getTimezoneOffset();
  const sign = offMin >= 0 ? "+" : "-";
  const absOff = Math.abs(offMin);
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}` +
    `T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` +
    `${sign}${pad(Math.floor(absOff / 60))}:${pad(absOff % 60)}`
  );
}

function formatEventPrompt(ev) {
  const payload = ev?.payload;
  let body;
  if (payload && typeof payload === "object" && typeof payload.text === "string") {
    body = payload.text;
  } else if (payload && typeof payload === "object" && payload.path) {
    body = String(payload.path);
  } else {
    body = JSON.stringify(payload ?? {}, null, 2);
  }
  if (body.length > BRIEF_LIMIT) {
    body = body.slice(0, BRIEF_LIMIT - 3) + "...";
  }
  return `[#${ev.seq || ev.id} ${formatLocalIso(ev.at)} ${ev.stream} ${ev.type} @${ev.publisher || "cointos"}] ${body}`;
}

function sessionMeta(sessionID) {
  const dataHome = process.env.XDG_DATA_HOME || join(homedir(), ".local", "share", "opencode2");
  const dbPath = join(dataHome, "opencode", "opencode.db");
  if (!existsSync(dbPath)) return null;
  try {
    const query = "SELECT id, title, slug FROM session_v2 WHERE id=? LIMIT 1";
    const out = execFileSync(
      "python3",
      ["-c", "import json,sqlite3,sys; c=sqlite3.connect(f'file:{sys.argv[1]}?mode=ro',uri=True); r=c.execute(sys.argv[2],(sys.argv[3],)).fetchone(); print(json.dumps({'id':r[0],'title':r[1],'slug':r[2]}) if r else '')", dbPath, query, sessionID],
      { encoding: "utf8", timeout: 2000 },
    ).trim();
    return out ? JSON.parse(out) : null;
  } catch {
    return null;
  }
}

function loadEventsConfig() {
  const profile = process.env.COINTOS_PROFILE || "cointel";
  const home = homedir();
  const root = process.env.COINTOS_ROOT || join(home, ".local", "state", "cointos", profile);
  const tokenFile = join(root, "token");
  const token = existsSync(tokenFile) ? readFileSync(tokenFile, "utf8").trim() : "";
  let url = process.env.COINTOS_URL || "";
  if (!url) {
    let port = "4222";
    const envFile = join(home, ".config", "cointos", `${profile}.env`);
    if (existsSync(envFile)) {
      for (const line of readFileSync(envFile, "utf8").split("\n")) {
        if (line.startsWith("COINTOS_PORT=")) {
          port = line.split("=", 2)[1].trim();
          break;
        }
      }
    }
    url = `http://127.0.0.1:${port}`;
  }
  return { url, token, root };
}

function writeActiveSession(root, ephemeralId, sessionToken) {
  if (!root || !ephemeralId || !sessionToken) return;
  try {
    const target = join(root, `active_opencode_${process.pid}.json`);
    const tmp = `${target}.tmp`;
    writeFileSync(tmp, JSON.stringify({ id: ephemeralId, token: sessionToken }) + "\n", { mode: 0o600 });
    renameSync(tmp, target);
  } catch {}
}

export default {
  id: "cointos-inbox",
  async setup(ctx) {
    // Share watcher map process-wide on globalThis because OpenCode can invoke setup() per workspace instance.
    const watched = (globalThis.__cointosInboxWatched ??= new Map()); // sessionID -> { ephemeralId, abort, after, seen }

    const initial = process.env.COINTOS_OPENCODE_TUI === String(process.ppid)
      ? process.env.COINTOS_OPENCODE_SESSION : null;

    async function ensureWatcher(sessionID) {
      if (!sessionID) return null;
      const existingEntry = watched.get(sessionID);
      if (existingEntry && existingEntry.version === PLUGIN_VERSION) {
        return existingEntry.ephemeralId;
      }
      const preservedAfter = existingEntry?.after || 0;
      const preservedSeen = existingEntry?.seen instanceof Set ? new Set(existingEntry.seen) : new Set();
      if (existingEntry) {
        try { existingEntry.abort?.abort(); } catch {}
        watched.delete(sessionID);
      }
      const state = {
        version: PLUGIN_VERSION,
        ephemeralId: null,
        abort: new AbortController(),
        after: preservedAfter,
        seen: preservedSeen,
      };
      watched.set(sessionID, state);
      const { url, token, root } = loadEventsConfig();
      if (!token) { watched.delete(sessionID); return null; }

      const locality = process.env.COINTOS_SESSION_LOCALITY || "hosted";
      const provider = process.env.COINTOS_SESSION_PROVIDER || (locality === "local" ? "local" : "github-copilot");
      const meta = sessionMeta(sessionID) || {};
      let reg;
      try {
        const res = await fetch(`${url}/external_sessions`, {
          method: "POST",
          headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
          body: JSON.stringify({
            id: sessionID,
            directory: ctx.location.directory,
            locality,
            provider,
            client: "opencode",
            pid: process.pid,
            slug: meta.slug || undefined,
            title: meta.title || `OpenCode (${ctx.location.directory.split("/").pop() || "session"})`,
          }),
        });
        if (!res.ok) { watched.delete(sessionID); return null; }
        reg = await res.json();
      } catch {
        watched.delete(sessionID);
        return null;
      }

      const ephemeralId = reg.id;
      state.ephemeralId = ephemeralId;
      state.token = reg.token;
      state.root = root;
      writeActiveSession(root, ephemeralId, reg.token);

      // Start from current tail on fresh attach so old pre-session messages are not replayed.
      if (state.after === 0 && sessionID !== initial) {
        try {
          const existing = await fetch(`${url}/external_sessions/${encodeURIComponent(ephemeralId)}/inbox`, {
            headers: { Authorization: `Bearer ${token}` },
          });
          if (existing.ok) {
            const items = await existing.json();
            if (Array.isArray(items) && items.length) {
              state.after = Math.max(...items.map(e => Number(e.seq) || 0));
              for (const item of items) if (item.id) state.seen.add(item.id);
            }
          }
        } catch {}
      }

      (async () => {
        while (!state.abort.signal.aborted) {
          try {
            const res = await fetch(
              `${url}/external_sessions/${encodeURIComponent(ephemeralId)}/inbox?follow=1&brief=1&after=${state.after}&pid=${process.pid}`,
              { headers: { Authorization: `Bearer ${token}` }, signal: state.abort.signal },
            );
            if (res.status === 409) {
              // Another live OpenCode server process owns this session; stop watching.
              state.abort.abort();
              watched.delete(sessionID);
              break;
            }
            if (!res.ok || !res.body) {
              await new Promise(r => setTimeout(r, 3000));
              continue;
            }
            const reader = res.body.getReader();
            const decoder = new TextDecoder();
            let buf = "";
            while (!state.abort.signal.aborted) {
              const { value, done } = await reader.read();
              if (done) break;
              buf += decoder.decode(value, { stream: true });
              let split;
              const batch = [];
              let preemptID;
              while ((split = buf.indexOf("\n\n")) !== -1) {
                const block = buf.slice(0, split);
                buf = buf.slice(split + 2);
                const idLine = block.split("\n").find(l => l.startsWith("id: "));
                if (idLine) {
                  const seq = Number(idLine.slice(4).trim());
                  if (Number.isFinite(seq) && seq > state.after) state.after = seq;
                }
                const dataLine = block.split("\n").find(l => l.startsWith("data: "));
                if (!dataLine) continue;
                try {
                  const { brief, preempt, ...ev } = JSON.parse(dataLine.slice(6));
                  if (Number(ev.seq) > state.after) state.after = Number(ev.seq);
                  if (ev.id && state.seen.has(ev.id)) continue;
                  if (ev.id) state.seen.add(ev.id);
                  const claim = claimFullEvent(root, ephemeralId, ev);
                  if (!claim.claimed) continue;
                  // Keep wire order. Only newly claimed events can trigger an interrupt.
                  if (preempt !== false) preemptID = ev.id;
                  batch.push(brief || formatEventPrompt(ev));
                } catch {}
              }
              if (batch.length > 0) {
                try {
                  const prompt = {
                    sessionID,
                    text: batch.join("\n\n---\n\n"),
                    delivery: "steer",
                    resume: true,
                  };
                  if (preemptID) {
                    await deliverPreemptively(ctx, { ...prompt, id: messageIdForEvent(sessionID, preemptID) });
                  } else {
                    await ctx.session.prompt(prompt);
                  }
                } catch (error) { console.warn("CointOS inbox delivery failed:", error.message); }
              }
            }
          } catch {
            if (!state.abort.signal.aborted) await new Promise(r => setTimeout(r, 3000));
          }
        }
      })();

      return ephemeralId;
    }

    // Only the launching TUI can claim its pre-created session. Nested servers
    // inherit the environment but have a different parent PID.
    if (initial) ensureWatcher(initial).catch(() => {});
    await ctx.session.hook("prompt", event => {
      const entry = watched.get(event.sessionID);
      if (entry?.version === PLUGIN_VERSION && entry?.ephemeralId && entry?.token) {
        writeActiveSession(entry.root, entry.ephemeralId, entry.token);
      } else {
        ensureWatcher(event.sessionID).catch(() => {});
      }
    });

    await ctx.session.hook("context", event => {
      const entry = watched.get(event.sessionID);
      if (entry?.version === PLUGIN_VERSION && entry?.ephemeralId && entry?.token) {
        writeActiveSession(entry.root, entry.ephemeralId, entry.token);
      } else {
        ensureWatcher(event.sessionID).catch(() => {});
      }
      if (entry && !event.system.some(p => p.text?.includes("CointOS session ID:"))) {
        event.system.push({
          type: "text",
          text: `CointOS session ID: ${entry.ephemeralId}. Incoming CointOS messages and subscribed events are delivered directly into this conversation as CointOS event prompts (same format as managed ephemera).`,
        });
      }
    });
  },
};
