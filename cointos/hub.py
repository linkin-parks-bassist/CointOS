#!/usr/bin/python3 -I
"""Native CointOS operator hub. Run with /usr/bin/python3 -m cointos.hub."""
from collections import defaultdict
from datetime import datetime
import json
from http.client import HTTPConnection, HTTPException
import socket
from threading import Event, Lock, Thread
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4


ORIGIN = "http://127.0.0.1:4222"

# scripts/install-desktop-hub distributes this file on its own.
STYLE = b"""
@define-color paper #fffdfb;
@define-color ink #28262b;
@define-color accent #9f3b52;
@define-color bright #c23b56;
@define-color wash #f9eae6;
@define-color line #9a858a;
@define-color dark #29272c;
@define-color cream #fff5ef;
@define-color rose #e8b7b8;

window {
    background: #fff9f5;
    color: @ink;
    font-family: ui-sans-serif, system-ui, sans-serif;
    font-size: 16px;
}
headerbar, .sidebar, .heading, .composer { background: @paper; color: @ink; }
headerbar { border-radius: 0; border-bottom: 1px solid @line; box-shadow: none; }
paned > separator { background: @line; min-width: 1px; margin: 0; padding: 0; }
.conversation { background: radial-gradient(640px circle at 88% 0%, #ffd8d8, #fff9f5 70%); }
.heading {
    padding: 12px 16px;
    min-height: 50px;
    border-bottom: 2px solid @dark;
    font-size: 22px;
    font-weight: 700;
    letter-spacing: -0.88px;
}
.sidebar .heading { font-size: 30px; letter-spacing: -1.65px; }
button, entry, scrolledwindow.frame {
    border: 1px solid @line;
    border-radius: 0;
    box-shadow: none;
    text-shadow: none;
    background: @paper;
    color: @ink;
}
button {
    border-color: transparent;
    background: @wash;
    color: @accent;
    font-weight: 800;
}
button:hover { color: @bright; }
button:disabled { opacity: 0.5; }
button:focus-visible, entry:focus-within, .composer scrolledwindow:focus-within {
    outline: 2px solid @accent;
    outline-offset: 4px;
}
selection { background: @accent; color: @paper; }
entry { margin: 12px; padding: 6px 10px; }
entry placeholder { color: #766d71; opacity: 1; }
.sidebar button {
    background: transparent;
    color: @ink;
    border: none;
    padding: 6px 12px;
    font-weight: 700;
}
.sidebar button:hover { background: #fff0ed; }
.sidebar button.selected-chat {
    background: @wash;
    box-shadow: inset 5px 0 @bright;
}
.avatar {
    min-width: 44px;
    min-height: 44px;
    background: @dark;
    color: @cream;
    font-size: 22px;
    font-weight: 800;
}
.job { background: @wash; color: @accent; }
.selected-chat .avatar { background: @accent; color: @paper; }
.detail, .status { font-size: 14px; font-weight: 400; color: #5d565b; }
.dot { background: @line; min-width: 8px; min-height: 8px; border-radius: 50%; }
.dot.running, .dot.active { background: #4d8152; }
.dot.refreshing_context { background: #d57716; }
.refreshing_context + .detail { color: #994611; font-weight: 700; }
.phase { font-size: 12px; font-weight: 800; letter-spacing: 0.96px; }
.phase, .status { margin: 0 16px 10px; }
.phase { margin-top: 10px; }
.bubble {
    padding: 12px 16px;
    background: @paper;
    border: 1px solid @line;
    box-shadow: 4px 4px #e9d9d6;
}
.outgoing {
    background: @dark;
    color: @cream;
    border-color: @dark;
    box-shadow: 4px 4px @rose;
}
.bubble label { line-height: 1.2; }
.caption { font-size: 13px; color: #766d71; }
.outgoing .caption { color: @rose; }
.composer { padding: 12px 16px; border-top: 2px solid @dark; }
textview, textview text { background: @paper; color: @ink; caret-color: @accent; }
textview { padding: 10px 14px; }
.composer button { background: @accent; color: @paper; min-height: 46px; padding: 0 18px; }
.composer button:hover { background: @bright; }
"""


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, body=None):
    req = Request(ORIGIN + "/dashboard/" + path,
                  data=json.dumps(body).encode() if body is not None else None,
                  headers={"Origin": ORIGIN, "Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), LocalOnly()).open(req, timeout=8) as response:
        return json.load(response)


def frames(response):
    event, data = "message", []
    for raw in response:
        line = raw.decode().rstrip("\r\n")
        if not line:
            if data and event in ("message", "removed"):
                yield event, json.loads("\n".join(data))
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:])


