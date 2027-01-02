#!/usr/bin/python3 -I
"""Native CointOS operator hub. Run with /usr/bin/python3 -m cointos.hub."""
from collections import defaultdict
from datetime import datetime
from html import escape
import json
import re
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
.gofer {
    background: #0d1117; color: #e2e8f0;
    font: 16px monospace;
}
.gofer button { font-weight: normal; background: transparent; color: #8b949e; padding: 2px; }
.gofer button:hover, .gofer .controls { background: #1c2128; }
.gofer .controls { padding: 6px 14px; color: #8b949e; }
.gofer .controls button { color: #58a6ff; }
.gofer .controls button:checked { color: #3fb950; }
.gofer .user { border-left: 3px solid #58a6ff; padding-left: 14px; }
.gofer .event { border-left: 3px solid #bc8cff; padding-left: 14px; }
.gofer .thought { border-left: 2px dashed #30363d; padding-left: 14px; color: #7d8590; font-style: italic; }
.gofer .preview { border-left: 2px solid #30363d; padding-left: 14px; color: #8b949e; }
.gofer .shell { background: #161b22; }
.home, .overview, .calendar { padding: 24px; }
.home-title { font-size: 28px; font-weight: 800; letter-spacing: -1px; }
.section-title { font-size: 16px; font-weight: 800; color: @accent; }
.card {
    background: @paper;
    border: 1px solid @line;
    box-shadow: 4px 4px #e9d9d6;
    padding: 16px;
}
.card-title { font-size: 18px; font-weight: 700; }
.purpose, .subtle { font-size: 14px; color: #5d565b; }
.metric-value { font-size: 24px; font-weight: 800; color: @accent; }
.context-bar progressbar { background: @wash; border: 1px solid @line; }
.context-bar progress { background: @accent; }
.danger { background: #b3261e; color: #ffffff; }
.controls button { min-height: 40px; padding: 0 16px; }
.coin-card { padding: 12px; }
.coin-card button { background: transparent; border: none; padding: 0; }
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


def markdown(text):
    """Small terminal Markdown subset. Only our own tags reach Pango."""
    def inline(match):
        token = match[0]
        if token.startswith('`'):
            return f'<span foreground="#a5d6ff" background="#161b22">{token[1:-1]}</span>'
        if token.startswith('**'):
            return f'<b>{token[2:-2]}</b>'
        return f'<i>{token[1:-1]}</i>'

    lines = []
    code = False
    for line in text.split('\n'):
        if line.lstrip().startswith('```'):
            code = not code
            continue
        value = escape(line)
        if code:
            value = f'<span foreground="#a5d6ff" background="#161b22">{value}</span>'
        else:
            value = re.sub(r'`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*', inline, value)
            if heading := re.match(r'^(#{1,6})\s+(.*)', value):
                color = '#58a6ff' if len(heading[1]) == 1 else '#39c5cf'
                value = f'<span foreground="{color}"><b>{heading[2]}</b></span>'
            elif value.startswith('&gt; '):
                value = f'<span foreground="#8b949e"><i>│ {value[5:]}</i></span>'
            else:
                value = re.sub(r'^(\s*)[-*+] ', r'\1<span foreground="#58a6ff">• </span>', value)
        lines.append(value)
    return '\n'.join(lines)


def literal(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def tool_summary(part):
    name, status = part['name'], part['status']
    if status in ('stopped', 'interrupted', 'cancelled', 'canceled', 'background'):
        badge, color = ('↗ background' if status == 'background' else '· stopped'), '#8b949e'
    elif part.get('error') or status in ('failed', 'error'):
        badge, color = '✗', '#f85149'
    elif status in ('completed', 'success', 'done'):
        badge, color = '✓', '#3fb950'
    elif status in ('running', 'pending', 'queued'):
        badge, color = '⟳', '#d29922'
    else:
        badge, color = status or '·', '#8b949e'
    args = part.get('input')
    raw = literal(args) if args is not None else ''
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            pass
    if not isinstance(args, dict):
        args = {}
    tint, detail = '#d29922', raw
    if name in ('shell', 'bash'):
        name, tint, detail = '$', '#39c5cf', args.get('command') or raw
    elif name.startswith(('kt_', 'knowledgetrees.', 'knowledgetrees_')):
        tint = '#39c5cf'
        detail = args.get('address') or args.get('terms') or args.get('question') or raw
    elif name in ('send_message', 'cointos_send_message'):
        name, tint, detail = f"message → {args.get('to', '?')}", '#bc8cff', args.get('text', '')
    elif args.get('path') or args.get('filePath'):
        detail = f"{args.get('pattern', '')} {args.get('path') or args.get('filePath')}".strip()
    return (f'<span foreground="{color}">{escape(badge)}</span> '
            f'<span foreground="{tint}"><b>{escape(name)}</b></span> '
            + escape(' '.join(str(detail)[:140].splitlines())))


def display_name(agent, fallback=''):
    name = agent.get('name') or agent.get('id') or fallback
    if not name:
        return 'Agent'
    if name.startswith(('event_', 'evt_', 'ses_')):
        return 'Agent'
    return name[:1].upper() + name[1:]


def status_label(state):
    if not state:
        return 'Unknown'
    if str(state).lower() == 'refreshing_context':
        return 'Refreshing'
    return str(state).replace('_', ' ').capitalize()


def agent_phase(agent, identity):
    raw = None
    if identity:
        raw = identity.get('actual_phase')
        if identity.get('benched') and raw in ('idle', 'running', 'queued', 'waiting'):
            raw = 'benched'
        elif raw == 'running' and identity.get('engine_phase') == 'prefill':
            raw = 'prefilling'
        elif raw == 'running' and identity.get('engine_phase') == 'decode':
            raw = 'decoding'
    if raw is None:
        raw = agent.get('state') or 'unknown'
    if identity:
        if identity.get('refreshing_context'):
            return 'refreshing_context'
        if int(identity.get('active_children') or 0) > 0 and raw in ('idle', 'waiting', 'queued', 'active', 'ready', 'unknown'):
            return 'running'
    return raw


def model_label(identity, summary):
    backend = identity.get('backend') or ''
    local = ((summary or {}).get('local_models') or {}).get(backend)
    if local:
        return local
    if '/' in backend:
        return backend.split('/', 1)[1]
    return backend or None


def window_type():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk, Pango

    def label(text='', markup=False, **kwargs):
        widget = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                           selectable=True, **kwargs)
        (widget.set_markup if markup else widget.set_text)(text.replace('\0', '�'))
        return widget

    class Transcript(Gtk.Box):
        """One selected execution. Serialize reads independently of chat sends."""
        def __init__(self):
            super().__init__(orientation=Gtk.Orientation.VERTICAL, css_classes=['gofer'])
            controls = Gtk.Box(spacing=12, css_classes=['controls'])
            self.append(controls)
            self.older = Gtk.Button(label='↑ Older')
            self.older.connect('clicked', self.history)
            controls.append(self.older)
            self.status = Gtk.Label(hexpand=True, ellipsize=Pango.EllipsizeMode.END)
            controls.append(self.status)
            self.live = Gtk.ToggleButton(label='● Live')
            self.live.connect('toggled', self.follow)
            controls.append(self.live)
            self.feed = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20,
                                margin_top=16, margin_bottom=16, margin_start=18, margin_end=18)
            self.scroll = Gtk.ScrolledWindow(child=self.feed, vexpand=True,
                                             hscrollbar_policy=Gtk.PolicyType.NEVER)
            self.append(self.scroll)
            self.adj = self.scroll.get_vadjustment()
            self.adj.connect('changed', self.layout)
            self.adj.connect('value-changed', self.scrolled)
            self.timer = self.target = self.pending = None
            self.clear()

        def clear(self):
            while child := self.feed.get_first_child():
                self.feed.remove(child)
            self.rows = {}
            self.execution = self.anchor = None
            self.older.set_sensitive(False)

        def select(self, target):
            if self.timer:
                GLib.source_remove(self.timer)
            self.timer = self.pending = self.target = None
            self.clear()
            self.status.set_text('Loading…')
            self.live.set_active(True)
            self.target = target
            if target:
                self.load()

        def layout(self, adj):
            if self.live.get_active():
                adj.set_value(adj.get_upper())
            elif self.anchor is not None:
                offset, self.anchor = self.anchor, None
                adj.set_value(adj.get_upper() - offset)

        def scrolled(self, adj):
            if self.target and self.rows and self.anchor is None:
                self.live.set_active(adj.get_upper() - adj.get_page_size() - adj.get_value() < 32)

        def follow(self, button):
            button.set_label('● Live' if button.get_active() else '↓ Resume live')
            if button.get_active():
                self.anchor = None
                self.layout(self.adj)
                if self.target and not self.pending and not self.timer:
                    self.load()

        def history(self, *_):
            self.live.set_active(False)
            self.load(min(self.rows))

        def load(self, before=None):
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = None
            self.older.set_sensitive(False)
            query = dict(to=self.target)
            if before is not None:
                query['before'] = before

            def finish(page, error):
                if self.pending is not finish:
                    return  # a different tab or agent owns the view now
                self.pending = None
                if error:
                    self.status.set_text(error)
                elif before is not None and page['execution'] != self.execution:
                    self.status.set_text('Execution changed · resume live')
                elif self.live.get_active() == (before is None):
                    self.render(page, before)
                self.older.set_sensitive(bool(self.rows and min(self.rows)))
                if self.live.get_active():
                    self.timer = GLib.timeout_add(500, tick)

            def tick():
                self.timer = None
                if self.live.get_active():
                    self.load()

            def worker():
                try:
                    page = request('transcript/data?' + urlencode(query))
                except (HTTPException, OSError, ValueError) as exc:
                    reason = ('No retained transcript' if getattr(exc, 'code', None) == 404
                              else f'Transcript unavailable · {exc}')
                    GLib.idle_add(finish, None, reason)
                else:
                    GLib.idle_add(finish, page, None)

            self.pending = finish
            Thread(target=worker, daemon=True).start()

        def render(self, page, before):
            if before is not None:
                if not page['messages'] or page['messages'][-1]['index'] != before - 1:
                    self.status.set_text('History changed · resume live')
                    return
                self.anchor = self.adj.get_upper() - self.adj.get_value()
            elif (self.execution != page['execution'] or
                  self.rows and not page['before'] <= max(self.rows) + 1 <= page['total']):
                self.clear()
            self.execution = page['execution']
            self.status.set_text(f"{page['total']} turns")
            for message in page['messages']:
                index = message['index']
                row, old = self.rows.get(index, (None, None))
                if old == message:
                    continue
                if row is None:
                    row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
                    previous = self.rows[index - 1][0] if index - 1 in self.rows else None
                    self.feed.insert_child_after(row, previous)
                role = message['role']
                row.set_tooltip_text(' · '.join(filter(None, [role, message.get('created')])))
                header = [] if role == 'assistant' else [dict(type='role', text=role)]
                row.set_css_classes([] if not header else ['user' if role == 'user' else 'event'])
                parts = header + message['parts']
                child = row.get_first_child()
                for part in parts:
                    if child is None or child.part != part:
                        opened = None
                        if child is not None and child.part['type'] == part['type']:
                            opened = getattr(child, 'toggle', None)
                        widget = self.part(part, role, opened)
                        widget.part = part
                        if child is None:
                            row.append(widget)
                        else:
                            row.insert_child_after(widget, child)
                            row.remove(child)
                        child = widget
                    child = child.get_next_sibling()
                while child:
                    following = child.get_next_sibling()
                    row.remove(child)
                    child = following
                self.rows[index] = row, message

        def part(self, part, role, previous):
            kind, text = part['type'], part.get('text', '')
            if kind == 'role':
                return label('<span foreground="#58a6ff"><b>you</b></span>' if role == 'user'
                             else f'<span foreground="#bc8cff"><b>{escape(role)}</b></span>', True)
            if kind == 'file':
                return label('Attachment · ' + part['filename'])
            if kind == 'text':
                return label(markdown(text), True) if role == 'assistant' else label(text)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            thought = kind in ('reasoning', 'thinking')
            summary = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
            button = box.toggle = Gtk.ToggleButton(child=summary,
                active=previous.get_active() if previous is not None else thought)
            box.append(button)
            if thought:
                box.add_css_class('thought')
                summary.set_text('Thought')
                body = label(markdown(text), True)
                box.set_visible(bool(text))
            else:
                summary.set_markup(tool_summary(part).replace('\0', '�'))
                body = label(css_classes=['preview'], margin_start=16)
                shell = part['name'] in ('shell', 'bash')
                if shell:
                    body.add_css_class('shell')
                result = part.get('error') or part.get('output')
                if isinstance(result, list) and all(isinstance(i, dict) and isinstance(i.get('text'), str)
                                                    for i in result):
                    result = '\n'.join(i['text'] for i in result)
                preview = literal(result)[:4096] if result is not None else ''
                preview = '\n'.join(preview.splitlines()[:6 if shell else 4])
                title = ' · '.join(str(part[k]) for k in ('name', 'status', 'title') if part.get(k))
                button.set_tooltip_text(title)
            box.append(body)

            def expand(toggle):
                active = toggle.get_active()
                if thought:
                    body.set_visible(active)
                    return
                fields = [title]
                if active:
                    fields.extend(k + '\n' + literal(part[k]) for k in ('input', 'output', 'error')
                                  if part.get(k) is not None)
                body.set_text(('\n'.join(fields) if active else preview).replace('\0', '�'))
                body.set_lines(-1 if active else (6 if shell else 4))
                body.set_ellipsize(Pango.EllipsizeMode.NONE if active else Pango.EllipsizeMode.END)
                body.set_visible(active or bool(preview))

            expand(button)
            button.connect('toggled', expand)
            if not thought:
                button.connect('toggled', self.inspect_tool)
            return box

        def inspect_tool(self, button):
            if button.get_active():
                self.live.set_active(False)

    class Overview(Gtk.ScrolledWindow):
        def __init__(self, hub):
            super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
            self.hub = hub
            self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                               css_classes=['overview'], margin_top=8, margin_bottom=20,
                               margin_start=8, margin_end=8)
            self.set_child(self.box)
            self.target = None
            self.confirm_delete = False

        def clear(self):
            while child := self.box.get_first_child():
                self.box.remove(child)

        def select(self, target):
            self.target = target
            self.confirm_delete = False
            self.render()

        def render(self, *_):
            self.clear()
            target = self.target
            if not target:
                return
            agent = self.hub.agents.get(target) or {}
            identity = self.hub.identities.get(target) or {}
            state = agent_phase(agent, identity)
            context = identity.get('context')
            if isinstance(context, dict) and context.get('limit'):
                used = int(context.get('used') or 0)
                limit = int(context.get('limit') or 0)
                fraction = min(1.0, max(0.0, used / limit)) if limit else 0.0
                meter = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                row = Gtk.Box(spacing=12)
                row.append(label(f'Context {round(fraction * 100)}%', css_classes=['card-title']))
                row.append(label(f'{used:,} / {limit:,} tokens', css_classes=['subtle']))
                meter.append(row)
                bar = Gtk.ProgressBar(fraction=fraction, hexpand=True, css_classes=['context-bar'])
                meter.append(bar)
                self.box.append(meter)
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=['card'])
            state_row = Gtk.Box(spacing=8)
            dot = Gtk.Box(valign=Gtk.Align.CENTER, css_classes=['dot'])
            if state in ('active', 'running', 'refreshing_context'):
                dot.add_css_class(state)
            state_row.append(dot)
            state_row.append(label(f'State: {status_label(state)}', css_classes=['card-title']))
            card.append(state_row)
            model = model_label(identity, self.hub.summary)
            if model:
                card.append(label(f'Model: {model}', css_classes=['subtle']))
            name = display_name(agent, target)
            card.append(label(f'Persistent agent · {name}', css_classes=['subtle']))
            purpose = agent.get('title') or (identity.get('purpose')) or name
            card.append(label(purpose, css_classes=['card-title']))
            last_active = identity.get('last_active')
            if isinstance(last_active, (int, float)):
                card.append(label('Last active ' + datetime.fromtimestamp(last_active).strftime('%d %b at %H:%M'),
                                  css_classes=['subtle']))
            station = (identity.get('station_grants') or {}).get('directory') or identity.get('station')
            if station:
                card.append(label(f'Station: {station}', css_classes=['subtle']))
            counts = identity.get('counts') or {}
            active_children = int(identity.get('active_children') or 0)
            detail = []
            if active_children:
                detail.append(f'{active_children} active child agents')
            if counts.get('pending_deliveries'):
                detail.append(f"{counts['pending_deliveries']} pending deliveries")
            if detail:
                card.append(label(' · '.join(detail), css_classes=['subtle']))
            self.box.append(card)
            controls = Gtk.Box(spacing=10, css_classes=['controls'])
            for action, text in (('resume', 'Resume'), ('pause', 'Pause'), ('stop', 'Stop')):
                button = Gtk.Button(label=text)
                button.connect('clicked', lambda _b, a=action: self.hub.control(a))
                controls.append(button)
            self.box.append(controls)
            children = [row for row in ((self.hub.summary or {}).get('children') or {}).get('items', [])
                        if row.get('parent') == target and row.get('actual_phase') in
                        ('running', 'prefilling', 'decoding', 'queued', 'waiting', 'idle')]
            if children:
                self.box.append(label('Active children', css_classes=['section-title']))
                for child in children:
                    child_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=['card'])
                    title = child.get('title') or child.get('name') or child.get('id')
                    child_box.append(label(title, css_classes=['card-title']))
                    child_box.append(label(status_label(child.get('actual_phase')), css_classes=['subtle']))
                    self.box.append(child_box)
            self.box.append(label('Configure', css_classes=['section-title']))
            if not self.confirm_delete:
                delete = Gtk.Button(label='Delete agent…', css_classes=['danger'])
                delete.connect('clicked', lambda *_: self.ask_delete())
                self.box.append(delete)
            else:
                warning = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['card'])
                warning.append(label('Delete this agent and its dependent jobs? This cannot be undone.',
                                     css_classes=['card-title']))
                row = Gtk.Box(spacing=10, css_classes=['controls'])
                cancel = Gtk.Button(label='Cancel')
                cancel.connect('clicked', lambda *_: self.cancel_delete())
                confirm = Gtk.Button(label='Delete agent and jobs', css_classes=['danger'])
                confirm.connect('clicked', lambda *_: self.confirm_agent_delete())
                row.append(cancel)
                row.append(confirm)
                warning.append(row)
                self.box.append(warning)

        def ask_delete(self):
            self.confirm_delete = True
            self.render()

        def cancel_delete(self):
            self.confirm_delete = False
            self.render()

        def confirm_agent_delete(self):
            self.confirm_delete = False
            self.hub.delete_agent()

    class Calendar(Gtk.ScrolledWindow):
        def __init__(self, hub):
            super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
            self.hub = hub
            self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                               css_classes=['calendar'], margin_top=8, margin_bottom=20,
                               margin_start=8, margin_end=8)
            self.set_child(self.box)
            self.target = None

        def clear(self):
            while child := self.box.get_first_child():
                self.box.remove(child)

        def select(self, target):
            self.target = target
            self.render()

        def render(self, *_):
            self.clear()
            target = self.target
            if not target:
                return
            agent = self.hub.agents.get(target) or {}
            name = display_name(agent, target)
            schedules = [
                row for row in ((self.hub.summary or {}).get('schedules') or [])
                if row.get('owner_id') == target and row.get('enabled', True)
                and not row.get('finished') and isinstance(row.get('next_due'), (int, float))
            ]
            schedules.sort(key=lambda row: row['next_due'])
            if not schedules:
                empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=24)
                empty.append(label('Nothing scheduled', css_classes=['card-title']))
                empty.append(label(f'No upcoming tasks for {name}.', css_classes=['subtle']))
                self.box.append(empty)
                return
            groups = defaultdict(list)
            for row in schedules:
                groups[datetime.fromtimestamp(row['next_due']).strftime('%a %d %b %Y')].append(row)
            for day, rows in groups.items():
                self.box.append(label(day, css_classes=['section-title']))
                for row in rows:
                    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=['card'])
                    card.append(label(row.get('purpose') or row.get('label') or row.get('id'), css_classes=['card-title']))
                    card.append(label(datetime.fromtimestamp(row['next_due']).strftime('%H:%M'),
                                      css_classes=['subtle']))
                    card.append(label(row.get('label') or 'Timer', css_classes=['subtle']))
                    self.box.append(card)

    class Hub(Gtk.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="CointOS Hub", icon_name="org.cointos.Hub", default_width=1120, default_height=720)
            self.target = None
            self.drafts = {}
            self.pending = {}
            self.agents = {}
            self.summary = {}
            self.identities = {}
            self.visible = []
            self.stream = ChatStream(GLib.idle_add, self.receive)
            self.connect("close-request", self.close_stream)
            self.busy = False
            header = Gtk.HeaderBar()
            refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh snapshot and reconnect")
            refresh.connect("clicked", lambda *_: self.refresh())
            header.pack_end(refresh)
            self.set_titlebar(header)
            self.split = Gtk.Paned(position=320, shrink_start_child=False)
            self.set_child(self.split)
            self.nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["sidebar"])
            self.sidebar_title = Gtk.Label(label="CointOS", xalign=0, css_classes=["heading"])
            sidebar.append(self.sidebar_title)
            self.search = Gtk.SearchEntry(placeholder_text="Find an agent")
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
            self.pages = Gtk.Stack(vexpand=True)
            self.tabs = Gtk.StackSwitcher(stack=self.pages, visible=False)
            page.append(self.tabs)

            self.home = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
            home_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, css_classes=['home'])
            self.home.set_child(home_box)
            home_box.append(label('CointOS', css_classes=['home-title']))
            home_box.append(label('Choose an agent for Chat, Transcript, Overview and Calendar.',
                                  css_classes=['subtle']))
            self.home_rates = Gtk.Box(spacing=12)
            home_box.append(self.home_rates)
            home_box.append(label('Coins', css_classes=['section-title']))
            self.home_coins = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            home_box.append(self.home_coins)

            self.chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.transcript = Transcript()
            self.overview = Overview(self)
            self.calendar = Calendar(self)
            self.pages.add_titled(self.chat, 'chat', 'Chat')
            self.pages.add_titled(self.transcript, 'transcript', 'Transcript')
            self.pages.add_titled(self.overview, 'overview', 'Overview')
            self.pages.add_titled(self.calendar, 'calendar', 'Calendar')
            self.pages.connect('notify::visible-child', self.switch_page)
            self.content = Gtk.Label(xalign=0, yalign=0, selectable=True, wrap=True,
                                     wrap_mode=Pango.WrapMode.WORD_CHAR)
            self.timeline = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                                    margin_top=20, margin_bottom=20, margin_start=16, margin_end=20)
            self.timeline.append(self.content)
            self.bubbles = {}
            self.scroll = Gtk.ScrolledWindow(child=self.timeline, vexpand=True,
                                               hscrollbar_policy=Gtk.PolicyType.NEVER)
            self.chat.append(self.scroll)
            self.follow = False
            adj = self.scroll.get_vadjustment()
            adj.connect("changed", lambda *_: self.scroll_to_end() if self.follow else None)
            adj.connect("value-changed", self.scrolled)
            self.more = Gtk.Button(visible=False)
            self.more.connect("clicked", self.scroll_to_end)
            self.chat.append(self.more)
            page.append(self.pages)
            page.append(self.home)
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
            self.send_button = Gtk.Button(label="Send", valign=Gtk.Align.CENTER)
            self.send_button.connect("clicked", lambda *_: self.send())
            self.composer.append(self.send_button)
            page.append(self.composer)
            self.refresh()

        def close_stream(self, *_):
            self.stream.select(None)
            self.transcript.select(None)
            self.overview.select(None)
            self.calendar.select(None)
            self.target = None

        def switch_page(self, *_):
            viewing = self.pages.get_visible_child()
            self.transcript.select(self.target if viewing == self.transcript else None)
            if self.target and viewing == self.overview:
                self.overview.select(self.target)
            elif not self.target:
                self.overview.select(None)
            if self.target and viewing == self.calendar:
                self.calendar.select(self.target)
            elif not self.target:
                self.calendar.select(None)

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
                summary = request("data?fresh=1")
                try:
                    return summary, request("chat/agents")
                except OSError:
                    return summary, None

            def render(result):
                self.summary, roster = result
                self.identities = {item['id']: item for item in self.summary.get('identities', [])}
                self.roster(roster or [])
                self.update_home()
                if self.target in self.rows:
                    self.select(self.target)
                else:
                    self.select(None)
                if roster is None:
                    self.status.set_text("Directory unavailable · snapshot loaded.")

            self.run_request(load, render, "Refresh failed · any previous snapshot is stale")

        def roster(self, agents):
            while child := self.nav.get_first_child():
                self.nav.remove(child)
            self.rows.clear()
            self.agents = {a["id"]: a for a in agents}
            self.visible = [agent for agent, _depth in branches(agents)
                            if not agent.get("temporary") and not agent.get("archived")]
            for agent in self.visible:
                self.link(agent)
            self.filter_rows()

        def link(self, agent):
            target = agent['id']
            name = display_name(agent, target)
            row = Gtk.Box(spacing=10, margin_top=5, margin_bottom=5)
            row.append(Gtk.Label(label=name[:1].upper(), css_classes=["avatar"]))
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            row.append(labels)
            labels.append(Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END))
            identity = self.identities.get(target) or {}
            state = agent_phase(agent, identity)
            status = Gtk.Box(spacing=6)
            dot = Gtk.Box(valign=Gtk.Align.CENTER, css_classes=["dot"])
            if state in ("active", "running", "refreshing_context"):
                dot.add_css_class(state)
            status.append(dot)
            detail = status_label(state)
            active = int(identity.get('active_children') or 0)
            if active:
                detail += f" · {active} active"
            status.append(Gtk.Label(label=detail, xalign=0, ellipsize=Pango.EllipsizeMode.END,
                                    css_classes=["detail"]))
            labels.append(status)
            purpose = agent.get('title') or identity.get('purpose') or ''
            terms = [name, target, purpose or '', detail]
            button = Gtk.Button(child=row, tooltip_text=purpose or name, css_classes=["flat"])
            button.connect("clicked", lambda *_: self.select(target))
            self.nav.append(button)
            self.rows[target] = button, " ".join(terms).casefold()
            if self.target == target:
                button.add_css_class("selected-chat")

        def filter_rows(self, *_):
            query = self.search.get_text().strip().casefold()
            for button, terms in self.rows.values():
                button.set_visible(query in terms)

        def update_home(self):
            while child := self.home_rates.get_first_child():
                self.home_rates.remove(child)
            while child := self.home_coins.get_first_child():
                self.home_coins.remove(child)
            telemetry = self.summary.get('telemetry') or {}
            host = telemetry.get('host') or {}
            metrics = []
            gpu = host.get('gpu_busy_percent')
            if isinstance(gpu, (int, float)):
                metrics.append((f'{gpu:.0f}%', 'GPU busy'))
            available = host.get('ram_available_bytes')
            if isinstance(available, (int, float)):
                metrics.append((f'{available / (1 << 30):.1f} GiB', 'RAM available'))
            tps = None
            generation = telemetry.get('local_generation') or {}
            if isinstance(generation.get('tps'), (int, float)):
                tps = generation['tps']
            else:
                throughput = telemetry.get('generation') or {}
                tps = throughput.get('live_ewma_tps') or throughput.get('native_chunk_tps')
            if isinstance(tps, (int, float)):
                metrics.append((f'{tps:.1f} tok/s', 'Decode'))
            for value, caption in metrics:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, css_classes=['card'],
                               hexpand=True)
                card.append(label(value, css_classes=['metric-value']))
                card.append(label(caption, css_classes=['subtle']))
                self.home_rates.append(card)
            for agent in self.visible:
                identity = self.identities.get(agent['id']) or {}
                name = display_name(agent, agent['id'])
                state = agent_phase(agent, identity)
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=['card', 'coin-card'])
                button = Gtk.Button(child=card)
                button.connect('clicked', lambda _b, target=agent['id']: self.select(target))
                card.append(label(name, css_classes=['card-title']))
                purpose = agent.get('title') or identity.get('purpose')
                if purpose:
                    card.append(label(purpose, css_classes=['subtle']))
                card.append(label(status_label(state), css_classes=['subtle']))
                self.home_coins.append(button)

        def render_messages(self, messages):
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
            if target in self.rows:
                self.rows[target][0].add_css_class("selected-chat")
            self.target = target
            self.tabs.set_visible(bool(target))
            self.pages.set_visible(bool(target))
            self.home.set_visible(not target)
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
                self.pages.set_visible_child(self.chat)
                self.transcript.select(None)
                self.overview.select(None)
                self.calendar.select(None)
                self.heading.set_text("CointOS")
                self.heading.set_tooltip_text(None)
                self.status.set_text("Select an agent to open Chat, Transcript, Overview and Calendar.")
                self.update_home()
                return
            self.stream.select(target)
            if self.pages.get_visible_child() in (self.overview,):
                self.overview.select(target)
            elif self.pages.get_visible_child() in (self.calendar,):
                self.calendar.select(target)
            else:
                self.overview.select(target)
                self.calendar.select(target)
            self.switch_page()
            self.show_agent()
            self.live.set_text(self.agent_status + " · Connecting…")
            self.status.set_text("Enter sends · Shift+Enter adds a line.")
            self.entry.grab_focus()

        def show_agent(self):
            if self.target is None:
                return
            agent = self.agents.get(self.target, {'id': self.target, 'name': self.target, 'state': 'unknown'})
            identity = self.identities.get(self.target) or {}
            name = display_name(agent, self.target)
            self.heading.set_text(name)
            self.heading.set_tooltip_text(agent.get('title') or self.target)
            self.agent_status = status_label(agent_phase(agent, identity))

        def control(self, action):
            target = self.target
            if not target:
                return
            operation = uuid4().hex

            def work():
                return request(f'identities/{target}/{action}', {'id': operation})

            def done(result):
                self.status.set_text(f'{action.title()} sent' + (f" · {result.get('state') or result.get('phase') or ''}" if isinstance(result, dict) else ''))
                self.refresh()

            self.run_request(work, done, f'{action.title()} failed')

        def delete_agent(self):
            target = self.target
            if not target:
                return
            operation = uuid4().hex

            def work():
                return request(f'identities/{target}/delete', {'id': operation})

            def done(_result):
                self.status.set_text(f'{display_name(self.agents.get(target, {}), target)} deleted.')
                self.target = None
                self.refresh()

            self.run_request(work, done, 'Delete failed')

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
                if self.target in self.rows:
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
