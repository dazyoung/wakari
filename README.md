# Wakari

Wakari is a local-first "second brain": tools that capture what you say, hear and think, keep it on your own machine, and make it searchable later.

This repository contains **Wakari Capture** (Swift, macOS) and the **knowledge core** (Python), which
ingests captures and events into Postgres and serves an explorer for search, cited answers, topics,
people and SPARQL. Quick start for the knowledge core: `docker compose up -d`, then open
`http://127.0.0.1:8476/`. Details in [knowledge/README.md](knowledge/README.md).

## Architecture

Wakari is a set of small, local services around one database. Everything runs on your own machine by
default; cloud services are optional and switchable.

```mermaid
flowchart LR
  subgraph Sources
    CAP["Wakari Capture<br/>(Swift: macOS now, iPhone/iPad later)"]
    CON["Connectors<br/>Gmail · Google Calendar · Google Drive · local files"]
    APPS["Your other apps<br/>(any language, any tool that can send HTTP)"]
  end

  INBOX[("Inbox folder<br/>Markdown files")]
  GW["Gateway<br/>(Python, HTTP)"]

  subgraph Bus["Event bus"]
    NATS[["NATS JetStream<br/>CloudEvents 1.0"]]
  end

  subgraph Core["Knowledge core (Python)"]
    ING["Ingest<br/>chunk · embed · extract entities, topics, people"]
    RET["Retrieve<br/>GraphRAG: vector + keyword search, then graph expansion"]
  end

  subgraph DB["PostgreSQL (one database)"]
    PGV[("Text chunks + pgvector embeddings")]
    RDF[("Knowledge graph as RDF triples<br/>SPARQL via rdflib")]
  end

  MODELS{{"Model layer<br/>Claude API ⇄ local Ollama"}}
  UI["Ask, browse, people profiles, topic pages"]

  CAP --> INBOX --> NATS
  CON --> NATS
  APPS -->|HTTP| GW --> NATS
  APPS -->|NATS client| NATS
  NATS --> ING
  ING --> PGV
  ING --> RDF
  ING <--> MODELS
  RET <--> MODELS
  PGV --> RET
  RDF --> RET
  RET --> UI
  ING -.->|"wakari.core.* events"| NATS
```

