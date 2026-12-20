#!/usr/bin/env python3
"""
Ollama Code - a Claude Code-style terminal chat for local Ollama models,
in light gray + purple.

    pip install textual httpx
    python ollama_code.py

Type "/" to open the command menu.   Esc interrupts a reply.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path

import httpx
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import Button, Input, Label, Markdown, OptionList, Static, TextArea
from textual.widgets.option_list import Option

# --------------------------------------------------------------------------- #
# palette
# --------------------------------------------------------------------------- #

PURPLE = "#7c3aed"
PURPLE_DEEP = "#4c1d95"
PURPLE_SOFT = "#a78bfa"
GRAY_TEXT = "#6b6385"
GRAY_DIM = "#9a93b3"
RED = "#dc2626"
GREEN = "#16a34a"

THEME = Theme(
    name="lavender-gray",
    primary=PURPLE,
    secondary=PURPLE_SOFT,
    accent="#8b5cf6",
    warning="#d97706",
    error=RED,
    success=GREEN,
    foreground="#2b2b33",
    background="#f0f0f3",
    surface="#e6e4ee",
    panel="#dcd8e8",
    dark=False,
)

# --------------------------------------------------------------------------- #
# storage
# --------------------------------------------------------------------------- #

DATA_DIR = Path.home() / ".ollama-code"
SESS_DIR = DATA_DIR / "sessions"
CONFIG_FILE = DATA_DIR / "config.json"
HIST_FILE = DATA_DIR / "history.json"
OLD_CONFIG = Path.home() / ".ollama-tui" / "config.json"

DEFAULT_CONFIG = {
    "host": "http://localhost:11434",
    "model": "",
    "temperature": 0.7,
    "num_ctx": 4096,
    "system": "",
    "show_thinking": False,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    for path in (OLD_CONFIG, CONFIG_FILE):
        try:
            cfg.update(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def load_history() -> list[str]:
    try:
        return json.loads(HIST_FILE.read_text(encoding="utf-8"))[-200:]
    except Exception:
        return []


def save_history(items: list[str]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    HIST_FILE.write_text(json.dumps(items[-200:]), encoding="utf-8")


def load_sessions() -> list[dict]:
    SESS_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for p in SESS_DIR.glob("*.json"):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            continue
    out.sort(key=lambda c: c.get("updated", 0), reverse=True)
    return out


def save_session(chat: dict) -> None:
    SESS_DIR.mkdir(parents=True, exist_ok=True)
    chat["updated"] = time.time()
    (SESS_DIR / f"{chat['id']}.json").write_text(
        json.dumps(chat, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def new_session(model: str) -> dict:
    return {
        "id": uuid.uuid4().hex[:12],
        "title": "New chat",
        "model": model,
        "messages": [],
        "updated": time.time(),
    }


def rel_time(ts: float) -> str:
    d = max(0, time.time() - ts)
    if d < 60:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)}m ago"
    if d < 86400:
        return f"{int(d // 3600)}h ago"
    return f"{int(d // 86400)}d ago"


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

COMMANDS = [
    ("/help", "Show commands and shortcuts", False),
    ("/model", "Switch model", False),
    ("/resume", "Resume a past conversation", False),
    ("/clear", "Clear the conversation and start fresh", False),
    ("/config", "Open settings (host, temperature, context, system prompt)", False),
    ("/system", "Set the system prompt", True),
    ("/temp", "Set temperature (0 - 2)", True),
    ("/think", "Toggle showing the model's thinking", False),
    ("/copy", "Copy the last reply to the clipboard", False),
    ("/pull", "Download a model from Ollama", True),
    ("/exit", "Quit", False),
]
CMD_ARG = {name: takes for name, _, takes in COMMANDS}

SPINNER = "✻✽✶✳✢·✢✳✶✽"
VERBS = [
    "Pondering", "Brewing", "Sparkling", "Conjuring", "Noodling",
    "Percolating", "Daydreaming", "Simmering", "Whirring", "Mulling",
]


def make_note(text: str, style: str = GRAY_TEXT) -> Text:
    lines = text.split("\n")
    t = Text()
    for i, line in enumerate(lines):
        t.append("  ⎿  " if i == 0 else "     ", style=GRAY_DIM)
        t.append(line, style=style)
        if i < len(lines) - 1:
            t.append("\n")
    return t


def split_think(content: str, thinking: str) -> tuple[str, str]:
    """Separate <think>…</think> blocks (or a thinking field) from the answer."""
    think, ans = thinking, content
    if "<think>" in ans:
        pre, _, rest = ans.partition("<think>")
        if "</think>" in rest:
            t, _, post = rest.partition("</think>")
            think += t
            ans = pre + post
        else:
            think += rest
            ans = pre
    elif "</think>" in ans:  # some models omit the opening tag
        t, _, post = ans.partition("</think>")
        think += t
        ans = post
    return think.strip(), ans.lstrip("\n")


# --------------------------------------------------------------------------- #
# widgets
# --------------------------------------------------------------------------- #


class PromptBox(TextArea):
    """Enter sends. Ctrl+J / Alt+Enter = newline. Handles slash menu + history."""

    class Submitted(Message):
        def __init__(self, text: str) -> None:
            self.text = text
            super().__init__()

    @staticmethod
    def _eat(event: events.Key) -> None:
        event.stop()
        event.prevent_default()

    async def _on_key(self, event: events.Key) -> None:
        app = self.app
        key = event.key

        if getattr(app, "slash_open", False):
            if key == "up":
                self._eat(event)
                app.slash_move(-1)
                return
            if key == "down":
                self._eat(event)
                app.slash_move(1)
                return
            if key == "tab":
                self._eat(event)
                app.slash_complete()
                return
            if key == "enter":
                self._eat(event)
                await app.slash_accept()
                return
            if key == "escape":
                self._eat(event)
                app.hide_slash()
                return

        if key == "enter":
            self._eat(event)
            self.post_message(self.Submitted(self.text))
            return
        if key in ("ctrl+j", "alt+enter", "shift+enter"):
            self._eat(event)
            self.insert("\n")
            return
        if key == "up" and self.cursor_location[0] == 0:
            if app.history_nav(-1):
                self._eat(event)
                return
        if key == "down" and self.cursor_location[0] >= self.document.line_count - 1:
            if app.history_nav(1):
                self._eat(event)
                return
        await super()._on_key(event)


class UserMsg(Static):
    def __init__(self, text: str) -> None:
        t = Text()
        t.append("> ", style=f"bold {PURPLE}")
        t.append(text)
        super().__init__(t, classes="user")


class Note(Static):
    def __init__(self, text: str, style: str = GRAY_TEXT) -> None:
        super().__init__(make_note(text, style), classes="note")

    def set(self, text: str, style: str = GRAY_TEXT) -> None:
        self.update(make_note(text, style))


class AssistantMsg(Horizontal):
    def __init__(self, model: str, think: str = "", answer: str = "", show_think: bool = False) -> None:
        super().__init__(classes="ai")
        self.model_name = model
        self._think = think
        self._answer = answer
        self._show = show_think
        self._stats = ""

    def compose(self) -> ComposeResult:
        yield Static("●", classes="bullet")
        with Vertical(classes="ai-body"):
            yield Static("", classes="think")
            yield Markdown("", classes="ai-text")
            yield Static("", classes="stats")

    def on_mount(self) -> None:
        self._apply()

    def set_content(self, think: str, answer: str, show_think: bool) -> None:
        self._think, self._answer, self._show = think, answer, show_think
        if self.is_mounted:
            self._apply()

    def set_stats(self, text: str) -> None:
        self._stats = text
        if self.is_mounted:
            self._apply()

    def _apply(self) -> None:
        try:
            th = self.query_one(".think", Static)
            show = self._show and bool(self._think)
            th.display = show
            if show:
                th.update(Text("✻ Thinking…\n" + self._think, style=f"italic {GRAY_DIM}"))
            md = self.query_one(".ai-text", Markdown)
            md.display = bool(self._answer)
            md.update(self._answer)
            st = self.query_one(".stats", Static)
            st.display = bool(self._stats)
            st.update(Text(self._stats, style=GRAY_DIM))
        except Exception:
            pass


class PickerScreen(ModalScreen):
    """A small centered menu: arrows to move, Enter to choose, Esc to cancel."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, options: list[Option], highlight: int = 0) -> None:
        super().__init__()
        self._title = title
        self._options = options
        self._highlight = highlight

    def compose(self) -> ComposeResult:
        with Vertical(id="picker"):
            yield Label(self._title, id="picker-title")
            yield OptionList(*self._options, id="picker-list")
            yield Label("↑↓ select · Enter confirm · Esc cancel", id="picker-hint")

    def on_mount(self) -> None:
        ol = self.query_one("#picker-list", OptionList)
        ol.highlighted = self._highlight
        ol.focus()

    @on(OptionList.OptionSelected)
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SettingsScreen(ModalScreen):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, cfg: dict) -> None:
        super().__init__()
        self.cfg = cfg

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("⚙  Settings", id="dialog-title")
            yield Label("Ollama host", classes="field")
            yield Input(self.cfg["host"], id="s-host")
            yield Label("Temperature  (0 – 2)", classes="field")
            yield Input(str(self.cfg["temperature"]), id="s-temp")
            yield Label("Context window  (num_ctx)", classes="field")
            yield Input(str(self.cfg["num_ctx"]), id="s-ctx")
            yield Label("System prompt", classes="field")
            yield TextArea(self.cfg["system"], id="s-system")
            with Horizontal(id="dialog-buttons"):
                yield Button("Cancel", id="s-cancel")
                yield Button("Save", id="s-save", variant="primary")

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#s-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#s-save")
    def _save(self) -> None:
        def num(widget_id: str, cast, default):
            try:
                return cast(self.query_one(widget_id, Input).value)
            except ValueError:
                return default

        self.dismiss(
            {
                "host": self.query_one("#s-host", Input).value.strip().rstrip("/")
                or DEFAULT_CONFIG["host"],
                "temperature": num("#s-temp", float, self.cfg["temperature"]),
                "num_ctx": num("#s-ctx", int, self.cfg["num_ctx"]),
                "system": self.query_one("#s-system", TextArea).text.strip(),
            }
        )


