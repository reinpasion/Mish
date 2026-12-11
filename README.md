# Mish

Mish is a little desktop companion for Windows. He reacts to what you’re doing and can chat with you offline.

- **Stay focused.** Start a focus timer or Pomodoro and choose how much Mish nudges you.
- **Keep track of tasks.** Add to-dos, get deadline reminders, and sync deadlines from Blackboard and Google Calendar. Get alerts for upcoming Calendar events and priority Gmail.
- **Ask for a hand.** Have Mish open an app, remember a detail, or summarize a file.

Press **Alt+M** to open **Ask Mish**. Try `focus 25`, `open calculator`, or `help`.

## Setup

You’ll need **64-bit Windows 11** and **Python 3.12**. For local chat, **8 GB of RAM** is recommended.

1. Download or clone this repository and open PowerShell in the `Mish` folder.
2. Run both commands.

   ```powershell
   python -m pip install -r requirements.txt
   python -m pip install llama-cpp-python --only-binary=llama-cpp-python --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
   ```

3. Put your `.gguf` file inside the `models` folder. You can use [MishV6](https://huggingface.co/reiHien/MishV6/tree/main) or another GGUF chat model compatible with `llama-cpp-python`.
4. Double-click `mish.pyw` to start Mish.

Open **Connections** from MishPanel to add a Blackboard iCal feed or connect Google.

## Project layout

| File or folder | What it does |
|---|---|
| `mish.pyw` | Starts the Windows desktop app |
| `mish/` | Desktop UI, animations, commands, local chat, and storage |
| `mish/integrations/` | Blackboard and Google deadline sync, Calendar reminders, and Gmail alerts |
| [`assets/`](assets/) | Project artwork |
| `canned_lines.json` | Built-in reactions and fallback replies |
| [`models/README.md`](models/README.md) | Where to put downloaded GGUF models |
| [`docs/architecture.md`](docs/architecture.md) | Module responsibilities, startup, and local data locations |
| [`docs/roadmap.md`](docs/roadmap.md) | Locked milestones and scope from `0.6.1` to `1.0.0` |
| [`docs/version.md`](docs/version.md) | Version history |
| `requirements.txt` | Python dependencies (excluding the `llama-cpp-python` CPU wheel) |
| [`spec/canned-lines.md`](spec/canned-lines.md) | Template format and fallback rules |

## What to expect

The first chat reply can take a little longer while Mish loads the model. Replies can sometimes be wrong.

Mish is a work in progress. If something breaks, open a GitHub issue with what you did and the relevant lines from `Mish.log`.
