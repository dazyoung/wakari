# Wakari event bus

Status: **draft for review** · Last updated: 2026-11-30

Items marked **(guess)** are defaults chosen to keep moving. They are easy to change and are listed
again under [Open questions](#13-open-questions).

Related: [knowledge store](knowledge-store.md) (what the knowledge core does with events).

## 1. Why a bus

Wakari is a second brain: it is only useful if the things you already use can feed it. Some of
those things are Wakari's own parts (the Capture app, mail and calendar importers, the file
watcher). Many are not: a home automation hub, a habit or health tracker, a language-learning app,
a reading app, a script you wrote on a Sunday afternoon.

Rather than the knowledge core growing one bespoke integration per app, every app **publishes
events** to a small local bus, and anything interested **subscribes**. The knowledge core is simply
the most important subscriber.

### Goals

- **Local-first.** Runs on one machine with no cloud account. Nothing listens beyond `localhost`
  unless you turn it on.
- **Lightweight.** One small server binary plus one small gateway. Idle cost close to zero.
- **Durable.** An event accepted by the bus survives a restart and is delivered even if the
  subscriber was offline when it was published.
- **Easy to integrate.** Any app that can send an HTTP request can publish. Apps that want more can
  use a native client in any common language.
- **Standard shapes.** An open, documented envelope ([CloudEvents 1.0](https://cloudevents.io)) so
  integrations are not Wakari-specific code.
- **Replayable.** The knowledge core can rebuild its indexes from the event history.

### Non-goals (for v1)

- Multi-machine clustering or high availability. One node is enough for a personal system.
- Being the system of record. Postgres is the record; the bus is a durable buffer (see §6).
- Commands / RPC between apps. The bus carries facts that happened ("workout completed"), not
  requests ("start a workout"). The subject namespace reserves room for commands later.
- Large binary payloads. Audio, images and documents travel by reference (§4.5).

## 2. Architecture

```
  Publishers                          Bus (one machine)                       Subscribers
 ─────────────                ─────────────────────────────────           ─────────────────
                              ┌───────────────────────────────┐
  App with NATS client ─────▶ │  nats-server  (JetStream)     │ ────────▶  Knowledge core
  (Go, Python, JS, Swift…)    │  127.0.0.1:4222               │            (durable consumer
                              │                               │             "knowledge-core")
                              │  stream WAKARI_EVENTS         │
  App with only HTTP ──┐      │  subjects  wakari.evt.>       │ ────────▶  Any other app
  (curl, shortcuts,    │      │  file storage, 30-day buffer  │            (its own durable
   webhooks, scripts)  │      └───────────────▲───────────────┘             consumer)
                       ▼                      │
              ┌──────────────────┐            │
              │  wakari-gateway  │────────────┘
              │  127.0.0.1:7480  │   validates envelope, checks the app's
              │  POST /v1/events │   token, publishes, waits for JetStream ack
              └──────────────────┘

  Inbox folder ──▶ inbox watcher (part of the core, or a tiny adapter) ──▶ publishes capture events
  (~/Wakari/Inbox, written by Wakari Capture)
```

Components:

**Language:** the knowledge core and the gateway are both Python (3.12+), in one package with two
entry points (`wakari-core`, `wakari-gateway`). The gateway is a separate process so publishers can
keep sending while the core is stopped or busy re-indexing.

| Component | What it is | Why |
|---|---|---|
| **nats-server** with JetStream | Single ~20 MB Go binary, Apache-2.0. Pub/sub plus persistent streams, consumers, replay, de-duplication. | Smallest mature broker with durable streams. No JVM, no ZooKeeper, one config file. |
| **wakari-gateway** | Small HTTP service in front of NATS, written in Python (Starlette/Uvicorn + `nats-py`). Lives in the same Python codebase as the knowledge core but runs as its own process. | Lets anything that can `curl` publish, and is where per-app auth and envelope validation live for HTTP publishers. |
| **Stream `WAKARI_EVENTS`** | The one durable stream for all published events. | One place to replay from; consumers filter by subject. |
| **Durable consumers** | One per subscribing app (`knowledge-core`, …). | Each subscriber tracks its own position and gets what it missed while offline. |

Alternatives considered: Redis Streams (good, but weaker multi-consumer story and another
datastore), MQTT/Mosquitto (great for devices, no built-in replay), RabbitMQ (heavier, Erlang
runtime), Postgres `LISTEN/NOTIFY` + outbox table (no extra process, but couples every publisher to
the knowledge database and its credentials). NATS keeps publishers decoupled from the core's storage
and is still one small process.

## 3. The envelope: CloudEvents 1.0

Every message on the bus is a CloudEvent in **structured JSON mode**
(`content-type: application/cloudevents+json`). Structured mode is chosen over binary mode
(attributes in headers) because it is readable in any log or CLI and identical over NATS and HTTP.
The gateway also accepts binary-mode HTTP (`ce-*` headers) and converts it.

### 3.1 Example

```json
{
  "specversion": "1.0",
  "id": "01JE0Q6Y6N8W9X3V5T2R1M0KAB",
  "source": "/apps/example-fitness",
  "type": "org.example.fitness.workout.completed.v1",
  "subject": "workout/2026-11-30-run",
  "time": "2026-11-30T07:42:10Z",
  "datacontenttype": "application/json",
  "dataschema": "https://example.org/schemas/workout.completed.v1.json",
  "sensitivity": "personal",
  "data": {
    "kind": "run",
    "duration_s": 1860,
    "distance_m": 5120,
    "text": "Morning 5k run, 31 minutes."
  }
}
```

### 3.2 Attribute rules

| Attribute | Rule |
|---|---|
| `specversion` | Always `"1.0"`. |
| `id` | Unique per `source`. **ULID recommended** (sortable, no coordination). Re-sending the same event must reuse the same `id`; that is how duplicates are dropped. |
| `source` | `/apps/<app-id>`. `<app-id>` is the publisher's registered id: lowercase `a-z0-9-`, max 32 chars. The bus rejects a `source` that doesn't match the credential used. |
| `type` | Reverse-DNS of the publisher, then `<entity>.<verb-past-tense>`, then `.v<N>`. Examples: `org.example.fitness.workout.completed.v1`, `wakari.capture.created.v1`. Bump `v<N>` only for breaking changes to `data`. |
| `subject` | Optional. The thing the event is about, in the publisher's own terms (`workout/123`, `calendar/abc`). |
| `time` | When it happened (not when it was sent). RFC 3339, UTC preferred. |
| `datacontenttype` | `application/json` unless there's a strong reason otherwise. |
| `dataschema` | Optional URI of a JSON Schema for `data`. Wakari's own schemas live in `schemas/events/`. |
| `data` | The payload. Max **256 KB** after encoding **(guess)**; bigger things go by reference (§4.5). |

### 3.3 Wakari extension attributes

CloudEvents allows extra lowercase attributes. Wakari defines a few, all optional:

| Extension | Values | Meaning |
|---|---|---|
| `sensitivity` | `public`, `personal` (default), `private` | `private` events are stored but never sent to a cloud model; the core uses local models only (see the model-routing design). |
| `topichint` | free text, e.g. `"health"` | A hint for the core's topic filing. The core may ignore it. |
| `retention` | `keep` (default), `ephemeral` | `ephemeral` events are delivered to live subscribers but the core does not file them into the knowledge base (e.g. "door opened" pings). |
| `traceparent` | W3C trace context | Standard [distributed tracing extension](https://github.com/cloudevents/spec/blob/main/cloudevents/extensions/distributed-tracing.md), optional. |

### 3.4 The `text` convention

If `data` has a top-level string field named `text`, the knowledge core treats it as the
human-readable summary of the event and indexes it directly. This is what lets a brand new app get
useful search results **without any code in the core** (§7.3). **(guess)**

A top-level string `url` (http or https) is the **link back** to the item in the publishing app.
The core keeps it with the document, shows it in the explorer, cites it in answers and digests,
and does not copy the app's data: the app stays the source of truth.

### 3.5 Ingest policy (what the core does with an event)

The knowledge core decides per publishing app and event type, from a local policy file
(`ingest.yaml`, see knowledge/README.md), what each event is worth:

| Tier | What happens |
|---|---|
| `ignore` | Dropped at intake (still in the bus's 30-day buffer). |
| `log` | Stored in `events` only; rolled into a weekly digest document per app and group. |
| `index` | A searchable document from `text` (local embeddings), no extraction. Default for unknown apps. |
| `extract` | Indexed, then topics, people and relationships extracted into the graph. |

The publisher can hint with `retention: ephemeral` (caps the tier at `log`), but the policy has the
final say, so each person's Wakari can choose differently without changing the app.

## 4. Subjects

### 4.1 Naming

```
wakari.evt.<app-id>.<entity>.<verb>
```

- `wakari` – fixed root, so the bus can share a NATS server with other things if someone wants.
- `evt` – events (facts). Reserved siblings: `cmd` (future commands), `sys` (bus housekeeping).
- `<app-id>` – same as in `source`. Publishers may only publish under their own id.
- `<entity>.<verb>` – the last two parts of `type` before the version, e.g. `workout.completed`.

The NATS subject is **derived from the envelope**, so publishers using the gateway never think about
it. Native NATS publishers must use the derived subject; the core rejects mismatches.

| Event `type` | Subject |
|---|---|
| `wakari.capture.created.v1` from `/apps/capture` | `wakari.evt.capture.capture.created` |
| `org.example.fitness.workout.completed.v1` from `/apps/example-fitness` | `wakari.evt.example-fitness.workout.completed` |
| `org.example.home.door.opened.v1` from `/apps/example-home` | `wakari.evt.example-home.door.opened` |

Version is not in the subject, so a v1 → v2 change doesn't break wildcard subscriptions; consumers
read `type` to branch.

### 4.2 Subscribing with wildcards

| Want | Filter |
|---|---|
| Everything | `wakari.evt.>` |
| Everything from one app | `wakari.evt.example-fitness.>` |
| One kind of event from anyone | `wakari.evt.*.workout.completed` |

### 4.3 Reserved subjects

| Subject | Use |
|---|---|
| `wakari.evt.core.>` | Events the knowledge core publishes about itself: `document.indexed`, `topic.updated`, `person.updated`. Lets other apps react to new knowledge. |
| `wakari.sys.deadletter.<consumer>` | Events a consumer gave up on (§6.4). |
| `wakari.sys.health` | Liveness pings, not persisted. |
| `wakari.cmd.>` | Reserved; not used in v1. |

### 4.4 Wakari's own event types (initial set)

| Type | Published by | Notes |
|---|---|---|
| `wakari.capture.created.v1` | inbox watcher / Capture | A dictation, meeting or note capture. `data.path` points at the Markdown file in the inbox. Published once the file has settled (unchanged for 45 s), so a summary Capture appends shortly after recording arrives in the same event. |
| `wakari.capture.updated.v1` | inbox watcher | A later edit to a capture already published (e.g. a regenerated summary). Same `capture_id`; the core replaces the document. |
| `wakari.mail.received.v1` | mail importer | Message metadata + body reference. |
| `wakari.calendar.event.upserted.v1` | calendar importer | Created or changed. |
| `wakari.calendar.event.deleted.v1` | calendar importer | |
| `wakari.file.changed.v1` | file watcher | Local or synced cloud documents. |
| `wakari.core.document.indexed.v1` | knowledge core | After chunking + embedding. |
| `wakari.core.topic.updated.v1` | knowledge core | |
| `wakari.core.person.updated.v1` | knowledge core | |

JSON Schemas for these go in `schemas/events/` as they are implemented.

### 4.5 Large payloads go by reference

Events carry metadata and text, not blobs. For audio, images, PDFs, long transcripts:

```json
"data": {
  "text": "Call with the landscaper about the back fence.",
  "content": {
    "uri": "file:///Users/me/Wakari/Inbox/2026-11-30-093012-meeting-fence.md",
    "mediatype": "text/markdown",
    "sha256": "9f2c…",
    "bytes": 18234
  }
}
```

`uri` is `file://` for same-machine publishers. A content-addressed blob store (`wakari-blob://sha256/…`)
can be added later for publishers on other devices; that's out of scope for v1.

## 5. Publishing

### 5.1 Over HTTP (the gateway)

```http
POST /v1/events
Authorization: Bearer <app token>
Content-Type: application/cloudevents+json

{ …one CloudEvent… }
```

- Batches: `Content-Type: application/cloudevents-batch+json` with a JSON array (max 100 events).
- Binary mode: `Content-Type: application/json` plus `ce-specversion`, `ce-id`, `ce-type`,
  `ce-source`… headers.
- Conveniences: if `id` is missing the gateway assigns a ULID; if `time` is missing it uses now;
  if `source` is missing it fills in `/apps/<app-id>` from the token. (Re-sends without an `id`
  can't be de-duplicated, so real integrations should set one.)
- The gateway **waits for JetStream's publish ack** before answering, so `202 Accepted` means the
  event is on disk.

| Response | Meaning |
|---|---|
| `202` `{"accepted":["<id>",…]}` | Stored. |
| `400` | Not a valid CloudEvent, or `data` too large. Body says which field. |
| `401` / `403` | Bad token / `source` or subject not owned by this token's app. |
| `409` | Never returned: duplicates are silently accepted (idempotent). |
| `503` | NATS unavailable. Safe to retry with the same `id`. |

Other endpoints: `GET /healthz`, `GET /v1/whoami` (returns the app id for the token, handy when
setting up an integration).

### 5.2 Over NATS directly

Use any NATS client with JetStream support. Set the `Nats-Msg-Id` header to the CloudEvent `id` so
JetStream de-duplicates retries, and publish through the JetStream API so you get an ack.

### 5.3 Delivery guarantees

- **At-least-once** end to end. Publishers retry until acked; JetStream drops duplicates with the
  same `Nats-Msg-Id` inside the duplicate window (**1 hour (guess)**); consumers must still be
  idempotent by `(source, id)`.
- **Ordering** is preserved per subject within the stream. Across subjects, use `time`.

## 6. Persistence and replay

### 6.1 The stream

| Setting | Value | Why |
|---|---|---|
| name | `WAKARI_EVENTS` | |
| subjects | `wakari.evt.>` | All events. `sys` and `cmd` are not stored here. |
| storage | file | Survives restarts. |
| retention | limits | Consumers don't delete messages; age/size do. |
| max_age | **30 days (guess)** | Long enough to cover a laptop being off for weeks. |
| max_bytes | **5 GB (guess)** | Text events are small; this is a safety cap. |
| discard | old | When full, oldest go first. |
| duplicate_window | **1 hour (guess)** | Covers retry storms after an outage. |
| max_msg_size | 256 KB | Matches §3.2. |

The definition lives in `deploy/bus/streams/wakari-events.json`, and the core's consumer in
`deploy/bus/consumers/knowledge-core.json`. The knowledge core (or
`nats stream add --config …`) creates it at startup if missing; creation is idempotent.

### 6.2 The bus is a buffer, Postgres is the record

The knowledge core writes **every envelope it receives** into an append-only `events` table in
Postgres before acknowledging it. That table, not JetStream, is the long-term history:

- 30 days in JetStream covers subscribers that were offline.
- The `events` table covers everything else: re-indexing with a new embedding model, rebuilding the
  graph, debugging. Re-processing reads from Postgres, not the bus.
- Backups then only need to cover Postgres (plus the inbox and blob folders). JetStream's data
  directory is disposable. (Backup design itself is parked.)

### 6.3 Replay for subscribers

Each subscriber has a durable pull consumer and resumes where it left off. To replay:

- **New subscriber that wants history:** create the consumer with `deliver_policy: all` (or
  `by_start_time`).
- **Existing subscriber that wants to start over:** delete and recreate its consumer, or create a
  second one with a start time.

### 6.4 Poison messages

Consumers use `max_deliver: 5` with backoff (`10s, 1m, 5m, 30m`). After the last attempt the
consumer publishes the envelope plus the error to `wakari.sys.deadletter.<consumer>` and acks the
original. The knowledge core records its dead letters in a `dead_letters` table so they show up in
a status view and can be retried.

## 7. How the knowledge core ingests

### 7.1 Consumer

| Setting | Value |
|---|---|
| durable name | `knowledge-core` |
| filter | `wakari.evt.>` (intake skips events whose `source` is `/apps/core`, i.e. its own) |
| ack policy | explicit |
| ack_wait | 60 s (backoff `10s, 1m, 5m, 30m` on redelivery) |
| max_ack_pending | 256 |
| deliver policy | all (first run) |

### 7.2 Two-phase pipeline

Acknowledging quickly and doing the slow AI work later keeps the bus healthy even when a local
model takes 30 seconds per document.

```
 JetStream ──▶ [1. intake]                         ──ack──▶ JetStream
                 validate envelope + subject
                 INSERT INTO events … ON CONFLICT (source, id) DO NOTHING
                 INSERT INTO jobs (event_pk, kind='process')     ← same transaction
                                     │
                                     ▼
               [2. processing workers]  (Postgres job queue, SELECT … FOR UPDATE SKIP LOCKED)
                 look up handler by `type`  (fallback: generic handler)
                 fetch referenced content (file://, later blob store)
                 extract text → chunk → embed (Claude or Ollama per sensitivity)
                 classify topic(s), extract people/places/things → graph tables
                 publish wakari.core.document.indexed.v1 (and topic/person updates)
```

- Phase 1 is pure database work, a few milliseconds. It acks only after the transaction commits, so
  a crash between receive and commit means redelivery, and the `ON CONFLICT` makes that harmless.
- Phase 2 uses Postgres as its queue, so no second broker and no lost work on restart.
- `retention: ephemeral` events stop after phase 1 (stored in `events`, not filed).
- `sensitivity: private` events are only ever processed with the local model.

### 7.3 Handlers

A handler is a function registered for one or more `type` patterns:

| Type pattern | Handler |
|---|---|
| `wakari.capture.created.*` | Read the Markdown file, split transcript and notes, file under topic, link speakers to people. |
| `wakari.mail.*` / `wakari.calendar.*` | Thread/event-aware handlers, people from addresses and attendees. |
| `*` (fallback) | **Generic handler:** store as an *observation* linked to the publishing app; index `data.text` if present, else a flattened rendering of `data`; let topic classification run as usual. |

The fallback is what makes third-party integration zero-code on the core side. A dedicated handler
is only needed when an app wants richer graph output (e.g. creating `Person` nodes).

### 7.4 Capture app integration

Wakari Capture writes one Markdown file per capture into `~/Wakari/Inbox` and never talks to the
network. An **inbox watcher** (a small loop in the core, or a separate adapter) notices new files,
publishes `wakari.capture.created.v1` with a `file://` reference, and the normal pipeline takes over.
This keeps the Capture app free of bus dependencies and means captures made while the bus is down
are picked up later. Capture can publish to the gateway directly later if that proves useful.

## 8. Security for local use

The threat model is "other software and other users on the same machine or network", not a
determined attacker with root.

1. **Bind to loopback.** `nats-server` listens on `127.0.0.1:4222`, monitoring on
   `127.0.0.1:8222`, gateway on `127.0.0.1:7480`. Nothing is reachable from the network by default.
2. **Every app has its own credential.**
   - NATS: one user per app (bcrypt password, or an NKey), in `deploy/bus/auth.conf`, which is
     generated locally and git-ignored.
   - Gateway: one bearer token per app. The gateway stores only a hash of each token.
   - Planned helper: `wakari bus add-app <app-id>` creates both and prints them once.
3. **Least privilege by subject.** An app may publish only to `wakari.evt.<its-id>.>`. Subscribe
   rights are granted explicitly (the core gets `wakari.evt.>`; a dashboard might get
   `wakari.evt.core.>` only).
4. **Credentials at rest.** Config files are `chmod 600`. Native apps on macOS should keep their
   token in the Keychain.
5. **Going beyond one machine (opt-in).** To accept events from other devices (a phone, a laptop),
   enable TLS on both NATS and the gateway and expose them only on a private network you control,
   for example a WireGuard-based VPN. Never port-forward the bus to the internet.
6. **Sensitive data.** The bus stores events unencrypted on local disk, like Postgres does. Disk
   encryption (FileVault, LUKS, BitLocker) is the recommended baseline; this is called out in the
   install guide.

## 9. Integrating a third-party app

A step-by-step for anyone connecting their own app.

1. **Pick an app id**, e.g. `example-fitness`.
2. **Create credentials:** `wakari bus add-app example-fitness` (until that exists, add a user to
   `auth.conf` and a token to the gateway config by hand; see `deploy/bus/`).
3. **Name your event types:** `<your reverse-DNS>.<entity>.<verb>.v1`, e.g.
   `org.example.fitness.workout.completed.v1`. Past tense, one fact per event.
4. **Send an event.** From a shell:

   ```sh
   curl -sS http://127.0.0.1:7480/v1/events \
     -H "Authorization: Bearer $WAKARI_TOKEN" \
     -H "Content-Type: application/cloudevents+json" \
     -d '{
       "specversion": "1.0",
       "id": "01JE0Q6Y6N8W9X3V5T2R1M0KAB",
       "source": "/apps/example-fitness",
       "type": "org.example.fitness.workout.completed.v1",
       "time": "2026-11-30T07:42:10Z",
       "datacontenttype": "application/json",
       "data": { "text": "Morning 5k run, 31 minutes.", "distance_m": 5120 }
     }'
   ```

   Or natively, e.g. Python with `nats-py`:

   ```python
   import json, nats
   from ulid import ULID

   async def publish(nc, data):
       js = nc.jetstream()
       ev = {
           "specversion": "1.0", "id": str(ULID()),
           "source": "/apps/example-fitness",
           "type": "org.example.fitness.workout.completed.v1",
           "datacontenttype": "application/json", "data": data,
       }
       await js.publish(
           "wakari.evt.example-fitness.workout.completed",
           json.dumps(ev).encode(),
           headers={"Nats-Msg-Id": ev["id"],
                    "Content-Type": "application/cloudevents+json"},
       )
   ```

5. **Include a `text` field** with a one-line human summary, and a `url` back to the item in your
   app when there is one. That's all the core needs to make the
   event searchable.
6. **Make retries safe:** generate the `id` once per real-world fact and reuse it on retry.
7. **Optional: publish a JSON Schema** and set `dataschema`, so others can build on your events.
8. **Optional: subscribe** to Wakari's own events (`wakari.evt.core.>`) by creating your own durable
   consumer, e.g. to show "new notes about health" in your app.

What not to send: secrets, access tokens, raw audio/images (use a reference), or high-frequency
telemetry (sensor readings every second). Aggregate first, or mark it `retention: ephemeral`.

## 10. Running it

Two supported ways, both in `deploy/bus/`:

- **macOS, native (recommended on a Mac):** `brew install nats-server`, then load the launchd
  agent in `deploy/bus/launchd/`. Lowest overhead, starts at login.
- **Docker Compose (Linux, or if you prefer containers):** `deploy/bus/docker-compose.yml` runs
  `nats` and the gateway with ports published on `127.0.0.1` only.

Operations: the `nats` CLI (`nats stream info WAKARI_EVENTS`, `nats consumer report`,
`nats sub 'wakari.evt.>'`) covers day-to-day inspection. The monitoring endpoint on `:8222` can feed
any dashboard.

## 11. Versioning and evolution

- Additive changes to `data` (new optional fields) need no version bump. Consumers ignore unknown
  fields.
- Breaking changes publish a new `type` (`…v2`), ideally alongside `…v1` for a transition period.
- The envelope itself is pinned to CloudEvents 1.0.
- If Wakari ever needs multiple machines, NATS supports leaf nodes and clustering without changing
  subjects or envelopes.

## 12. Build plan

1. `deploy/bus/` configs and stream definition (this PR).
2. Knowledge core: intake consumer, `events` table, job queue, generic handler.
3. Inbox watcher publishing `wakari.capture.created.v1`.
4. `wakari-gateway` (Python, separate process) with token auth, validation, batch support.
5. `wakari bus add-app` helper.
6. JSON Schemas for Wakari's own types; contract tests that validate examples.
7. Later: outbound webhooks (push delivery for subscribers that can't hold a NATS connection),
   blob store for cross-device payloads, `cmd` subjects.

## 13. Open questions

1. **Gateway packaging.** Decided: Python for both core and gateway. Still open: whether the
   gateway ships as its own small package or as a second entry point of the core package (the
   draft assumes the latter).
2. **Retention numbers** (30 days / 5 GB / 1 h dedup window, 256 KB max event): guesses.
3. **Gateway port 7480:** arbitrary, chosen to avoid common dev ports.
4. **`text` convention** (§3.4) vs. a dedicated extension attribute: `text` is simpler for
   integrators; an extension would keep `data` untouched.
5. **Type prefix for Wakari's own events** is plain `wakari.` rather than a reverse-DNS domain,
   because the project doesn't own one. Easy to change before anything ships.