# --------------------------------------------------------------------------- #
# app
# --------------------------------------------------------------------------- #


class OllamaCode(App):
    TITLE = "Ollama Code"

    CSS = f"""
    Screen {{ background: #f0f0f3; color: #2b2b33; }}

    /* ---- transcript ---- */
    #transcript {{ height: 1fr; padding: 0 1;
                   scrollbar-color: {PURPLE_SOFT}; scrollbar-background: #e6e4ee; }}
    #welcome {{ width: 66; height: auto; border: round {PURPLE};
                padding: 0 1; margin: 1 1 0 1; }}
    #tips {{ height: auto; padding: 1 3 0 3; color: {GRAY_TEXT}; }}

    .user {{ width: 100%; height: auto; background: #e3e0ec; color: #2b2b33;
             padding: 0 1; margin: 1 0 0 0; }}
    .ai {{ height: auto; width: 100%; margin: 1 0 0 0; }}
    .bullet {{ width: 3; color: {PURPLE}; text-style: bold; padding-left: 1; }}
    .ai-body {{ height: auto; width: 1fr; }}
    .think {{ height: auto; padding: 0 0 1 0; }}
    .ai-text {{ background: transparent; margin: 0; padding: 0; }}
    .stats {{ height: auto; }}
    .note {{ height: auto; width: 100%; margin: 1 0 0 0; }}

    /* ---- bottom area ---- */
    #bottom {{ height: auto; background: #f0f0f3; }}
    #activity {{ height: 1; padding: 0 2; }}
    #input-box {{ height: auto; margin: 0 1; padding: 0 1; background: #ffffff;
                  border: round #b9aee0; }}
    #input-box:focus-within {{ border: round {PURPLE}; }}
    #chevron {{ width: 2; color: {PURPLE}; text-style: bold; }}
    #prompt {{ height: auto; min-height: 1; max-height: 8; padding: 0;
               border: none; background: transparent; color: #2b2b33; }}
    #prompt:focus {{ border: none; background: transparent; }}
    #prompt .text-area--cursor-line {{ background: transparent; }}
    #prompt .text-area--placeholder {{ color: #b3acc9; }}

    #slash {{ display: none; height: auto; max-height: 9; margin: 0 2;
              background: #f0f0f3; border: none; padding: 0;
              scrollbar-size-vertical: 1; }}
    #slash > .option-list--option-highlighted {{ background: #ddd6fe; color: {PURPLE_DEEP}; }}
    #slash > .option-list--option-hover {{ background: #ebe6fb; }}

    #statusbar {{ height: 1; padding: 0 2; }}
    #status-left {{ width: 1fr; color: {GRAY_DIM}; }}
    #status-right {{ width: auto; }}

    /* ---- picker ---- */
    PickerScreen {{ align: center middle; background: #2b2b3355; }}
    #picker {{ width: 64; height: auto; max-height: 80%; background: #f7f6fa;
               border: round {PURPLE}; padding: 1 2; }}
    #picker-title {{ color: {PURPLE}; text-style: bold; padding-bottom: 1; }}
    #picker-list {{ height: auto; max-height: 16; background: #f7f6fa; border: none; padding: 0; }}
    #picker-list > .option-list--option-highlighted {{ background: {PURPLE}; color: #ffffff; }}
    #picker-list > .option-list--option-hover {{ background: #ebe6fb; }}
    #picker-hint {{ color: {GRAY_DIM}; padding-top: 1; }}

    /* ---- settings ---- */
    SettingsScreen {{ align: center middle; background: #2b2b3355; }}
    #dialog {{ width: 70; height: auto; max-height: 90%; background: #f7f6fa;
               border: round {PURPLE}; padding: 1 2; }}
    #dialog-title {{ color: {PURPLE}; text-style: bold; padding-bottom: 1; }}
    .field {{ color: {GRAY_TEXT}; margin-top: 1; }}
    #dialog Input {{ background: #ffffff; color: #2b2b33; border: tall #c4b5fd; }}
    #dialog Input:focus {{ border: tall {PURPLE}; }}
    #s-system {{ height: 8; background: #ffffff; color: #2b2b33; border: tall #c4b5fd; }}
    #s-system:focus {{ border: tall {PURPLE}; }}
    #dialog-buttons {{ height: 3; margin-top: 1; align-horizontal: right; }}
    #dialog-buttons Button {{ margin-left: 1; background: #ddd6fe; color: {PURPLE_DEEP};
                              border: none; }}
    #dialog-buttons Button.-primary {{ background: {PURPLE}; color: #ffffff; }}
    """

    BINDINGS = [
        Binding("f2", "pick_model", "Model", show=False),
        Binding("alt+p", "pick_model", "Model", show=False),
        Binding("ctrl+r", "resume", "Resume", show=False),
        Binding("ctrl+n", "clear", "Clear", show=False),
        Binding("ctrl+t", "toggle_think", "Thinking", show=False),
        Binding("ctrl+y", "copy_last", "Copy", show=False),
        Binding("f3", "config", "Settings", show=False),
        Binding("escape", "interrupt", "Interrupt", show=False),
        Binding("ctrl+q", "quit", "Quit", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.cfg = load_config()
        self.chat: dict | None = None
        self.models: list[str] = []
        self.online = True
        self.generating = False
        self.gen_start = 0.0
        self.gen_tokens = 0
        self.gen_phase = "write"
        self._gen_worker = None
        self._act_clear = True
        self.slash_open = False
        self.history = load_history()
        self.hist_i = len(self.history)
        self.hist_draft = ""

    # ------------------------------------------------------------------ #
    # layout
    # ------------------------------------------------------------------ #
    def compose(self) -> ComposeResult:
        yield VerticalScroll(id="transcript")
        with Vertical(id="bottom"):
            yield Static("", id="activity")
            with Horizontal(id="input-box"):
                yield Static(">", id="chevron")
                yield PromptBox(
                    id="prompt",
                    placeholder='Try "explain how a hash map works"',
                    soft_wrap=True,
                    show_line_numbers=False,
                )
            yield OptionList(id="slash")
            with Horizontal(id="statusbar"):
                yield Static("", id="status-left")
                yield Static("", id="status-right")

    async def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = "lavender-gray"
        await self.reset_transcript()
        self.refresh_status()
        self.query_one("#prompt").focus()
        self.set_interval(0.1, self._tick)
        self.load_models()

    # ------------------------------------------------------------------ #
    # transcript helpers
    # ------------------------------------------------------------------ #
    def welcome_text(self) -> Text:
        t = Text()
        t.append("✻ ", style=f"bold {PURPLE}")
        t.append("Welcome to ", style="bold")
        t.append("Ollama Code", style=f"bold {PURPLE}")
        t.append("!\n\n")
        t.append("  /help for help, /model to change model\n\n", style=GRAY_TEXT)
        t.append(f"  model: {self.cfg['model'] or '(none yet)'}\n", style=GRAY_DIM)
        t.append(f"  host:  {self.cfg['host']}\n", style=GRAY_DIM)
        t.append(f"  cwd:   {os.getcwd()}", style=GRAY_DIM)
        return t

    TIPS = (
        "Tips for getting started:\n\n"
        " 1. Just type to chat with your local model\n"
        " 2. Type / to browse commands, F2 to switch model\n"
        " 3. Esc interrupts a reply, ↑ recalls earlier prompts"
    )

    async def reset_transcript(self) -> None:
        box = self.query_one("#transcript", VerticalScroll)
        await box.remove_children()
        await box.mount(
            Static(self.welcome_text(), id="welcome"),
            Static(self.TIPS, id="tips", markup=False),
        )

    def scroll_bottom(self) -> None:
        box = self.query_one("#transcript", VerticalScroll)
        box.call_after_refresh(box.scroll_end, animate=False)

    def add_note(self, text: str, style: str = GRAY_TEXT) -> Note:
        note = Note(text, style)
        self.query_one("#transcript", VerticalScroll).mount(note)
        self.scroll_bottom()
        return note

    def refresh_status(self) -> None:
        right = Text()
        if not self.online:
            right.append("⚠ ollama offline   ", style=RED)
        right.append("◆ ", style=PURPLE)
        right.append(self.cfg["model"] or "no model", style=f"bold {PURPLE_DEEP}")
        right.append(
            f"   ctx {self.cfg['num_ctx']} · temp {self.cfg['temperature']}",
            style=GRAY_DIM,
        )
        self.query_one("#status-right", Static).update(right)
        think = "on" if self.cfg["show_thinking"] else "off"
        self.query_one("#status-left", Static).update(
            Text(f"/ for commands · ? for shortcuts · thinking {think}")
        )
        try:
            self.query_one("#welcome", Static).update(self.welcome_text())
        except Exception:
            pass

    # spinner / activity line
    def _tick(self) -> None:
        line = self.query_one("#activity", Static)
        if not self.generating:
            if not self._act_clear:
                line.update("")
                self._act_clear = True
            return
        self._act_clear = False
        el = time.monotonic() - self.gen_start
        ch = SPINNER[int(el * 8) % len(SPINNER)]
        verb = "Thinking" if self.gen_phase == "think" else VERBS[int(el / 3) % len(VERBS)]
        line.update(
            Text.assemble(
                (f" {ch} ", f"bold {PURPLE}"),
                (f"{verb}… ", PURPLE),
                (f"({int(el)}s · ↓ {self.gen_tokens} tokens · esc to interrupt)", GRAY_DIM),
            )
        )

    # ------------------------------------------------------------------ #
    # models
    # ------------------------------------------------------------------ #
    @work(exclusive=True, group="models")
    async def load_models(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                r = await client.get(f"{self.cfg['host']}/api/tags")
                r.raise_for_status()
                names = sorted(m["name"] for m in r.json().get("models", []))
        except Exception as e:
            self.online = False
            self.refresh_status()
            self.add_note(f"Couldn't reach Ollama at {self.cfg['host']} ({e})", RED)
            return
        self.online = True
        self.models = names
        if names and self.cfg["model"] not in names:
            self.cfg["model"] = names[0]
            save_config(self.cfg)
        if not names:
            self.add_note("No models installed yet. Try  /pull llama3.2", "#d97706")
        self.refresh_status()

    def set_model(self, name: str) -> None:
        self.cfg["model"] = name
        save_config(self.cfg)
        if self.chat is not None:
            self.chat["model"] = name
        self.refresh_status()
        self.add_note(f"Set model to {name}")

    def action_pick_model(self) -> None:
        if not self.models:
            self.add_note("No models loaded. Is Ollama running? (try /pull <name>)", "#d97706")
            return
        opts, hi = [], 0
        for i, m in enumerate(self.models):
            cur = m == self.cfg["model"]
            if cur:
                hi = i
            opts.append(
                Option(
                    Text.assemble(
                        ("✔ " if cur else "  ", PURPLE),
                        (m, "bold" if cur else ""),
                    ),
                    id=m,
                )
            )

        def done(choice) -> None:
            if choice:
                self.set_model(choice)
            self.query_one("#prompt").focus()

        self.push_screen(PickerScreen("Select model", opts, hi), done)

    # ------------------------------------------------------------------ #
    # slash menu
    # ------------------------------------------------------------------ #
    @on(TextArea.Changed, "#prompt")
    def _prompt_changed(self, event: TextArea.Changed) -> None:
        text = event.text_area.text
        if text.startswith("/") and " " not in text and "\n" not in text:
            matches = [c for c in COMMANDS if c[0].startswith(text.lower())]
            if matches:
                ol = self.query_one("#slash", OptionList)
                ol.clear_options()
                ol.add_options(
                    [
                        Option(
                            Text.assemble(
                                (name.ljust(10), f"bold {PURPLE}"), (desc, GRAY_TEXT)
                            ),
                            id=name,
                        )
                        for name, desc, _ in matches
                    ]
                )
                ol.highlighted = 0
                ol.display = True
                self.slash_open = True
                return
        self.hide_slash()

    def hide_slash(self) -> None:
        self.slash_open = False
        self.query_one("#slash", OptionList).display = False

    def slash_move(self, delta: int) -> None:
        ol = self.query_one("#slash", OptionList)
        if delta > 0:
            ol.action_cursor_down()
        else:
            ol.action_cursor_up()

    def _slash_choice(self) -> str:
        ol = self.query_one("#slash", OptionList)
        return ol.get_option_at_index(ol.highlighted or 0).id

    def slash_complete(self) -> None:
        name = self._slash_choice()
        prompt = self.query_one("#prompt", PromptBox)
        prompt.load_text(name + (" " if CMD_ARG.get(name) else ""))
        prompt.move_cursor(prompt.document.end)
        self.hide_slash()

    async def slash_accept(self) -> None:
        name = self._slash_choice()
        prompt = self.query_one("#prompt", PromptBox)
        if CMD_ARG.get(name):
            self.slash_complete()
            return
        prompt.clear()
        self.hide_slash()
        await self.run_command(name)

    # ------------------------------------------------------------------ #
    # history (↑ / ↓)
    # ------------------------------------------------------------------ #
    def history_nav(self, direction: int) -> bool:
        if not self.history:
            return False
        prompt = self.query_one("#prompt", PromptBox)
        new = self.hist_i + direction
        if new < 0 or new > len(self.history):
            return False
        if self.hist_i == len(self.history):
            self.hist_draft = prompt.text
        self.hist_i = new
        text = self.hist_draft if new == len(self.history) else self.history[new]
        prompt.load_text(text)
        prompt.move_cursor(prompt.document.end)
        return True

    # ------------------------------------------------------------------ #
    # submit / commands
    # ------------------------------------------------------------------ #
    @on(PromptBox.Submitted)
    async def _submit(self, event: PromptBox.Submitted) -> None:
        text = event.text.strip()
        if not text:
            return
        prompt = self.query_one("#prompt", PromptBox)

        if text == "?" or text.startswith("/"):
            prompt.clear()
            await self.run_command("/help" if text == "?" else text)
            return
        if self.generating:
            self.add_note("Still generating. Press Esc to interrupt first.", "#d97706")
            return
        if not self.cfg["model"]:
            self.add_note("No model selected. Press F2 or use /model.", "#d97706")
            return

        prompt.clear()
        self.history.append(text)
        self.hist_i = len(self.history)
        save_history(self.history)

        if self.chat is None:
            self.chat = new_session(self.cfg["model"])
        if not self.chat["messages"]:
            self.chat["title"] = text.replace("\n", " ")[:50]
        self.chat["model"] = self.cfg["model"]
        self.chat["messages"].append({"role": "user", "content": text})
        save_session(self.chat)

        box = self.query_one("#transcript", VerticalScroll)
        await box.mount(UserMsg(text))
        self.scroll_bottom()
        self._gen_worker = self.generate()

    async def run_command(self, text: str) -> None:
        cmd, _, arg = text.partition(" ")
        cmd, arg = cmd.lower(), arg.strip()

        if cmd == "/help":
            lines = ["Commands"]
            lines += [f"  {n.ljust(9)} {d}" for n, d, _ in COMMANDS]
            lines += [
                "",
                "Shortcuts",
                "  Enter send · Ctrl+J / Alt+Enter newline · Esc interrupt",
                "  F2 / Alt+P model · Ctrl+R resume · Ctrl+N clear · F3 settings",
                "  Ctrl+T toggle thinking · Ctrl+Y copy reply · ↑↓ prompt history",
                "  Ctrl+Q quit",
            ]
            self.add_note("\n".join(lines))
        elif cmd == "/model":
            if arg:
                if arg in self.models:
                    self.set_model(arg)
                else:
                    self.add_note(f"Unknown model '{arg}'. Use /model to pick one.", "#d97706")
            else:
                self.action_pick_model()
        elif cmd == "/resume":
            self.action_resume()
        elif cmd == "/clear":
            await self.action_clear()
        elif cmd == "/config":
            self.action_config()
        elif cmd == "/system":
            if arg:
                self.cfg["system"] = arg
                save_config(self.cfg)
                self.add_note("System prompt updated")
            else:
                cur = self.cfg["system"] or "(none)"
                self.add_note(f"System prompt: {cur}")
        elif cmd == "/temp":
            try:
                v = float(arg)
                if not 0 <= v <= 2:
                    raise ValueError
                self.cfg["temperature"] = v
                save_config(self.cfg)
                self.refresh_status()
                self.add_note(f"Temperature set to {v}")
            except ValueError:
                self.add_note("Usage: /temp 0.7   (a number from 0 to 2)", "#d97706")
        elif cmd == "/think":
            self.action_toggle_think()
        elif cmd == "/copy":
            self.action_copy_last()
        elif cmd == "/pull":
            if arg:
                self.pull_model(arg)
            else:
                self.add_note("Usage: /pull llama3.2", "#d97706")
        elif cmd in ("/exit", "/quit"):
            self.exit()
        else:
            self.add_note(f"Unknown command {cmd}. Type /help.", "#d97706")

    # ------------------------------------------------------------------ #
    # generation
    # ------------------------------------------------------------------ #
    @work(exclusive=True, group="generate")
    async def generate(self) -> None:
        chat = self.chat
        if chat is None:
            return
        box = self.query_one("#transcript", VerticalScroll)
        self.generating = True
        self.gen_start = time.monotonic()
        self.gen_tokens = 0
        self.gen_phase = "write"

        messages = []
        if self.cfg["system"]:
            messages.append({"role": "system", "content": self.cfg["system"]})
        messages += chat["messages"]
        payload = {
            "model": chat["model"],
            "messages": messages,
            "stream": True,
            "options": {
                "temperature": self.cfg["temperature"],
                "num_ctx": self.cfg["num_ctx"],
            },
        }

        content, thinking = "", ""
        widget: AssistantMsg | None = None
        error, stats, interrupted = "", "", False
        last = 0.0
        show = self.cfg["show_thinking"]
        try:
            timeout = httpx.Timeout(None, connect=5.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "POST", f"{self.cfg['host']}/api/chat", json=payload
                ) as r:
                    if r.status_code != 200:
                        body = (await r.aread()).decode(errors="replace")
                        raise RuntimeError(f"HTTP {r.status_code}: {body[:200]}")
                    async for line in r.aiter_lines():
                        if not line:
                            continue
                        data = json.loads(line)
                        if "error" in data:
                            raise RuntimeError(data["error"])
                        m = data.get("message", {})
                        piece, tpiece = m.get("content", ""), m.get("thinking", "") or ""
                        content += piece
                        thinking += tpiece
                        if piece or tpiece:
                            self.gen_tokens += 1
                        think, answer = split_think(content, thinking)
                        self.gen_phase = "think" if think and not answer else "write"
                        show = self.cfg["show_thinking"]

                        if widget is None and (answer or (think and show)):
                            widget = AssistantMsg(chat["model"], think, answer, show)
                            await box.mount(widget)
                            self.scroll_bottom()
                        elif widget is not None:
                            now = time.monotonic()
                            if now - last > 0.06:
                                last = now
                                widget.set_content(think, answer, show)
                                self.scroll_bottom()

                        if data.get("done"):
                            n, ns = data.get("eval_count"), data.get("eval_duration")
                            if n and ns:
                                stats = f"{chat['model']} · {n / (ns / 1e9):.1f} tok/s · {n} tokens"
        except asyncio.CancelledError:
            interrupted = True
            raise
        except httpx.ConnectError:
            error = f"Couldn't connect to Ollama at {self.cfg['host']}"
        except Exception as e:
            error = str(e)
        finally:
            think, answer = split_think(content, thinking)
            show = self.cfg["show_thinking"]
            if widget is None and answer:
                widget = AssistantMsg(chat["model"], think, answer, show)
                box.mount(widget)
            elif widget is not None:
                widget.set_content(think, answer, show)
            if widget is not None and stats:
                widget.set_stats(stats)
            if answer:
                chat["messages"].append({"role": "assistant", "content": answer})
            save_session(chat)
            if interrupted:
                self.add_note("Interrupted by user")
            if error:
                self.add_note(error, RED)
            self.generating = False
            self.scroll_bottom()

    # ------------------------------------------------------------------ #
    # pull
    # ------------------------------------------------------------------ #
    @work(group="pull")
    async def pull_model(self, name: str) -> None:
        note = self.add_note(f"Pulling {name}…")
        last = 0.0
        try:
            timeout = httpx.Timeout(None, connect=5.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "POST",
                    f"{self.cfg['host']}/api/pull",
                    json={"model": name, "stream": True},
                ) as r:
                    if r.status_code != 200:
                        body = (await r.aread()).decode(errors="replace")
                        raise RuntimeError(f"HTTP {r.status_code}: {body[:200]}")
                    async for line in r.aiter_lines():
                        if not line:
                            continue
                        d = json.loads(line)
                        if "error" in d:
                            raise RuntimeError(d["error"])
                        now = time.monotonic()
                        if now - last < 0.12:
                            continue
                        last = now
                        status = d.get("status", "")
                        total, done = d.get("total"), d.get("completed")
                        if total and done is not None:
                            frac = done / total
                            bar = "█" * int(frac * 20) + "░" * (20 - int(frac * 20))
                            note.set(f"Pulling {name}  {bar} {frac * 100:.0f}%")
                        else:
                            note.set(f"Pulling {name}: {status}")
        except Exception as e:
            note.set(f"Pull failed: {e}", RED)
            return
        note.set(f"Pulled {name} ✔", GREEN)
        self.load_models()

    # ------------------------------------------------------------------ #
    # actions
    # ------------------------------------------------------------------ #
    async def action_clear(self) -> None:
        if self.generating:
            self.add_note("Interrupt the current reply first (Esc).", "#d97706")
            return
        self.chat = None
        await self.reset_transcript()
        self.query_one("#prompt").focus()

    def action_resume(self) -> None:
        sessions = [s for s in load_sessions() if s.get("messages")]
        if not sessions:
            self.add_note("No saved conversations yet.")
            return
        opts = [
            Option(
                Text.assemble(
                    (s["title"][:38].ljust(40), "bold"),
                    (f"{s.get('model', '')[:18].ljust(19)}", PURPLE),
                    (rel_time(s.get("updated", 0)), GRAY_DIM),
                ),
                id=s["id"],
            )
            for s in sessions[:30]
        ]

        async def done(choice) -> None:
            if choice:
                await self.open_session(choice)
            self.query_one("#prompt").focus()

        self.push_screen(PickerScreen("Resume a conversation", opts), done)

    async def open_session(self, sid: str) -> None:
        if self.generating:
            return
        try:
            chat = json.loads((SESS_DIR / f"{sid}.json").read_text(encoding="utf-8"))
        except Exception:
            return
        self.chat = chat
        if chat.get("model") in self.models:
            self.cfg["model"] = chat["model"]
        await self.reset_transcript()
        box = self.query_one("#transcript", VerticalScroll)
        for m in chat["messages"]:
            if m["role"] == "user":
                await box.mount(UserMsg(m["content"]))
            else:
                await box.mount(AssistantMsg(chat.get("model", ""), "", m["content"]))
        self.refresh_status()
        self.scroll_bottom()

    def action_config(self) -> None:
        def done(result) -> None:
            if result:
                self.cfg.update(result)
                save_config(self.cfg)
                self.refresh_status()
                self.add_note("Settings saved")
                self.load_models()
            self.query_one("#prompt").focus()

        self.push_screen(SettingsScreen(self.cfg), done)

    def action_toggle_think(self) -> None:
        self.cfg["show_thinking"] = not self.cfg["show_thinking"]
        save_config(self.cfg)
        self.refresh_status()
        state = "shown" if self.cfg["show_thinking"] else "hidden"
        self.add_note(f"Model thinking {state}")

    def action_copy_last(self) -> None:
        if self.chat:
            for m in reversed(self.chat["messages"]):
                if m["role"] == "assistant":
                    self.copy_to_clipboard(m["content"])
                    self.add_note("Copied last reply to clipboard")
                    return
        self.add_note("Nothing to copy yet.")

    def action_interrupt(self) -> None:
        if self.generating and self._gen_worker is not None:
            self._gen_worker.cancel()


if __name__ == "__main__":
    OllamaCode().run()
