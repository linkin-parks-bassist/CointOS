"""Native CointOS operator hub. Run with /usr/bin/python3 -m cointos.hub."""
from collections import defaultdict
from datetime import datetime
import json
from threading import Thread
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


ORIGIN = "http://127.0.0.1:4222"


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, body=None):
    req = Request(ORIGIN + "/dashboard/" + path,
                  data=json.dumps(body).encode() if body is not None else None,
                  headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), LocalOnly()).open(req, timeout=8) as response:
        return json.load(response)


def branches(agents):
    """Show every stable address once, including jobs with a missing parent."""
    children = defaultdict(list)
    for agent in agents:
        children[agent["parent"]].append(agent)
    seen = set()
    for root in children[None] + agents:
        stack = [(root, 0)]
        while stack:
            node, depth = stack.pop()
            if node["id"] not in seen:
                seen.add(node["id"])
                yield node, depth
                stack.extend((child, depth + 1) for child in reversed(children[node["id"]]))


def overview(data):
    telemetry = data.get("telemetry") or {}
    gpu = (telemetry.get("host") or {}).get("gpu_busy_percent")
    lines = [f"GPU busy   {gpu}%" if gpu is not None else "GPU busy   unavailable",
             "", "AGENTS · EXECUTION / DESIRED"]
    for agent in data["identities"]:
        lines.append(f"{agent['name'] or agent['id']}    {agent.get('actual_phase') or 'unknown'}"
                     f" / {agent.get('desired_phase') or 'unknown'}    ·    {agent.get('backend') or '—'}")
    lines.extend(["", "UPCOMING"])
    pending = [row for row in data["schedules"] if row["enabled"] and not row["finished"]
               and row.get("next_due") is not None]
    for row in sorted(pending, key=lambda r: r["next_due"])[:8]:
        lines.append(f"{datetime.fromtimestamp(row['next_due']):%a %H:%M}    {row['label']}")
    if not pending:
        lines.append("Nothing scheduled with a known due time.")
    return "\n".join(lines)


def conversation(messages):
    return "\n\n".join(
        f"{datetime.fromtimestamp(m['at']):%d %b · %H:%M}    {m['publisher']} → {m['recipient']}\n{m['text']}"
        for m in messages) or "No messages in the current window."


def submission(target, text, previous):
    if previous and (previous["to"], previous["text"]) == (target, text):
        return previous
    return {"to": target, "text": text, "id": uuid4().hex}


def main():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk, Pango

    class Hub(Gtk.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="CointOS", default_width=1024, default_height=680)
            self.target = None
            self.drafts = {}
            self.pending = {}
            self.agents = {}
            self.busy = False
            header = Gtk.HeaderBar()
            refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh snapshot and messages")
            refresh.connect("clicked", lambda *_: self.refresh())
            header.pack_end(refresh)
            self.set_titlebar(header)
            self.split = Gtk.Paned(position=280, shrink_start_child=False)
            self.set_child(self.split)
            self.nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            self.split.set_start_child(Gtk.ScrolledWindow(child=self.nav))
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=24,
                           margin_bottom=20, margin_start=24, margin_end=24)
            self.split.set_end_child(page)
            self.heading = Gtk.Label(xalign=0, wrap=True, css_classes=["title-1"])
            page.append(self.heading)
            self.content = Gtk.Label(xalign=0, yalign=0, selectable=True, wrap=True,
                                     wrap_mode=Pango.WrapMode.WORD_CHAR)
            self.scroll = Gtk.ScrolledWindow(child=self.content, vexpand=True)
            page.append(self.scroll)
            self.status = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
            page.append(self.status)
            self.entry = Gtk.Entry(placeholder_text="Message this address · Enter to send")
            self.entry.connect("activate", self.send)
            self.entry.set_visible(False)
            page.append(self.entry)
            self.refresh()

        def run_request(self, work, done, failure):
            if self.busy:
                return
            self.busy = True
            self.split.set_sensitive(False)
            self.status.set_text("Connecting…")

            def finish(result, error):
                self.busy = False
                self.split.set_sensitive(True)
                if error:
                    self.status.set_text(f"{failure} ({error}).")
                else:
                    done(result)

            def worker():
                try:
                    result = work()
                except Exception as exc:
                    GLib.idle_add(finish, None, type(exc).__name__)
                else:
                    GLib.idle_add(finish, result, None)

            Thread(target=worker, daemon=True).start()

        def refresh(self):
            def load():
                summary = overview(request("data?fresh=1"))
                try:
                    return summary, request("chat/agents")
                except OSError:
                    return summary, None

            def render(result):
                self.summary, roster = result
                while child := self.nav.get_first_child():
                    self.nav.remove(child)
                self.link("Where am I?  ·  Overview", None, 0)
                self.agents = {a["id"]: a for a in roster or []}
                for agent, depth in branches(roster or []):
                    self.link(agent["title"] or agent["name"], agent["id"], depth + 1)
                self.select(self.target if self.target in self.agents else None)
                if roster is None:
                    self.status.set_text("Overview only · chat unavailable. Check local dashboard access.")

            self.run_request(load, render, "Refresh failed · any previous snapshot is stale")

        def link(self, title, target, depth):
            label = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                              margin_start=12 * depth)
            button = Gtk.Button(child=label, tooltip_text=target or title, css_classes=["flat"])
            button.connect("clicked", lambda *_: self.select(target))
            self.nav.append(button)

        def select(self, target, receipt=""):
            if self.target:
                self.drafts[self.target] = self.entry.get_text()
            self.target = target
            self.entry.set_visible(bool(target))
            self.entry.set_text(self.drafts.get(target, ""))
            self.content.set_text("")
            if target is None:
                self.heading.set_text("Where am I?")
                self.content.set_text(self.summary)
                self.status.set_text("Snapshot · refresh for changes. Select an agent or job to chat.")
                return
            self.heading.set_text(f"{target}  ·  {self.agents[target]['state']}")

            def render(text):
                self.content.set_text(text)
                self.status.set_text(receipt + "Latest 100 · refresh for replies.")
                self.entry.grab_focus()
                GLib.idle_add(self.scroll_to_end)

            self.run_request(lambda: conversation(request("chat/messages?" + urlencode({"to": target}))),
                             render, receipt + "History unavailable")

        def scroll_to_end(self):
            adjustment = self.scroll.get_vadjustment()
            adjustment.set_value(adjustment.get_upper())

        def send(self, entry):
            target, text = self.target, entry.get_text()
            if not target or not text.strip() or self.busy:
                return
            body = self.pending[target] = submission(target, text, self.pending.get(target))

            def accepted(event):
                del self.pending[target]
                entry.set_text("")
                self.select(target, f"Accepted {event} · delivery unconfirmed. ")

            def publish():
                result = request("chat/messages", body)
                if result.get("accepted") is not True:
                    raise ValueError("Unconfirmed")
                return result["id"]

            self.run_request(publish, accepted, "Acceptance unknown · Enter retries unchanged; edits send anew")

    app = Gtk.Application(application_id="org.cointos.Hub")
    app.connect("activate", lambda app: (app.get_active_window() or Hub(app)).present())
    app.run()


if __name__ == "__main__":
    main()