| Part | What it does | Status | Details |
|---|---|---|---|
| **Wakari Capture** | Dictation (and later meetings) transcribed on-device with Whisper, saved as Markdown in an inbox folder. Swift, so code is shared with the iPhone/iPad app later. | Built (macOS) | [below](#wakari-capture-macos) |
| **Inbox** | A plain folder of Markdown files. Capture never talks to the network; an inbox watcher turns new files into events. | Built | [format](#inbox-file-format) |
| **Connectors** | Importers for Gmail, Google Calendar, Google Drive and local folders, publishing events for new or changed items. | Planned | |
| **Event bus** | NATS with JetStream on `localhost`. Every message is a CloudEvent; subjects are `wakari.evt.<app>.<entity>.<verb>`. A small Python HTTP gateway lets any app publish with a `curl`. Holds a 30-day buffer so nothing is lost while a subscriber is offline. | Built | [event-bus.md](docs/design/event-bus.md), [deploy/bus](deploy/bus) |
| **Knowledge core** | Python service. Saves every event, then chunks and embeds text, extracts people, places, topics and relationships, and files each item under topics (e.g. work, home, family, holidays). | Built (first version) | [knowledge/](knowledge/README.md), [knowledge-store.md](docs/design/knowledge-store.md) |
| **Storage** | One PostgreSQL database: the raw event log, documents, text chunks with pgvector embeddings, and the knowledge graph as RDF triples (schema.org, FOAF, SKOS, Dublin Core, PROV-O), queried with SPARQL through rdflib. One thing to back up. | Built | [knowledge-store.md](docs/design/knowledge-store.md) |
| **Model layer** | One interface over Claude (API) and local models through Ollama, switchable per task. Anything marked `private` only ever goes to a local model. | Built | |
| **Retrieval** | GraphRAG: vector and keyword search find relevant chunks, then the graph pulls in the people, topics and events connected to them. Answers cite their sources. | Built (first version) | [knowledge-store.md §7](docs/design/knowledge-store.md#7-reading-graphrag-retrieval) |

### Principles

- **Local-first.** Your data lives in your folders and your database. Nothing listens beyond
  `localhost` unless you turn it on.
- **Open standards.** CloudEvents for events, RDF and SPARQL for the graph, Markdown for captures,
  so your data is never locked into Wakari's own formats.
- **Bring your own apps.** Anything that can send an HTTP request can feed Wakari; an event with a
  one-line `text` field is searchable with no code changes in the core.
- **Your choice of model.** Use Claude, a local model, or both.

## Wakari Capture (macOS)

A menu bar app for dictation, with a main window for your captures.

- Press **⌃⌥D** anywhere to start talking; press it again to stop. You can change the shortcut in Settings.
- Your speech is transcribed **on your Mac** with [Whisper](https://github.com/openai/whisper) via [WhisperKit](https://github.com/argmaxinc/WhisperKit) (Core ML / Neural Engine). Audio is never uploaded and never written to disk.
- If the Wakari window is closed, a small floating **pill** shows the timer, a live waveform and the last words heard. Click ⤢ (or double-click it) to open the full window.
- The **Wakari window** has a sidebar with search and your captures grouped by day. The capture screen shows the topic, the live transcript in large type, and **Notes** and **Attachments** cards.
- Attach files and screenshots as you go: drag them onto the panel, use **File…**, take a **Screenshot** (drag out an area, or press Space for a window), or **Paste** an image or file you copied.
- The **topic** field suggests topics already in your knowledge graph as you type (click one to use it); anything else you type becomes a new topic.
- **Known names**: people from the knowledge graph are given to Whisper as a short prompt, so their names are spelled right first time, and known mis-spellings (aliases) are corrected in the saved transcript.
- Transcripts are split into **paragraphs** at pauses, subject changes ("Separately…", "Also…") and after a few sentences.
- When you stop, the session is saved as one Markdown file in your **inbox folder** (default `~/Wakari/Inbox`), with attachments in a folder beside it.
- A **summary** is then generated and added at the end of the file, using Claude or a local model through Ollama (see Settings).
- Select a capture in the sidebar to read its transcript, notes, attachments and summary, or to regenerate the summary. Click **Edit** (⌘E) to fix misheard words or names in the title, transcript or notes; Save (⌘S) updates the file and rewrites the summary. Settings is at the bottom of the sidebar.

Click the menu bar icon to open or hide the window. Right-click it for Start/Stop, Open Wakari, Open Inbox Folder, Settings and Quit. While the window is open, Wakari also shows in the Dock and ⌘Tab.

### Requirements

- macOS 14 or later, Apple Silicon recommended
- Swift 6 toolchain: Xcode **or** just the Command Line Tools (`xcode-select --install`)

### Build and run

```bash
scripts/setup-signing.sh        # once: creates a local signing identity (see below)
scripts/build-app.sh            # builds "build/Wakari Capture.app"
scripts/build-app.sh --install  # also copies it to ~/Applications and launches it
```

`scripts/setup-signing.sh` creates a self-signed "Wakari Local Signing" certificate in your login keychain and the build script signs with it. Every build then has the same signature, so macOS remembers Keychain and microphone permission across updates. Without it, builds are ad-hoc signed and each one looks like a new app, so macOS asks again after every update.

`--snapshot <folder>` renders the window's screens and the pill to PNG files and quits, which is handy for checking the UI or updating screenshots.

The first launch downloads the speech model (about 140 MB for the default) to `~/Library/Application Support/Wakari/Models`. After that it works offline. macOS will ask for microphone access the first time you record.

The version lives in `VERSION` ([semantic versioning](https://semver.org)) and is shown at the top right of the panel, in the right-click menu and in the Settings title. Bump it with every change you ship.

The first screenshot asks for Screen Recording permission.

### Transcribing a file

The same binary can transcribe an audio file into the inbox without the UI, which is useful for voice memos and for testing:

```bash
"build/Wakari Capture.app/Contents/MacOS/WakariCapture" --transcribe memo.m4a --topic "Voice memo"
```

### Summaries and privacy

Transcription always runs on your Mac. Summaries depend on the provider you pick:

- The API key is stored in your Keychain and read only when a summary is requested, never at launch.
- **Claude** sends the transcript, typed notes, topic and attachment file names (not their contents, and never audio) to the Anthropic API. Default model `claude-opus-5-5`; you can type another in Settings.
- **Ollama** sends them to an [Ollama](https://ollama.com) server you run, by default `http://localhost:11434` with `llama3.2`, so nothing leaves your machine.
- **Off** saves captures without summaries. You can still summarize one later from History.

### Settings

| Setting | Default | Notes |
|---|---|---|
| Inbox folder | `~/Wakari/Inbox` | Any folder. Wakari Capture adds files here and only edits its own (to add summaries). |
| Model | Whisper Base (English) | Small (English) and Large v3 Turbo (multilingual) are also offered. |
| Language | English | Only used by multilingual models. |
| Free memory after | 15 minutes idle | Unloads the model; it reloads on the next recording. |
| Shortcut | ⌃⌥D | Click it in Settings and press a new combination (it needs ⌘, ⌃ or ⌥, or a function key). |
| Knowledge core | `http://127.0.0.1:8476/knowledge` | Where topic suggestions and known names come from (its read-only `/sparql` endpoint). The last lists are cached, so they keep working offline. Leave empty to turn off. |
| Summaries | Claude | Claude (Anthropic API key, stored in the Keychain), Ollama (local server and model) or Off. |

Environment overrides: `WAKARI_MODELS_DIR` changes where models are stored, and `ANTHROPIC_API_KEY` is used when no key is saved in Settings. Defaults can be overridden at launch, e.g. `--args -inbox.folder /some/path`.

## Inbox file format

Each capture is one UTF-8 Markdown file named `YYYY-MM-DD-HHMMSS-<source>[-<topic-slug>].md` with YAML front matter. `wakari_format` versions the schema for whatever ingests the inbox.

```markdown
---
wakari_format: 1
id: 2cc820fc-7597-4c15-a852-9a2e1a753250
source: dictation
status: inbox
started: 2026-11-30T12:18:27Z
ended: 2026-11-30T12:18:57Z
duration_seconds: 30
topic: "Pricing idea"
transcription:
  engine: "whisperkit"
  model: "openai_whisper-base.en"
  language: "en"
device: "mac"
capture_app: "wakari-capture/0.1.0"
attachments:
  - "2026-11-30-121827-dictation-pricing-idea.assets/screenshot.png"
summary_model: "claude-opus-5-5"
---

# Pricing idea

## Transcript

We should try usage based pricing for the consulting offer…

## Notes

- follow up next week

## Attachments

- ![screenshot.png](<2026-11-30-121827-dictation-pricing-idea.assets/screenshot.png>)

## Summary

Usage-based pricing could suit the consulting offer.

**Actions**
- Follow up next week
```

| Field | Meaning |
|---|---|
| `source` | `dictation` today. `meeting` and `note` are reserved. |
| `status` | Always `inbox` when written. An ingester may change or move the file once processed. |
| `started` / `ended` | ISO 8601 with the local UTC offset. |
| `topic` | Present only when you typed one. |
| `edited` | When the capture was last edited by hand in Wakari Capture. The `id` never changes, so an ingester can update the same capture. |
| `## Notes` | Present only when you typed notes. |
| `attachments` / `## Attachments` | Present only when files were attached. Paths are relative to the Markdown file; the files live in `<file name>.assets/`. |
| `summary_model` / `## Summary` | Present once a summary has been generated. The summary is always the last section, and Wakari Capture rewrites the file to add or replace it. |

## Code layout

It's a Swift package, split so the logic can be shared with an iPhone/iPad app later.

| Target | Platforms | What it does |
|---|---|---|
| `WakariCore` | any | `Capture` model, Markdown rendering and parsing, inbox writer and reader. No UI, no audio. |
| `WakariTranscription` | macOS, iOS | `LiveTranscriber` protocol and the WhisperKit implementation. |
| `WakariSummary` | any | `Summarizer` protocol with Claude (Anthropic API) and Ollama implementations. |
| `WakariCaptureUI` | macOS, iOS | SwiftUI capture panel, history, view model and settings. |
| `WakariCaptureMac` | macOS | Menu bar shell: status item, floating panel, global hotkey, settings window. |

```bash
swift build
swift test
```

## Roadmap

Not built yet:

- iPhone / iPad capture app reusing `WakariCaptureUI`
- Meeting capture (Zoom, Meet, Teams) from system audio, as a second audio source behind `LiveTranscriber`
- Knowledge core: connectors (mail, calendar, files), people profiles, entity merging, user edits to the graph

## License

MIT, see [LICENSE](LICENSE).
