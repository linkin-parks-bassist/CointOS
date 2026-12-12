// OpenCode 2 plugin: delivers incoming CointOS messages and subscribed events as CointOS event prompts,
// matching managed ephemera delivery (`session.prompt` with canonical `Event <id> | ...` formatting).
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync, existsSync, mkdirSync, writeFileSync, renameSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const PLUGIN_VERSION = 7;
const BRIEF_LIMIT = 4000;

function formatLocalIso(epochSeconds) {
  const ms = Number.isFinite(Number(epochSeconds)) ? Number(epochSeconds) * 1000 : Date.now();
  const d = new Date(ms);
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

function formatEventPrompt(ev, fullEventPath) {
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
  const header = [
    `Event ${ev?.id ?? ""}`,
    formatLocalIso(ev?.at),
    String(ev?.stream ?? ""),
    String(ev?.type ?? ""),
    String(ev?.publisher ?? "cointos"),
  ].join(" | ");
  const lines = [header, "", body];
  if (fullEventPath) {
    lines.push("", `Full event: ${fullEventPath}`);
  }
  lines.push(`Context prepared at: ${formatLocalIso(Date.now() / 1000)}`);
  return lines.join("\n");
}

function sessionMeta(sessionID, directory) {
  const dataHome = process.env.XDG_DATA_HOME || join(homedir(), ".local", "share", "opencode2");
  const dbPath = join(dataHome, "opencode", "opencode.db");
  if (!existsSync(dbPath)) return null;
  try {
    const query = sessionID
      ? "SELECT id, title, slug FROM session_v2 WHERE id=? LIMIT 1"
      : "SELECT id, title, slug FROM session_v2 WHERE directory=? ORDER BY time_updated DESC LIMIT 1";
    const arg = sessionID || directory;
    const out = execFileSync(
      "python3",
      ["-c", "import json,sqlite3,sys; c=sqlite3.connect(f'file:{sys.argv[1]}?mode=ro',uri=True); r=c.execute(sys.argv[2],(sys.argv[3],)).fetchone(); print(json.dumps({'id':r[0],'title':r[1],'slug':r[2]}) if r else '')", dbPath, query, arg],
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
      const meta = sessionMeta(sessionID, ctx.location.directory) || {};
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
      if (state.after === 0) {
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
              `${url}/external_sessions/${encodeURIComponent(ephemeralId)}/inbox?follow=1&after=${state.after}&pid=${process.pid}`,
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
                  const ev = JSON.parse(dataLine.slice(6));
                  if (Number(ev.seq) > state.after) state.after = Number(ev.seq);
                  if (ev.id && state.seen.has(ev.id)) continue;
                  if (ev.id) state.seen.add(ev.id);
                  const claim = claimFullEvent(root, ephemeralId, ev);
                  if (!claim.claimed) continue;
                  batch.push(formatEventPrompt(ev, claim.path));
                } catch {}
              }
              if (batch.length > 0) {
                try {
                  await ctx.session.prompt({
                    sessionID,
                    text: batch.join("\n\n---\n\n"),
                    delivery: "steer",
                    resume: true,
                  });
                } catch {}
              }
            }
          } catch {
            if (!state.abort.signal.aborted) await new Promise(r => setTimeout(r, 3000));
          }
        }
      })();

      return ephemeralId;
    }

    // Only attach to sessions actually active in this OpenCode server instance (via prompt/context hooks),
    // never blindly hijacking another server's session by querying opencode.db for the directory's latest row.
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
