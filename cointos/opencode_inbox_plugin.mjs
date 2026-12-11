// OpenCode 2 plugin: pushes incoming CointOS messages into the active session as visible synthetic steers.
import { execFileSync } from "node:child_process";
import { readFileSync, existsSync, writeFileSync, renameSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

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
      if (watched.has(sessionID)) return watched.get(sessionID)?.ephemeralId;
      const state = { ephemeralId: null, abort: new AbortController(), after: 0, seen: new Set() };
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

      // Start from current tail so old pre-session messages are not replayed.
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

      (async () => {
        while (!state.abort.signal.aborted) {
          try {
            const res = await fetch(
              `${url}/external_sessions/${encodeURIComponent(ephemeralId)}/inbox?follow=1&after=${state.after}`,
              { headers: { Authorization: `Bearer ${token}` }, signal: state.abort.signal },
            );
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
                  const sender = ev.publisher || "cointos";
                  const isDirectMsg = ev.stream === "agent.messages";
                  const text = ev.payload?.text ?? JSON.stringify(ev.payload, null, 2);
                  const preview = String(text).replace(/\s+/g, " ").trim();
                  const snippet = preview.length > 200 ? preview.slice(0, 200) + "…" : preview;
                  const header = isDirectMsg
                    ? `[CointOS message from ${sender} (event ${ev.id})]:`
                    : `[CointOS event ${ev.stream}/${ev.type} from ${sender} (event ${ev.id})]:`;
                  const desc = isDirectMsg
                    ? `Message from ${sender}: ${snippet}`
                    : `Event ${ev.stream}/${ev.type}: ${snippet}`;
                  await ctx.session.synthetic({
                    sessionID,
                    text: `${header}\n\n${text}`,
                    description: desc,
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

    // Attach immediately at plugin startup so restarted sessions wake even before a user prompt.
    const initial = sessionMeta(null, ctx.location.directory);
    if (initial?.id) {
      ensureWatcher(initial.id).catch(() => {});
    }

    await ctx.session.hook("prompt", event => {
      const entry = watched.get(event.sessionID);
      if (entry?.ephemeralId && entry?.token) {
        writeActiveSession(entry.root, entry.ephemeralId, entry.token);
      } else {
        ensureWatcher(event.sessionID).catch(() => {});
      }
    });

    await ctx.session.hook("context", event => {
      const entry = watched.get(event.sessionID);
      if (entry?.ephemeralId && entry?.token) {
        writeActiveSession(entry.root, entry.ephemeralId, entry.token);
      }
      if (entry && !event.system.some(p => p.text?.includes("CointOS session ID:"))) {
        event.system.push({
          type: "text",
          text: `CointOS session ID: ${entry.ephemeralId}. Incoming messages from other CointOS agents are pushed directly into this conversation as synthetic turns.`,
        });
      }
    });
  },
};
