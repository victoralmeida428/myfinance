# myfinance

## Multi-account bot

The Telegram bot can serve several people from the same bot token. Each account
has its own Telegram user ID, Pluggy credentials, any number of Pluggy items and
its own SQLite database.

1. Copy the example and fill in the real account data:

   ```sh
   cp accounts.example.toml accounts.toml
   chmod 600 accounts.toml
   ```

2. Keep credentials in `.env`. Accounts without explicit `*_env` fields read
   `ACCOUNT_<ID>_PLUGGY_CLIENT_ID` and `ACCOUNT_<ID>_PLUGGY_CLIENT_SECRET`.

3. `accounts.toml` and `.env` are git-ignored and never go into the Docker
   image. In Docker the account list travels as `ACCOUNTS_TOML_B64` instead of
   a mounted file — `make up` and `make deploy` encode the local file for you.

4. Start the bot with `make run` locally or `make up` / `make deploy` in Docker.
   The bot refuses to start when the account list is missing; `make up` and
   `make deploy` also check for the file before starting.

### Deploying where the file cannot be mounted

On a PaaS that clones the repository, `accounts.toml` is simply not there, and
a bind mount makes it worse: Docker answers a missing source by creating a
*directory* in its place, which the loader rejects. Pass the document itself
instead:

```sh
base64 -w0 accounts.toml
```

Put the result in `ACCOUNTS_TOML_B64` in the service environment. When it is
set it replaces the file entirely; relative `database_path` values still
resolve against `ACCOUNTS_FILE`'s directory, so they land in the data volume.

Note that platform-level variables are not always inherited by services. On
Dokploy, each service must reference them explicitly in its own Environment
(`TELEGRAM_BOT_TOKEN=${{project.TELEGRAM_BOT_TOKEN}}`); until it does, the
generated `.env` is empty. The `${VAR:?}` guards in `compose.yaml` make that
fail by name up front instead of crash-looping a started container.

## Agentic chat

With `AGENT_ENABLED=true` the free-form chat stops being a classifier. Instead
of routing each message to a single use case, the model is handed the finance
tools and decides which queries to run, how many times and with which filters,
then writes the reply. That is what makes composed questions work — "gastei
mais com delivery em setembro ou em outubro?" becomes two queries and one
answer.

Registering an expense (`almoço hoje 45`), `/comandos`, help and income stay on
the deterministic path. The agent only handles questions, and whenever it
cannot answer — provider down, step budget spent, empty reply — the previous
deterministic path answers instead. With `AGENT_ENABLED` unset, nothing
changes.

Every amount the model quotes comes from a tool payload, which carries both the
integer cents and the pt-BR string. The prompt forbids arithmetic, so the bot
never shows a number the model computed itself.

## MCP server

The same tools are served over MCP, so Claude Code or Claude Desktop can query
your finances directly:

```sh
claude mcp add myfinance -- uv --directory $PWD run python mcp_server.py
```

Or inspect them by hand:

```sh
npx @modelcontextprotocol/inspector uv run python mcp_server.py
```

One process serves one account (`--account <id>`, defaulting to the first in
`accounts.toml`), because putting two people's finances in a single tool
namespace would let one question read the other's data. Two accounts means two
entries in the MCP client's config. The server needs no LLM key — the model
lives in the client.
