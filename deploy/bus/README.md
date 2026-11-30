# Wakari event bus: deployment

Config sketches for the bus described in [docs/design/event-bus.md](../../docs/design/event-bus.md).
Everything listens on `127.0.0.1` only.

| File | Purpose |
|---|---|
| `nats-server.conf` | Native nats-server config (macOS/Linux). |
| `nats-server.docker.conf` | Same, for the container. |
| `auth.example.conf` | Per-app users and subject permissions. Copy to `auth.conf` (git-ignored). |
| `streams/wakari-events.json` | The `WAKARI_EVENTS` stream definition. |
| `consumers/knowledge-core.json` | The knowledge core's durable consumer. |
| `docker-compose.yml` | Run the bus in Docker. |
| `launchd/` | Run the bus as a login agent on macOS. |

## Quick start (macOS, native)

```sh
brew install nats-server nats-io/nats-tools/nats
cd deploy/bus
cp auth.example.conf auth.conf
nats server passwd            # run once per user, paste each hash into auth.conf
./launchd/install.sh

# Create the stream and the core's consumer (idempotent; the core will also do this itself).
nats --user knowledge-core --password '<password>' stream add --config streams/wakari-events.json
nats --user knowledge-core --password '<password>' consumer add WAKARI_EVENTS --config consumers/knowledge-core.json

# Watch events go by
nats --user knowledge-core --password '<password>' sub 'wakari.evt.>'
```

## Quick start (Docker)

```sh
cd deploy/bus
cp auth.example.conf auth.conf   # set real hashes
docker compose up -d
```

Then create the stream and consumer as above.
