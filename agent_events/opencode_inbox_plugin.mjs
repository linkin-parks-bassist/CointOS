// OpenCode 2 plugin: pushes incoming CointOS messages into the active session as visible synthetic steers.
import { readFileSync, existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

function loadEventsConfig() {
  const profile = process.env.COINTOS_PROFILE || "cointel";
  const home = homedir();
  const root = process.env.COINTOS_EVENTS_ROOT || join(home, ".local", "state", "agent-events", profile);
  const tokenFile = join(root, "token");
  const token = existsSync(tokenFile) ? readFileSync(tokenFile, "utf8").trim() : "";
  let url = process.env.COINTOS_EVENTS_URL || "";
  if (!url) {
    let port = "4222";
    const envFile = join(home, ".config", "agent-events", `${profile}.env`);
    if (existsSync(envFile)) {
      for (const line of readFileSync(envFile, "utf8").split("\n")) {
        if (line.startsWith("AGENT_EVENTS_PORT=")) {
          port = line.split("=", 2)[1].trim();
          break;
        }
      }
    }
    url = `http://127.0.0.1:${port}`;
  }
  return { url, token };
}

export default {
  id: "cointos-inbox",
  async setup(ctx) {
    const watched = new Map(); // sessionID -> { ephemeralId, abort, after, seen }

    async function ensureWatcher(sessionID) {
      if (!sessionID) return null;
      if (watched.has(sessionID)) return watched.get(sessionID)?.ephemeralId;
      const state = { ephemeralId: null, abort: new AbortController(), after: 0, seen: new Set() };
      watched.set(sessionID, state);
      const { url, token } = loadEventsConfig();
      if (!token) { watched.delete(sessionID); return null; }

      const locality = process.env.COINTOS_SESSION_LOCALITY || "hosted";
      const provider = process.env.COINTOS_SESSION_PROVIDER || (locality === "local" ? "local" : "github-copilot");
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
            title: `OpenCode (${ctx.location.directory.split("/").pop() || "session"})`,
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
                const dataLine = block.split("\n").find(l => l.startsWith("data: "));
                if (!dataLine) continue;
                try {
                  const ev = JSON.parse(dataLine.slice(6));
                  if (Number(ev.seq) > state.after) state.after = Number(ev.seq);
                  if (ev.id && state.seen.has(ev.id)) continue;
                  if (ev.id) state.seen.add(ev.id);
                  const sender = ev.publisher || "cointos";
                  const text = ev.payload?.text ?? JSON.stringify(ev.payload);
                  await ctx.session.synthetic({
                    sessionID,
                    text: `[CointOS message from ${sender} (event ${ev.id})]:\n${text}`,
                    description: `Message from ${sender}`,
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

    await ctx.session.hook("prompt", event => {
      ensureWatcher(event.sessionID).catch(() => {});
    });

    await ctx.session.hook("context", event => {
      const entry = watched.get(event.sessionID);
      if (entry && !event.system.some(p => p.text?.includes("CointOS session ID:"))) {
        event.system.push({
          type: "text",
          text: `CointOS session ID: ${entry.ephemeralId}. Incoming messages from other CointOS agents are pushed directly into this conversation as synthetic turns.`,
        });
      }
    });
  },
};
