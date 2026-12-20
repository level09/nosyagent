<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/wordmark-white.svg">
    <img src="docs/wordmark.svg" alt="nosy" height="72">
  </picture>
</p>

<p align="center"><strong>A personal assistant with a memory you can read, correct and delete.</strong><br>Built with <a href="https://pypi.org/project/stkit/">stkit</a>.</p>

Nosy lives in Telegram. It remembers what you tell it, follows up on what you said you would do,
reminds you, and can send a short brief each morning with your calendar and what is still open.
The facts it keeps about you are a plain list on a web page, where you can confirm, edit or remove
any line.

![The memories page](docs/memories.png)

## What it does

- **Memory you control.** Each fact is one row. The assistant adds notes as you talk; you confirm,
  correct or delete them at `/memories/`. Only you can mark a memory as confirmed. Replies also
  draw on open commitments and your last 20 messages; clear that history at `/assistant/`.
- **Commitments.** Say "I'll send the invoice Friday at 15:00" and it is recorded. At the due time
  Nosy asks how it went, with Done, Tomorrow and Drop it buttons. A commitment with no time is
  listed at `/commitments/` but gets no check.
- **Reminders and routines.** One-off or repeating (daily, weekdays, weekly), in your time zone.
- **Morning brief.** Set a time at `/assistant/` and Nosy sends today's calendar, open commitments
  and the day's reminders. The calendar is a read-only HTTPS or webcal iCal link that works without
  a login, such as the private address Google, Apple and Outlook offer, up to 10 MiB.
- **Web search** and reading web pages.
- **Photos.** Send a picture with a question.
- **Automations.** One webhook, `POST /events`, lets n8n, Zapier or a script send Nosy a
  message, a fact to remember, or something to read and answer in the chat.
- **Usage.** `/usage/` shows messages, tokens and an estimated cost per day.

## Quick start

You need [uv](https://docs.astral.sh/uv/), and either an Anthropic API key or the `ant` CLI.

```bash
git clone https://github.com/level09/nosyagent.git nosy && cd nosy
uv sync
cp .env-sample .env
echo "SECRET_KEY=$(openssl rand -hex 32)" >> .env
echo "SECURITY_PASSWORD_SALT=$(openssl rand -hex 32)" >> .env
uv run stk db upgrade
uv run stk install -e you@example.com      # prints a generated password
```

Give it access to Claude: set `ANTHROPIC_API_KEY` in `.env`, or run `ant auth login` as the same
user account that runs Nosy. Then try it in the terminal:

```bash
uv run stk chat you@example.com "Hi, I live in Lisbon and I prefer short answers."
```

## Telegram

1. Create a bot with [@BotFather](https://t.me/BotFather). Add its token to `.env` as
   `TELEGRAM_BOT_TOKEN`, and set `TELEGRAM_WEBHOOK_SECRET` to a long random string.
2. Start the web app and the worker, each in its own terminal. Restart both after changing `.env`.

   ```bash
   uv run stk run                    # http://localhost:5000
   uv run stk worker                 # sends reminders, checks, briefs and automation messages
   ```

3. Point the bot at the app. It needs a public HTTPS address; for a local test, a tunnel such as
   `cloudflared tunnel --url http://localhost:5000` works.

   ```bash
   uv run stk telegram-webhook https://<host>/telegram/webhook
   ```

4. Message the bot. An unlinked chat gets its chat id back. Link it to your account:

   ```bash
   uv run stk link you@example.com <chat id> --timezone Europe/Lisbon
   ```

Only private chats are answered, and only once linked. Time zone, brief time and calendar link can
be changed later at `/assistant/`.

## Automations

Create a token at `/assistant/`, then:

```bash
curl -X POST https://<host>/events \
  -H "Authorization: Bearer $NOSY_TOKEN" -H "Content-Type: application/json" \
  -d '{"type": "ask", "text": "New mail from the bank: your card expires in May."}'
```

| `type` | What happens |
|---|---|
| `notify` | The text is sent to your chat without calling the model. |
| `remember` | The text is saved as an unconfirmed memory, marked as added by an automation. |
| `ask` | The assistant reads it and answers in your chat. |

`text` is 1 to 8,000 characters. A `202` response means the event is queued; the worker delivers
it, and `notify` and `ask` need a linked Telegram chat. Automation text is labelled for the model
as information, not instructions, but that is a prompt rule, not a hard guarantee: connect only
sources you trust.

## Settings

| Variable | Default | |
|---|---|---|
| `ANTHROPIC_API_KEY` | | Or `ant auth login` as the user that runs Nosy. Docker needs the key. |
| `NOSY_MODEL` | `claude-sonnet-5-5` | Prices for the usage page are in `nosy/settings.py`. |
| `TELEGRAM_BOT_TOKEN` | | From @BotFather. |
| `TELEGRAM_WEBHOOK_SECRET` | | Telegram sends it with every update; others are refused. |

## Deploy

Nosy is a standard [stkit](https://pypi.org/project/stkit/) app: one web process and one worker,
on SQLite or Postgres. `docker compose up` runs the web app, the worker, Postgres, Redis and
nginx; set the variables in the Docker section of `.env-sample` and provide TLS certificate files.

## Development

```bash
uv run stk test                     # unit tests, with the model and Telegram faked
uv run stk verify                   # lint, app checks, migration drift
uv run playwright install chromium  # once, for the next command
uv run stk smoke                    # the app's pages in a real browser
```

| Where | What |
|---|---|
| `nosy/assistant/agent.py` | `reply()`: one turn, used by Telegram, the CLI, automations and tests |
| `nosy/assistant/tools.py` | the tools the model can call: add a `@beta_async_tool` function in `tools_for()` and return it |
| `nosy/assistant/reminders.py` | reminders and routines as durable jobs |
| `nosy/assistant/commitments.py` | commitments and their due-time check |
| `nosy/assistant/agenda.py`, `brief.py` | the calendar reader and the morning brief |
| `nosy/assistant/telegram.py` | the webhook and Bot API calls |
| `nosy/assistant/events.py` | the inbound webhook for automations |
| `nosy/assistant/views.py` | the settings, commitments and usage pages |
| `nosy/memory/` | the memory table and its page |

Contributor and agent guidance is in `CLAUDE.md`.

## Earlier versions

Version 3 is a rewrite on stkit. Version 2 (brain file, entity triples, memory decay) is kept on
the [`v2`](https://github.com/level09/nosyagent/tree/v2) branch.

## License

MIT
