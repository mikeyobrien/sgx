# sgx — SuperGrok X CLI

**A CLI for high-quality X search, deep multi-agent research, and persistent research threads — with native login and great ergonomics for both humans and agents.**

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)

---

## The Problem

You already have powerful access to Grok via Hermes and your SuperGrok subscription (OAuth). But every time you want to use the *privileged* server-side tools (`x_search`, multi-agent research on `grok-4.20-multi-agent`, etc.) from the terminal or another agent, you either:

- Duplicate OAuth flows
- Fall back to weaker public APIs
- Write one-off scripts that don't integrate with your existing tools and workflows

## The Solution

`sgx` is a tiny, auditable CLI that gives you first-class access to xAI's privileged server-side tools.

You can either:
- Run `sgx auth login` once (browser OAuth against your SuperGrok subscription), or
- Reuse your existing Hermes credentials automatically.

No duplicated OAuth flows. No separate API keys required for the good experience. Just `sgx` in your terminal.

### Why Use sgx?

| Feature                    | sgx                                   | Plain xAI SDK / curl          | Hermes alone                  |
|---------------------------|---------------------------------------|-------------------------------|-------------------------------|
| Native login (`sgx auth login`) | Yes (first-class)                  | No                            | N/A                           |
| Reuses Hermes OAuth       | Yes (automatic fallback)              | No (API key only)             | Yes (inside Hermes)           |
| Privileged `x_search`     | Yes                                   | Limited                       | Yes (inside Hermes)           |
| Multi-agent research      | First-class (`--agents 16`)           | Manual                        | Not exposed                   |
| Persistent threads        | Yes (`sgx thread`)                    | No                            | No                            |
| Agent-first design        | Yes (full `--json`, structured errors, official skill) | Basic | Limited |
| No duplicated auth        | Yes                                   | No                            | N/A                           |

---

## Quick Example

```bash
# Install once
uv tool install git+https://github.com/mikeyobrien/sgx   # or from local clone

# First run (pick one)
sgx auth login                # one-time browser login (recommended for standalone use)
sgx auth device-login         # copy a device code/key when browser callback is inconvenient
# or just run any command and it will fall back to your existing Hermes credentials automatically

sgx doctor                    # shows exactly which credential source is active

# Fast X search (privileged)
sgx search "grok 4.3 reactions" --count 5

# Deep multi-agent research (4 or 16 agents)
sgx research "Compare approaches to long-running personal AI agents" --agents 4 --web

# Beautiful visual HTML output + auto-open in browser (new!)
sgx research "State of the art techniques for persistent memory in agents" --agents 4 --web --html --open

# Persistent research thread (remembers across days)
sgx thread new research-2026
sgx thread send research-2026 "Start by researching memory architectures..."
sgx thread show research-2026 --limit 8
```

---

## Design Philosophy

- **Native when you want it, seamless reuse when you don't** — `sgx auth login` gives you a first-class credential store. If you already use Hermes, `sgx` automatically falls back to it with zero configuration.
- **Agent-first design** — Built for other agents. Every command has stable `--json` + structured errors. New `--html --open` flag turns research into beautiful visual HTML explainers that can be automatically opened in the browser. Includes an official Claude skill for agents.
- **Tiny and auditable** — TDD-built, minimal dependencies, no magic.
- **Progressive power** — Start with fast `search`, graduate to `research` and persistent `thread` when you need depth.
- **Honest about cost** — Multi-agent research and privileged tools cost real money. `sgx` makes the trade-offs visible.

---

## Installation

**Recommended (uv tool):**

```bash
uv tool install git+https://github.com/mikeyobrien/sgx
```

**From source (development):**

```bash
git clone https://github.com/mikeyobrien/sgx ~/projects/sgx
cd ~/projects/sgx
uv sync
uv run sgx doctor
```

**One-liner (recommended for agents & scripts):**

```bash
uvx --from git+https://github.com/mikeyobrien/sgx sgx --help
```

This runs the latest version without permanent installation. Perfect for agents.

---

## Quick Start

1. Install `sgx` (see Installation above).
2. Authenticate once:
   ```bash
   sgx auth login
   # or, on remote/headless machines:
   sgx auth device-login
   ```
   (Browser login will automatically detect if you already have the official Grok CLI or Hermes credentials.)
3. Verify everything is working:
   ```bash
   sgx doctor
   ```
