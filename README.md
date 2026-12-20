# Claude Code Inspired Local LLM TUI

A terminal chat app for your **local Ollama models**, styled after the Claude Code
terminal UI and dressed in light gray + purple. One Python file, no cloud, no API keys.

> Not affiliated with or endorsed by Anthropic. "Inspired" means the look and feel
> (welcome box, `>` prompt, `●` replies, spinner line, slash-command menu) and nothing more.
> This is a **chat** UI: it does not read, edit or run anything on your machine.

```
╭──────────────────────────────────────────────────────────────╮
│ ✻ Welcome to Ollama Code!                                    │
│                                                              │
│   /help for help, /model to change model                     │
│                                                              │
│   model: llama3.2:3b                                         │
│   host:  http://localhost:11434                              │
│   cwd:   C:\Users\you\projects                               │
╰──────────────────────────────────────────────────────────────╯

> explain how a hash map works

● A hash map stores key/value pairs by running each key through a
  hash function to pick a bucket...

  llama3.2:3b · 42.1 tok/s · 187 tokens

 ✻ Pondering… (7s · ↓ 120 tokens · esc to interrupt)
╭──────────────────────────────────────────────────────────────╮
│ > Try "explain how a hash map works"                         │
╰──────────────────────────────────────────────────────────────╯
 /for commands · ? for shortcuts · thinking off     ◆ llama3.2:3b   ctx 4096 · temp 0.7
```

## Features

- Streaming replies with Markdown and code blocks
- Slash-command menu that pops up as you type `/`
- Model dropdown (picker) with the current model checked, plus `/pull` to download new ones
- Resume past conversations, automatically saved
- Optional display of reasoning ("thinking") from models like deepseek-r1
- Settings screen: host, temperature, context size, system prompt
- Prompt history with the up/down arrows
- Esc interrupts a reply mid-stream; the partial answer is kept

## Install