class ChatStream:
    """One selected subscription. Only its reader retries; dispatch runs on GTK."""
    def __init__(self, dispatch, receive):
        self.dispatch, self.receive = dispatch, receive
        self.lock = Lock()
        self.cancel = self.sock = None

    def select(self, address):
        with self.lock:
            if self.cancel:
                self.cancel.set()
            if self.sock:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.sock = None
            self.cancel = Event() if address else None
        if address:
            Thread(target=self.read, args=(address, self.cancel), daemon=True).start()

    def read(self, address, cancel):
        def deliver(kind, update=None):
            if not cancel.is_set():
                self.receive(kind, update)

        delay = 1
        while not cancel.is_set():
            conn = HTTPConnection(urlsplit(ORIGIN).netloc, timeout=8)
            try:
                conn.connect()
                with self.lock:
                    if cancel.is_set():
                        return
                    self.sock = conn.sock
                    self.sock.settimeout(40)  # dashboard heartbeats every 15 seconds
                conn.request("GET", "/dashboard/chat/stream?" + urlencode({"to": address}),
                             headers={"Accept": "text/event-stream", "Origin": ORIGIN})
                with conn.getresponse() as response:
                    if response.status == 404:
                        self.dispatch(deliver, "removed")
                        return
                    if 400 <= response.status < 500 and response.status not in (408, 429):
                        self.dispatch(deliver, "unavailable")
                        return
                    if response.status != 200 or response.headers.get_content_type() != "text/event-stream":
                        raise ValueError("Expected chat stream")
                    for kind, update in frames(response):
                        if cancel.is_set():
                            return
                        self.dispatch(deliver, kind, update)
                        if kind == "removed":
                            return
                        delay = 1
            except (HTTPException, OSError, ValueError):
                pass
            finally:
                with self.lock:
                    if self.cancel is cancel:
                        self.sock = None
                conn.close()
            self.dispatch(deliver, "reconnecting")
            if cancel.wait(delay):
                return
            delay = min(delay * 2, 16)


def merge(messages, update):
    rows = {} if update["reset"] else {m["id"]: m for m in messages}
    rows.update((m["id"], m) for m in update["messages"])
    return sorted(rows.values(), key=lambda m: m["seq"])[-100:]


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