4. Start using it:
   ```bash
   sgx search "grok 4.3" --count 5
   sgx research "your question here" --agents 4 --web
   ```

**If you're building an agent or using Claude Code:** See the "For Agents & Claude Code" section below to install the official skill that teaches agents the best ways to use `sgx`.

---

## Authentication

`sgx` supports four credential sources, tried in this order:

1. **Native sgx store** (`~/.sgx/auth.json`) — created by `sgx auth login`
2. **Hermes SuperGrok OAuth** (`~/.hermes/auth.json`) — automatic fallback for existing Hermes users
3. **Official Grok CLI** (`~/.grok/auth.json`) — automatic fallback if you use the official `grok` CLI
4. **`XAI_API_KEY`** — from the environment or `~/.hermes/.env`

This means:
- If you run `sgx auth login` once, `sgx` will always prefer those credentials.
- If you never run `sgx auth login`, it will transparently use Hermes (or your API key) exactly like before.

### Auth Commands

| Command              | Description |
|----------------------|-------------|
| `sgx auth login`     | Open your browser and log in with your SuperGrok subscription (PKCE OAuth). If it detects existing credentials from the official Grok CLI (`~/.grok/auth.json`), it will offer to import them instead of forcing a new browser flow. Stores the token in `~/.sgx/auth.json`. Supports `--no-browser`. |
| `sgx auth device-login` | Start OAuth device login for remote/headless terminals. Shows a verification URL and user code/key, then polls until authorization succeeds or expires. Stores the token in `~/.sgx/auth.json`. With `--json`, emits newline-delimited JSON: an immediate `authorization_required` record followed by terminal success or error. Also available as `sgx device-login`. |
| `sgx auth status`    | Show which source is currently active and a masked view of the token. |
| `sgx auth logout`    | Clear only the native sgx credentials (Hermes and `XAI_API_KEY` are untouched). |

**Example first-time flow (standalone):**

```bash
sgx auth login
# or: sgx auth device-login
sgx auth status          # should now show "xai-oauth" from native store
sgx search "grok 4.3" --count 3
```

---

## Commands

### Core

**`sgx search <query>`**  
Fast privileged X search.

```bash
sgx search "grok 4.3" --count 8 --json
sgx search "topic" --web --json

# Return full post text instead of truncated summaries
sgx search "topic" --full          # or -f

# Natural-language intent: an LLM preparser turns free-form text into structured search args
sgx search --prompt "what are people saying about grok 4.3 this week"   # or -p
```

| Flag | Description |
|------|-------------|
| `--count N` | Number of results to return. |
| `--web` | Include hybrid web + X search. |
| `--full` / `-f` | Return complete post text instead of truncated summaries. |
| `--prompt` / `-p` | Provide natural-language intent; an LLM preparser converts it into structured search arguments (this makes an extra billed LLM call). |
| `--json` | Machine-readable output. |

**`sgx research "<question>"`**  
Deep multi-agent research using `grok-4.20-multi-agent`.

```bash
sgx research "your question" --agents 4 --web --json
sgx research "..." --agents 16 --json

# Generate a beautiful standalone visual HTML explainer
sgx research "your question" --agents 4 --web --html

# Generate + automatically open in browser
sgx research "your question" --agents 4 --web --html --open
```

> **Cost note:** `--html` (and `--open`, which implies it) makes an **additional billed LLM call** (`grok-4.7`) to render the visual explainer, on top of the research request itself. Skip it when you only need the text or `--json` output. The same applies to `--html`/`--open` on `sgx search`.

### Threads

- `sgx thread new <name> [--force]`
- `sgx thread send <name> "message" [--web]`
- `sgx thread list` — `--json` returns `{"status": "success", "threads": [...]}`
- `sgx thread show <name> [--limit N]`
- `sgx thread delete <name>` — irreversible; there is no undo

Example:
```bash
sgx thread new project --json
sgx thread send project "next step..." --json
sgx thread delete project --json
```

All commands support `--json`. Every response reports `"usage"` where the API
returns it, so callers can see billed tokens without a separate billing view.

### Cost guardrails

- `sgx search --dry-run` / `sgx research --dry-run` print the resolved
  query, model, filters and tools **without** calling xAI (free).
- `SGX_MAX_AGENTS` (default `16`) caps `--agents`; set it to `4` on a shared
  box to make the expensive tier opt-in.
