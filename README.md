# Morrow

A single-owner Telegram assistant that remembers conversations, follows up on unfinished topics and can change its own code. Runs on your machine with Docker Compose and a [FreeHand](https://github.com/microsoft/FreeHand) ChatGPT sign-in.

> “I have a final interview tomorrow morning. I'm nervous.”
>
> Morrow can offer support now, then check in after the interview if the topic is still relevant.

## Start on Linux

You need Docker with Compose v2, a Telegram bot token from [BotFather](https://t.me/BotFather), your numeric Telegram user ID and a ChatGPT account that permits FreeHand plan usage. Model calls count toward your plan. No model API key is required.

```sh
git clone https://github.com/averagedigital/morrow.git
cd morrow
cp .env.example .env
chmod 600 .env
```

Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_OWNER_ID` and your IANA `TIMEZONE` in `.env`. Leave `MORROW_MODEL` empty to use FreeHand's default or specify a model available on your plan.

**Self-editing is enabled in the standard Compose setup.** A requested change can run with the bot's permissions, including access to its Telegram token and database. FreeHand has a shell, network access and its own sign-in. Use a dedicated machine or VM and protect the volumes. For a read-only application workspace, use the alternative below.

For a remote Linux host, connect with SSH forwarding before starting the login. Run this from the computer that opens the browser, replacing `your-server` with your SSH destination.

```sh
ssh -L 1455:127.0.0.1:1455 your-server
```

From the project directory on the server, run the one-time login. Open the printed link in your browser and approve ChatGPT plan usage. Keep port 1455 free on both ends. The login container uses host networking for FreeHand's loopback callback. Never share the sign-in link or callback.

```sh
docker compose run --rm --build login
docker compose up -d --build --wait
docker compose ps
```

Open the bot's private chat and send a message. The two long-running containers use outbound connections and a local Unix socket. Login persists in the `home` volume. Repeat the login command if the authorization expires.

### Read-only application workspace

After login, use this command instead of the standard startup. It runs the packaged code, disables release tools and mounts the draft read-only. FreeHand still has a writable home and a shell.

```sh
docker compose -f compose.yaml -f compose.readonly.yaml up -d --build --wait
```

## Talk to Morrow

- “Every Friday at 4 pm, ask what I shipped this week.”
- “Pause spontaneous check-ins.”
- “Quote the part of my message about the train and correct your previous answer.”
- “Research two approaches in separate threads and compare them.”
- “Add a word count to your diagnostics. Tell me when the update is running.”

Morrow supports text, images, local voice transcription, synthesized English and Russian voice replies, saved stickers and GIFs, reactions and multi-message replies. Voice input downloads the multilingual Tiny model on first use. Web search depends on the selected model and account. A follow-up is a model decision. Use an explicit reminder for a specific time.

The orchestrator can handle up to three additional questions during a long turn. Changes to the shared draft run one at a time. Direct text conversations include the latest 20 messages, a rolling summary and a short list of open tasks. Background summaries use the signed-in model.

For older messages the orchestrator can run `morrow-tool history_md` in its shell. The command returns a Markdown file path. The file is shared with the lab for the duration of the turn and removed on completion or at the next startup after an interruption.

## Controls and storage

| Setting | Default | Effect |
| --- | --- | --- |
| TIMEZONE | UTC | Scheduling and quiet hours |
| QUIET_START / QUIET_END | 22 / 9 | Suppress unsolicited messages overnight |
| DAILY_LIMIT | 5 | Maximum autonomous messages per local day |
| COOLDOWN_SECONDS | 10800 | Minimum spacing between autonomous messages |
| ACTIVE_SECONDS | 1800 | Silence after your last message |

Explicit reminders follow the requested schedule. Restart with the same Compose command after changing settings. Use `docker compose logs --tail 60 bot lab` for service errors. Ask Morrow for its diagnostics to inspect recent failures, the queue and release state.

- **store** contains the SQLite database, media, memory, bounded event logs, speech models and local releases.
- **workspace** contains editable application code, tests and prompts.
- **home** holds FreeHand authorization, sessions and agent-created files.
- **socket** carries local tool calls and temporary conversation exports.

Back up the first three volumes together while the services are stopped. Keep backups private. Normal shutdown with `docker compose down` retains volumes. Removing volumes erases state. The supervisor checks syntax and watches startup, retaining the previous release for startup rollback. It cannot undo data changes or detect every behavior regression. Local releases take precedence over a newly built image. Use read-only mode to boot the packaged version for recovery.

The assistant sends relevant context to the model provider. Material may remain in FreeHand sessions after removal from chat memory. The background review uses operational metadata to compare diagnostic suggestions in both orders, at most once per day when errors exist. It can save a diagnostic hint after both comparisons favor it. It cannot deploy code. This is a small adaptation of an idea from [Harness²](https://github.com/google-research/harness2).

## Development

Use Python 3.12 and uv. Run `uv sync --frozen`, `uv run pytest -q` and `uv run ruff check .`. The tests use local fixtures. FreeHand is pinned in the lab image. Its background model adapter uses version-specific Python interfaces, so verify sign-in, tool calls and proactive review when upgrading.

## License

Morrow is source-available under [MIT + NO CLAUDE 1.0](LICENSE). The exclusion in section 2 applies. See [third-party notices](docs/upstream/UPSTREAM.md) for the MIT-licensed follow-up components.