def window_type():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk, Pango

    class Hub(Gtk.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="CointOS Hub", icon_name="org.cointos.Hub", default_width=1024, default_height=680)
            self.target = None
            self.drafts = {}
            self.pending = {}
            self.agents = {}
            self.stream = ChatStream(GLib.idle_add, self.receive)
            self.connect("close-request", self.close_stream)
            self.busy = False
            header = Gtk.HeaderBar()
            refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh snapshot and reconnect")
            refresh.connect("clicked", lambda *_: self.refresh())
            header.pack_end(refresh)
            self.set_titlebar(header)
            self.split = Gtk.Paned(position=280, shrink_start_child=False)
            self.set_child(self.split)
            self.nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sidebar"])
            sidebar.append(Gtk.Label(label="Chats", xalign=0, css_classes=["heading"]))
            self.search = Gtk.SearchEntry(placeholder_text="Search conversations")
            self.search.connect("search-changed", self.filter_rows)
            sidebar.append(self.search)
            sidebar.append(Gtk.ScrolledWindow(child=self.nav, vexpand=True,
                                               hscrollbar_policy=Gtk.PolicyType.NEVER))
            self.rows = {}
            self.split.set_start_child(sidebar)
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["conversation"])
            self.split.set_end_child(page)
            self.heading = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, css_classes=["heading"])
            page.append(self.heading)
            self.content = Gtk.Label(xalign=0, yalign=0, selectable=True, wrap=True,
                                     wrap_mode=Pango.WrapMode.WORD_CHAR)
            self.timeline = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                                    margin_top=20, margin_bottom=20, margin_start=16, margin_end=20)
            self.timeline.append(self.content)
            self.bubbles = {}
            self.scroll = Gtk.ScrolledWindow(child=self.timeline, vexpand=True,
                                               hscrollbar_policy=Gtk.PolicyType.NEVER)
            page.append(self.scroll)
            self.follow = False
            adj = self.scroll.get_vadjustment()
            adj.connect("changed", lambda *_: self.scroll_to_end() if self.follow else None)
            adj.connect("value-changed", self.scrolled)
            self.more = Gtk.Button(visible=False)
            self.more.connect("clicked", self.scroll_to_end)
            page.append(self.more)
            self.live = Gtk.Label(xalign=0, wrap=True, css_classes=["phase"])
            page.append(self.live)
            self.status = Gtk.Label(xalign=0, wrap=True, css_classes=["status"])
            page.append(self.status)
            self.entry = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
            self.buffer = self.entry.get_buffer()
            keys = Gtk.EventControllerKey()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            keys.connect("key-pressed", self.key_pressed)
            self.entry.add_controller(keys)
            self.composer = Gtk.Box(spacing=12, visible=False, css_classes=["composer"])
            self.entry.set_tooltip_text("Enter sends · Shift+Enter adds a line")
            self.composer.append(Gtk.ScrolledWindow(
                child=self.entry, min_content_height=56, max_content_height=160,
                hexpand=True, propagate_natural_height=True, has_frame=True))
            self.send_button = Gtk.Button(label="Send",
                                          valign=Gtk.Align.CENTER)
            self.send_button.connect("clicked", lambda *_: self.send())
            self.composer.append(self.send_button)
            page.append(self.composer)
            self.refresh()

        def close_stream(self, *_):
            self.stream.select(None)
            self.target = None

        def key_pressed(self, controller, key, code, state):
            if key not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) or state & Gdk.ModifierType.SHIFT_MASK:
                return False
            self.send()
            return True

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
                self.roster(roster or [])
                self.select(self.target if self.target in self.agents else None)
                if roster is None:
                    self.status.set_text("Overview only · chat unavailable. Check local dashboard access.")

            self.run_request(load, render, "Refresh failed · any previous snapshot is stale")

        def roster(self, agents):
            while child := self.nav.get_first_child():
                self.nav.remove(child)
            self.rows.clear()
            self.link("Overview", None, 0)
            self.agents = {a["id"]: a for a in agents}
            # Keep persistent conversations within reach above long job histories.
            ordered = list(branches(agents))
            for agent, depth in sorted(ordered, key=lambda pair: bool(pair[0].get("temporary"))):
                self.link(agent["title"] or agent["name"], agent["id"], depth)
            self.filter_rows()

        def link(self, title, target, depth):
            row = Gtk.Box(spacing=10, margin_top=5, margin_bottom=5)
            if target and not depth:
                row.append(Gtk.Label(label=title[:1].upper(), css_classes=["avatar"]))
            else:
                icon = "go-next-symbolic" if depth else "view-grid-symbolic"
                row.append(Gtk.Image(icon_name=icon, pixel_size=20, css_classes=["avatar", "job"]))
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            row.append(labels)
            labels.append(Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END))
            terms = [title]
            if target:
                agent = self.agents[target]
                parent = self.agents.get(agent["parent"], {})
                owner = parent.get("name") or agent["parent"]
                detail = agent["state"] + (f" · {owner}" if owner else "")
                terms.extend([target, agent["name"], detail])
                state = Gtk.Box(spacing=6)
                dot = Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["dot"])
                if agent["state"] in ("active", "running", "refreshing_context"):
                    dot.add_css_class(agent["state"])
                state.append(dot)
                state.append(Gtk.Label(label=detail, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                       css_classes=["detail"]))
                labels.append(state)
            button = Gtk.Button(child=row, tooltip_text=target or title, css_classes=["flat"])
            button.connect("clicked", lambda *_: self.select(target))
            self.nav.append(button)
            self.rows[target] = button, " ".join(terms).casefold()
            if self.target == target:
                button.add_css_class("selected-chat")

        def filter_rows(self, *_):
            query = self.search.get_text().strip().casefold()
            for button, terms in self.rows.values():
                button.set_visible(query in terms)

        def render_messages(self, messages):
            # Retain surviving widgets across stream deltas to preserve text selection.
            remaining = {m["id"] for m in messages}
            for key in self.bubbles.keys() - remaining:
                self.timeline.remove(self.bubbles.pop(key)[0])
            self.content.set_visible(not messages)
            self.content.set_text("" if messages else "No messages in the current window.")
            previous = self.content
            for message in messages:
                key = message["id"]
                bubble, old = self.bubbles.get(key, (None, None))
                if old != message:
                    if bubble:
                        self.timeline.remove(bubble)
                    mine = message.get("mine", message["publisher"] == "mailbox:dashboard-chat")
                    bubble = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                                     halign=Gtk.Align.END if mine else Gtk.Align.START,
                                     css_classes=["bubble", "outgoing" if mine else "incoming"])
                    route, body = conversation([message]).split("\n", 1)
                    if message.get("attachments"):
                        body += f"\nAttachments: {len(message['attachments'])} · open in web chat"
                    for text, style in ((route, ["caption"]), (body, [])):
                        bubble.append(Gtk.Label(label=text, selectable=True, wrap=True, xalign=0,
                                                wrap_mode=Pango.WrapMode.WORD_CHAR,
                                                max_width_chars=64, css_classes=style))
                    self.timeline.insert_child_after(bubble, previous)
                    self.bubbles[key] = bubble, message
                elif bubble.get_prev_sibling() != previous:
                    self.timeline.reorder_child_after(bubble, previous)
                previous = bubble

        def text(self):
            return self.buffer.get_text(*self.buffer.get_bounds(), True)

        def select(self, target):
            if self.target:
                self.drafts[self.target] = self.text()
            if self.target in self.rows:
                self.rows[self.target][0].remove_css_class("selected-chat")
            self.rows[target][0].add_css_class("selected-chat")
            self.target = target
            self.stream.select(target)
            self.composer.set_visible(bool(target))
            self.buffer.set_text(self.drafts.get(target, ""))
            self.messages = []
            self.unread = 0
            self.more.set_visible(False)
            self.live.set_text("")
            self.render_messages([])
            self.content.set_text("")
            self.scroll.get_vadjustment().set_value(0)
            self.follow = bool(target)
            if target is None:
                self.heading.set_text("Overview")
                self.heading.set_tooltip_text(None)
                self.content.set_text(self.summary)
                self.status.set_text("Snapshot · refresh for changes. Select an agent or job to chat.")
                return
            self.show_agent()
            self.live.set_text(self.agent_status + " · Connecting…")
            self.status.set_text("Enter sends · Shift+Enter adds a line.")
            self.entry.grab_focus()

        def show_agent(self):
            agent = self.agents[self.target]
            title = agent.get("title") or agent["name"]
            warning = " · Archived: sending may create a successor." if agent.get("archived") else ""
            self.heading.set_text(title)
            self.heading.set_tooltip_text(self.target)
            self.agent_status = agent["state"] + warning

        def receive(self, kind, update):
            if kind in ("removed", "unavailable"):
                if kind == "removed":
                    self.agents.pop(self.target, None)
                    self.roster(list(self.agents.values()))
                self.select(None)
                self.live.set_text("Address removed." if kind == "removed" else "Chat unavailable · check access.")
                return
            if kind == "reconnecting":
                self.live.set_text(self.agent_status + " · Reconnecting… · messages may be stale.")
                return
            if "agents" in update:
                self.roster(update["agents"])
                self.show_agent()
            messages = merge(self.messages, update)
            self.live.set_text(self.agent_status + " · Live" +
                               (" · latest 100 only; older messages may be missing." if len(messages) == 100 else ""))
            if update["reset"] or messages != self.messages:
                if not self.follow:
                    previous = {m["id"] for m in self.messages}
                    self.unread += sum(m["id"] not in previous for m in messages)
                    if self.unread:
                        self.more.set_label(f"{self.unread} new · jump to latest")
                        self.more.set_visible(True)
                self.messages = messages
                self.render_messages(messages)

        def scrolled(self, adj):
            self.follow = adj.get_upper() - adj.get_page_size() - adj.get_value() < 32
            if self.follow:
                self.unread = 0
                self.more.set_visible(False)

        def scroll_to_end(self, *_):
            adjustment = self.scroll.get_vadjustment()
            adjustment.set_value(adjustment.get_upper())
            self.scrolled(adjustment)

        def send(self):
            target, text = self.target, self.text()
            if not target or not text.strip() or self.busy:
                return
            body = self.pending[target] = submission(target, text, self.pending.get(target))

            def accepted(_event):
                del self.pending[target]
                self.drafts.pop(target, None)
                if self.target == target:
                    self.buffer.set_text("")
                    self.status.set_text("Accepted · delivery unconfirmed.")
                    self.entry.grab_focus()

            def publish():
                result = request("chat/messages", body)
                if result.get("accepted") is not True:
                    raise ValueError("Unconfirmed")
                return result["id"]

            self.run_request(publish, accepted, "Acceptance unknown · Enter retries unchanged; edits send anew")

    return Hub


def load_style(css):
    if hasattr(css, "load_from_string"):  # GTK 4.12+
        css.load_from_string(STYLE.decode())
    else:
        css.load_from_data(STYLE)


def main():
    Hub = window_type()
    from gi.repository import Gdk, GLib, Gtk
    GLib.set_application_name("CointOS Hub")
    GLib.set_prgname("org.cointos.Hub")
    app = Gtk.Application(application_id="org.cointos.Hub")
    def style(*_):
        css = Gtk.CssProvider()
        load_style(css)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    app.connect("startup", style)
    app.connect("activate", lambda app: (app.get_active_window() or Hub(app)).present())
    app.run()


if __name__ == "__main__":
    main()