- Over MCP: `SGX_MCP_MAX_CONCURRENT_RESEARCH` (default `1`) bounds simultaneous
  research runs and `SGX_MCP_RESEARCH_TIMEOUT` (default `240`) keeps a run under
  the client's tool-call cutoff.

---

## Use sgx from Claude (remote MCP connector)

`sgx` can run as a remote MCP server and be added to Muse as a **custom
connector**, so claude.ai / Desktop / mobile / Claude Code can call
`x_search`, `research`, and the thread tools directly:

```bash
# On an always-on host with sgx credentials (sgx doctor must pass):
export SGX_MCP_PASSWORD="$(openssl rand -base64 18)"
export SGX_MCP_ISSUER_URL="https://your-public-host.example.net"
uv run --extra mcp sgx mcp --transport http
```

Then in Muse: **Customize → Connectors → + → Add custom connector**, URL
`https://your-public-host.example.net/mcp`, Connect, and enter the password
on sgx's consent page (OAuth with Dynamic Client Registration — no client
ID/secret to configure). Full guide, including a systemd + Tailscale Funnel
deployment and an end-to-end smoke test: **[docs/remote-mcp.md](docs/remote-mcp.md)**.
Local stdio mode (`sgx mcp`) works too for same-machine MCP clients.

## For Agents & Claude Code

`sgx` was built with agents in mind. It offers:

- Stable `--json` output on every command
- Structured error responses
- `--html --open` to turn research into beautiful, self-contained visual HTML explainers (powered by a Nico Preme-style visual explainer prompt). Note: `--html`/`--open` makes an extra billed `grok-4.7` LLM call to render the explainer.

### Recommended: Load the official skill

```bash
cp -r skills/sgx-for-agents ~/.claude/skills/sgx
```

This teaches agents the best patterns for using `sgx` (auth, when to use threads vs research, `--html` usage, etc.).

Future one-command distribution:
```bash
npx -y @claude-skills/sgx
```

See `skills/sgx-for-agents/SKILL.md` for the full skill definition.

---

## Architecture

```
Your Terminal / Other Agents
        │
        ▼
   sgx CLI (this repo)
        │
        ├─► ThreadStorage (local ~/.sgx/threads/)
        │
        ▼
   get_xai_auth()  (native ~/.sgx/auth.json → Hermes fallback → XAI_API_KEY)
        │
        ▼
   xAI Responses API (privileged server-side tools)
        │
        ├─► x_search
        ├─► web_search
        ├─► multi-agent research (grok-4.20-multi-agent)
        └─► stateful conversation (previous_response_id)
```

---

## Troubleshooting

**"No xAI credentials found"**
- Run `sgx auth login` (browser callback) or `sgx auth device-login` (copy code/key), or ensure you have either Hermes SuperGrok OAuth or `XAI_API_KEY` set.

**Multi-agent is expensive / slow**
- Use `--agents 4` (or `--effort low`) for most work. Reserve 16 agents for truly hard questions.

**Thread history feels truncated**
- Use `sgx thread show <name> --limit 20` (default is 10).

**`sgx doctor` exits non-zero**
- That is the contract: `ready: false` (token rejected, no network) exits `1` so
  scripts and agents can gate on it. Fix credentials, then re-run.

**"Too many failed attempts" on the MCP consent page**
- Ten failures per client address, and thirty globally per ten minutes. Restart
  the service or wait out the window.

**Rate limits and 5xx**
- 429/502/503/504 are retried with backoff (honouring `Retry-After`); POSTs only
  retry 429 because a 5xx may already have been processed and billed.

---

## Limitations

- Only supports the privileged Responses API surface (not the full public OpenAI-compatible chat completions).
- Multi-agent model (`grok-4.20-multi-agent`) and some advanced tools require appropriate xAI tier.
- Persistent threads are local + server-side (30-day server retention for response objects).
- No image/video/TTS support yet (planned).

---

## FAQ

**Q: Is this just a wrapper around the official xAI SDK?**  
No. It deliberately uses the raw Responses API + the exact server-side tools (`x_search`, multi-agent orchestration) that are not fully exposed in the public SDKs.

**Q: Can other agents call sgx?**  
Yes — this is a primary design goal. All commands support stable `--json` output and structured errors. For best results, load the official **sgx skill** (see the "For Agents & Claude Code" section above). It teaches agents the correct patterns for authentication, search vs research vs threads, and error handling.

**Q: Does it work without Hermes?**  
Yes — just set `XAI_API_KEY`.

---

## License

MIT — see [LICENSE](LICENSE).