You need Python 3.9+ and [Ollama](https://ollama.com) running locally.

```bash
git clone https://github.com/Darien-Lillies/Claude-Code-Inspired-TUI-for-Local-LLMS.git
cd Claude-Code-Inspired-TUI-for-Local-LLMS
pip install -r requirements.txt
ollama pull llama3.2        # if you have no models yet
python ollama_code.py
```

On Windows, use **Windows Terminal** for the best colors and box characters.

## Using it

Type to chat. Type `/` to open the command menu: Up/Down to move, Tab to complete,
Enter to run.

| Command | What it does |
|---|---|
| `/help` | List commands and shortcuts |
| `/model [name]` | Open the model picker (or switch directly by name) |
| `/resume` | Pick a saved conversation to continue |
| `/clear` | Start a fresh conversation |
| `/config` | Settings: host, temperature, context size, system prompt |
| `/system <text>` | Set the system prompt |
| `/temp <0-2>` | Set the temperature |
| `/think` | Show or hide the model's thinking |
| `/copy` | Copy the last reply to the clipboard |
| `/pull <name>` | Download a model, with a progress bar |
| `/exit` | Quit |

| Key | Action |
|---|---|
| Enter | Send |
| Ctrl+J / Alt+Enter | New line in the prompt |
| Esc | Interrupt the current reply |
| Up / Down | Prompt history (when the cursor is on the first / last line) |
| F2 or Alt+P | Model picker |
| Ctrl+R | Resume a conversation |
| Ctrl+N | Clear / new conversation |
| F3 | Settings |
| Ctrl+T | Toggle thinking display |
| Ctrl+Y | Copy last reply |
| Ctrl+Q | Quit |

## How it works

Everything lives in `ollama_code.py`, built on [Textual](https://textual.textualize.io/)
(the TUI framework) and [httpx](https://www.python-httpx.org/) (async HTTP). The app
talks to Ollama's local REST API and nothing else.

### Ollama endpoints used

| Endpoint | Used for |
|---|---|
| `GET /api/tags` | List installed models (fills the model picker) |
| `POST /api/chat` | Stream a reply (`stream: true`, newline-delimited JSON) |
| `POST /api/pull` | Download a model with progress updates |

### Layout

The screen is a scrolling **transcript** on top and a **bottom area** underneath:

```
#transcript   welcome box, tips, then UserMsg / AssistantMsg / Note widgets
#bottom
  #activity   spinner line while generating
  #input-box  ">" + PromptBox (a TextArea subclass)
  #slash      the slash-command menu (an OptionList, hidden until you type "/")
  #statusbar  hints on the left, model / ctx / temp on the right
```

Message widgets: `UserMsg` is the gray `>` line, `AssistantMsg` is the purple `●` plus a
Markdown body, and `Note` is the small `⎿` line used for command feedback and errors.
`PickerScreen` (model and resume menus) and `SettingsScreen` are modal screens.

### Sending a message and streaming the reply

1. `PromptBox` catches Enter and posts a `Submitted` message to the app.
2. The app appends the message to the current session, saves it, mounts a `UserMsg`, and
   starts the `generate()` worker (a Textual `@work` coroutine).
3. `generate()` sends the system prompt (if any) plus the full message history to
   `/api/chat` with your `temperature` and `num_ctx`, then reads the response line by line.
4. Each line is a JSON chunk with a piece of text. Chunks are accumulated, and the
   `AssistantMsg` is re-rendered at most every ~0.06 s so streaming stays smooth.
5. The final chunk carries `eval_count` and `eval_duration`, which become the
   `model · tok/s · tokens` line under the reply.
6. Pressing Esc cancels the worker. The `finally` block saves whatever text arrived,
   adds an "Interrupted by user" note, and resets state.

### Thinking models

Reasoning models report their thoughts either in a separate `message.thinking` field or
inside `<think>...</think>` tags in the text. `split_think()` separates both from the
answer. Thinking is shown (dim, italic) only when toggled on with `/think` or Ctrl+T, and it
is never saved into the conversation history, so it does not eat your context window.
While a model is thinking and has not answered yet, the spinner says "Thinking".

### The slash menu

`PromptBox` watches its own text. When the text starts with `/` and has no spaces,
the app filters the `COMMANDS` table, fills the `OptionList` with matches, and shows it.
While the menu is open, `PromptBox._on_key` takes over Up, Down, Tab, Enter and Esc to
drive the menu instead of editing text. Commands that take an argument (`/pull`,
`/system`, `/temp`) complete to `"/cmd "` so you can keep typing; the rest run immediately.

### Prompt history

Sent prompts are stored in a list. Up/Down at the first/last line of the prompt box walks
through it, and your unfinished draft is restored when you walk back to the end.

### Where data is saved

Everything is plain JSON under your home folder in `.ollama-code`
(on Windows: `C:\Users\<you>\.ollama-code`):

| Path | Contents |
|---|---|
| `config.json` | host, model, temperature, num_ctx, system prompt, thinking toggle |
| `history.json` | last 200 prompts |
| `sessions/<id>.json` | one file per conversation (title, model, messages) |

Delete a file to delete that data.

### Theme

The colors are constants at the top of `ollama_code.py` (`PURPLE`, `PURPLE_DEEP`,
`PURPLE_SOFT`, `GRAY_TEXT`, ...), plus the `Theme` object registered at startup.
Change them to re-skin the app. The CSS block inside `OllamaCode` reads the same constants.

## Troubleshooting

- **"Couldn't reach Ollama"**: start Ollama (`ollama serve`) or fix the host in `/config`.
- **No models in the picker**: run `/pull llama3.2` or `ollama pull llama3.2`.
- **Odd colors or broken borders**: use Windows Terminal (or any modern terminal) and a
  font with box-drawing characters.
- **`Theme` import error**: your Textual is too old, run `pip install -U textual`.
- **Replies cut off or forgetful**: raise the context size (`num_ctx`) in `/config`.

## Contributing / ideas

Possible next steps: a `/compact` command that summarizes long chats, file attachments,
model parameter presets, and a `/export` to Markdown. PRs and issues welcome.

## License

MIT, see `LICENSE`.
