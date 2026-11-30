# ABOUTME: Typer CLI entrypoint for sgx — search, research, threads, and doctor
# ABOUTME: Clean human + machine (--json) output; reuses the auth + client layers built via TDD

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from typing import Any, NoReturn, Optional

import typer
from rich import print as rprint
from rich.console import Console
from rich.table import Table

from . import __version__
from .auth import XaiAuthStore, resolve_credentials
from .auth_login import login_xai_device_oauth, login_xai_oauth
from .client import (
    BUILTIN_TOOLS,
    DEFAULT_MODEL,
    MULTI_AGENT_MODEL,
    VALID_EFFORTS,
    create_response,
    multi_agent_research,
    normalize_date_range,
    probe_connectivity,
    slim_search_result,
    x_search,
)
from .threads import (
    ThreadNameCollisionError,
    ThreadNotFoundError,
    ThreadStorage,
    thread_turns,
)

import tempfile
import webbrowser
from pathlib import Path


def _handle_cli_error(
    e: Exception,
    prefix: str = "Error",
    json_output: bool = False,
    compact_json: bool = False,
    exit_code: int = 1,
    extra: Optional[dict[str, Any]] = None,
) -> NoReturn:
    """Standard error handler supporting both human and machine (--json) output."""
    if json_output:
        error_obj: dict[str, Any] = {
            "status": "error",
            "error": str(e),
            "type": e.__class__.__name__,
        }
        if extra:
            error_obj.update(extra)
        if compact_json:
            typer.echo(json.dumps(error_obj, separators=(",", ":"), default=str))
        else:
            typer.echo(json.dumps(error_obj, indent=2, default=str))
    else:
        rprint(f"[red]{prefix}:[/red] {e}")
    raise typer.Exit(exit_code)


def _max_agents_cap() -> int:
    """Operator-configurable ceiling for --agents (env: SGX_MAX_AGENTS)."""
    try:
        return max(1, int(os.environ.get("SGX_MAX_AGENTS", "16")))
    except ValueError:
        return 16


def _effective_agents(agents: int, effort: str) -> int:
    """Agents a run will actually use: explicit --agents, else effort's default."""
    if agents:
        return agents
    return 16 if effort in ("high", "xhigh") else 4


def _strip_code_fences(text: str) -> str:
    """Remove a wrapping markdown code fence (```lang ... ```), if present."""
    stripped = text.strip()
    m = re.fullmatch(r"```[a-zA-Z0-9]*[ \t]*\n([\s\S]*?)\s*```", stripped)
    return m.group(1).strip() if m else stripped


def _generate_visual_html_explainer(
    content: str,
    title: str,
    html_dir: Optional[str] = None,
) -> str:
    """
    Turn research or search output into a premium self-contained visual HTML explainer
    using the style and quality bar from Nico Preme's visual explainer skill.
    """
    system_prompt = """You are an expert visual explainer following Nico Preme's Visual Explainer methodology.

Your job: Turn the provided research/search content into a beautiful, self-contained, standalone HTML5 artifact.

Strict requirements:
- Output ONLY a complete, valid <!DOCTYPE html> ... </html> document. Nothing before or after.
- Single-file: all CSS and JS must be embedded (use Tailwind via CDN + custom styles).
- Aesthetic: deep navy/black background, glassmorphism panels with subtle borders, cyan (#67e8f9), blue, violet accents. Crisp modern typography.
- Semantic colors: cyan=active/primary, blue=information, violet=latent/agentic, amber=tradeoffs/warnings, emerald=success.
- Structure: Clear title, one-sentence "teaching kernel", well-organized sections, visual models (SVG diagrams preferred), key takeaways at the bottom.
- Interactivity: Add meaningful interactions (hover states, simple tabs/accordions, toggles, or sliders) that help understanding. Respect prefers-reduced-motion.
- Quality bar: A non-expert should understand the core idea in under 60 seconds. The visual state must match the explanation. No placeholder text or dead UI.
- Make it feel premium and educational, like something published to a high-end design system.

Focus on the most important insights from the content. Choose the best visual form (process stepper, architecture diagram, comparison, causal chain, etc.)."""

    user_prompt = f"""Research / Search Title: {title}

Content to visualize:
{content}

Generate the complete standalone visual HTML explainer now."""

    try:
        html_result = create_response(
            input=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            model="grok-4.7",
            tools=[],
        )
        html_content = _strip_code_fences(html_result.get("output_text", ""))

        # Determine output directory
        if html_dir:
            out_dir = Path(html_dir).expanduser()
            out_dir.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = Path(tempfile.gettempdir())

        safe_title = (
            "".join(c for c in title[:60] if c.isalnum() or c in " -_").strip().replace(" ", "-")
        )
        filename = f"sgx-explainer-{safe_title or 'result'}.html"
        filepath = out_dir / filename

        filepath.write_text(html_content, encoding="utf-8")
        return str(filepath)

    except Exception as e:
        raise RuntimeError(f"Failed to generate visual HTML: {e}") from e


app = typer.Typer(
    name="sgx",
    help="SuperGrok X — privileged xAI tools (X search, multi-agent research, persistent threads) using your sgx, Hermes, or Grok CLI OAuth — or an API key.",
    no_args_is_help=True,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"sgx {__version__}")
        raise typer.Exit()


@app.callback()
def _main(
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True, help="Show version and exit"
    ),
) -> None:
    pass


thread_app = typer.Typer(help="Manage persistent research threads (stateful conversations)")

app.add_typer(thread_app, name="thread")

auth_app = typer.Typer(help="Manage xAI credentials (sgx/Hermes/Grok CLI OAuth or API key)")

app.add_typer(auth_app, name="auth")


@app.command()
def search(
    query: Optional[str] = typer.Argument(
        None, help="Search query for X posts (optional when using --prompt)"
    ),
    count: Optional[int] = typer.Option(
        None,
        "--count",
        "-c",
        min=1,
        max=20,
        help="Number of results (1-20). Defaults to 5, or the value --prompt infers.",
    ),
    model: Optional[str] = typer.Option(
        None, "--model", "-m", help=f"Grok 4 model to use (default: {DEFAULT_MODEL})"
    ),
    web: bool = typer.Option(
        False, "--web", "-w", help="Also enable general web search (hybrid X + web results)"
    ),
    full: bool = typer.Option(
        False, "--full", "-f", help="Return full post text instead of truncated summaries"
    ),
    after: Optional[str] = typer.Option(
        None,
        "--after",
        "-A",
        help="Only return posts after this date (YYYY-MM-DD)",
    ),
    before: Optional[str] = typer.Option(
        None,
        "--before",
        "-B",
        help="Only return posts before this date (YYYY-MM-DD)",
    ),
    prompt: Optional[str] = typer.Option(
        None,
        "--prompt",
        "-p",
        help="Natural language description of what to search for. The preparser LLM will turn it into structured arguments.",
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
    raw: bool = typer.Option(
        False, "--raw", help="Include duplicative raw_text in output (debugging)"
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show the resolved query/model/filters without calling xAI (free)",
    ),
    html: bool = typer.Option(
        False, "--html", help="Generate a premium self-contained visual HTML explainer"
    ),
    open_browser: bool = typer.Option(
        False, "--open", "-o", help="Open the generated HTML in the default browser"
    ),
    html_dir: Optional[str] = typer.Option(
        None, "--html-dir", help="Directory to save the HTML file (default: /tmp)"
    ),
):
    """Search X (and optionally the web) using xAI's server-side tools."""
    try:
        if json_output and (html or open_browser):
            raise ValueError("--html/--open cannot be combined with --json")
        if dry_run and prompt:
            raise ValueError(
                "--dry-run cannot be combined with --prompt: the prompt preparser is "
                "itself a billed LLM call. Pass keywords instead to preview the plan."
            )
        # --prompt / -p mode: use preparser LLM to turn natural language into structured args
        if prompt:
            from .search_preparser import parse_search_intent

            try:
                parsed = parse_search_intent(prompt)
                # Parsed values act as defaults; explicit CLI flags always win.
                # count is Optional so an explicit --count 5 is not mistaken
                # for "the default" and clobbered by the preparser.
                if count is None:
                    count = parsed.count
                if after is None:
                    after = parsed.after
                if before is None:
                    before = parsed.before
                if not web:
                    web = parsed.web
                if not full:
                    full = parsed.full
                # Use parsed query unless user also gave a meaningful positional query
                if not query or not str(query).strip():
                    query = parsed.query
            except Exception as e:
                # stderr, so --json stdout stays machine-parseable
                Console(stderr=True).print(
                    f"[yellow]Warning:[/yellow] Preparser failed ({e}). Treating the prompt text as the raw search query."
                )
                # Fallback: use the prompt text itself as the query
                if not query or not str(query).strip():
                    query = prompt

        if not query or not str(query).strip():
            raise ValueError("Search query is required unless --prompt supplies one.")
        query_text = str(query).strip()
        effective_count = count if count is not None else 5

        if dry_run:
            after, before = normalize_date_range(after, before)
            plan = {
                "status": "success",
                "dry_run": True,
                "query": query_text,
                "count": effective_count,
                "model": model or DEFAULT_MODEL,
                "web": web,
                "full": full,
                "after": after,
                "before": before,
                "estimated_cost": "one billed xAI request (x_search)",
            }
            if json_output:
                typer.echo(json.dumps(plan, indent=2, ensure_ascii=False))
                return
            rprint("[bold]Dry run[/bold] — no xAI call made")
            rprint(f"  query:  {query_text}")
            rprint(f"  count:  {effective_count}")
            rprint(f"  model:  {model or DEFAULT_MODEL}")
            rprint(f"  web:    {web}   full: {full}")
            rprint(f"  after:  {after or '-'}   before: {before or '-'}")
            return

        result = slim_search_result(
            x_search(
                query_text,
                count=effective_count,
                model=model,
                web=web,
                full=full,
                after=after,
                before=before,
            ),
            include_raw=raw,
        )

        if json_output:
            typer.echo(json.dumps({**result, "status": "success"}, indent=2, ensure_ascii=False))
            return

        # Handle --html / --open for search results
        if html or open_browser:
            try:
                # Build a nice text representation for the explainer
                if result.get("results"):
                    explainer_text = "\n".join(
                        f"- {r.get('text', '')} ({r.get('url', '')})"
                        for r in result.get("results", [])
                    )
                else:
                    explainer_text = result.get("raw_text", "") or result.get("output_text", "")

                html_path = _generate_visual_html_explainer(
                    content=explainer_text,
                    title=f"X Search: {query_text}",
                    html_dir=html_dir,
                )

                if open_browser:
                    webbrowser.open(f"file://{html_path}")

                rprint(f"\n[green]✓ Visual HTML explainer generated:[/green] {html_path}")
                if html:
                    return

            except Exception as e:
                rprint(
                    f"[yellow]Warning:[/yellow] Could not generate visual HTML ({e}). Falling back to text."
                )

        # Pretty human output
        if result.get("web"):
            rprint(f"[bold]Hybrid Search[/bold] (X + Web)  (model: {result['model']})")
        else:
            rprint(f"[bold]X Search[/bold] (model: {result['model']})")
        rprint(f"Query: [italic]{query_text}[/italic]\n")

        results = result.get("results", [])
        if results and not result.get("web"):
            # Pure X structured results
            any_truncated = False
            for i, r in enumerate(results, 1):
                text = r.get("text", "")
                if "..." in text[-30:]:
                    any_truncated = True
                author = r.get("author") or ""
                created = r.get("created_at") or ""
                meta = f" ({author} • {created})" if author or created else ""
                rprint(f"[bold]{i}.[/bold] {r['url']}{meta}")
                rprint(f"   {text}\n")

            if any_truncated and not full:
                rprint(
                    "[dim]Some results were truncated. Use --full (or -f) to see the complete post text.[/dim]"
                )
        else:
            # Web-augmented or fallback: show the model's synthesized response
            text = result.get("raw_text", "").strip()
            if text:
                rprint(text)
            else:
                rprint("[yellow]No results found.[/yellow]")

        return

    except ValueError as e:
        _handle_cli_error(e, "Invalid option", json_output=json_output)
    except RuntimeError as e:
        _handle_cli_error(e, "Error", json_output=json_output)
    except Exception as e:
        _handle_cli_error(e, "Unexpected error", json_output=json_output, exit_code=2)


@app.command()
def research(
    query: str = typer.Argument(..., help="The deep research question to investigate"),
    effort: str = typer.Option(
        "low",
        "--effort",
        "-e",
        help="Advanced: low/medium/high/xhigh. Use --agents instead for most cases.",
    ),
    agents: int = typer.Option(
        0,
        "--agents",
        "-a",
        help="Number of collaborating agents: 4 (fast) or 16 (deep research). Recommended way to control depth.",
    ),
    tools: str = typer.Option(
        "web_search,x_search",
        "--tools",
        "-t",
        help="Comma-separated list of built-in tools to enable (web_search,x_search,code_execution)",
    ),
    web: bool = typer.Option(
        False, "--web", "-w", help="Ensure general web search is enabled (augments X search)"
    ),
    no_tools: bool = typer.Option(False, "--no-tools", help="Disable all server-side tools"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output full result as JSON"),
    raw: bool = typer.Option(
        False, "--raw", help="Include the full raw API response in output (debugging)"
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show the resolved effort/tools/model without calling xAI (free)",
    ),
    html: bool = typer.Option(
        False, "--html", help="Generate a premium self-contained visual HTML explainer"
    ),
    open_browser: bool = typer.Option(
        False, "--open", "-o", help="Open the generated HTML file in the default browser"
    ),
    html_dir: Optional[str] = typer.Option(
        None, "--html-dir", help="Directory to save the HTML file (default: /tmp)"
    ),
):
    """
    Deep multi-agent research using grok-4.20-multi-agent.

    Spins up a team of specialized agents (4 or 16) that collaborate in real time,
    use tools, and produce a high-quality synthesized answer.

    Use --agents 4 for quick focused research or --agents 16 for deep, thorough work.
    Use --web to ensure general web search is included.

    Use --html to turn the output into a beautiful standalone visual explainer HTML (using Nico Preme style).
    Use --open to automatically open it in your browser.

    Significantly more powerful (and expensive) than normal `sgx search`.
    """
    try:
        if json_output and (html or open_browser):
            raise ValueError("--html/--open cannot be combined with --json")
        # Handle --agents as a user-friendly alias for effort
        final_effort = effort
        if agents != 0:
            if agents == 4:
                final_effort = "low"
            elif agents == 16:
                final_effort = "high"
            else:
                raise ValueError("--agents only supports 4 or 16")

            if effort != "low":
                # stderr: stdout must stay parseable under --json
                Console(stderr=True).print(
                    f"[yellow]Note:[/yellow] --agents {agents} overrides --effort {effort}"
                )

        # Operational guard: an agent looping on research can burn quota fast.
        # The cap is checked against the agents the run will really use, so
        # "--effort high" cannot bypass it by leaving --agents unset.
        effective_agents = _effective_agents(agents, final_effort)
        max_agents = _max_agents_cap()
        if effective_agents > max_agents:
            raise ValueError(
                f"This run would use {effective_agents} agents, above "
                f"SGX_MAX_AGENTS={max_agents}. Raise SGX_MAX_AGENTS or use --agents 4."
            )

        if no_tools:
            tool_list = []
        else:
            tool_list = [t.strip() for t in tools.split(",") if t.strip()]

            if web and "web_search" not in tool_list:
                tool_list.append("web_search")

        if dry_run:
            # A dry run must still catch bad input: otherwise it "succeeds" for
            # a command that would fail after a long, billed run.
            if final_effort not in VALID_EFFORTS:
                raise ValueError(f"effort must be one of {sorted(VALID_EFFORTS)}")
            unknown = sorted(set(tool_list) - BUILTIN_TOOLS)
            if unknown:
                raise ValueError(f"Unknown tool(s) {unknown}. Supported: {sorted(BUILTIN_TOOLS)}")
            plan = {
                "status": "success",
                "dry_run": True,
                "query": query,
                "effort": final_effort,
                "agents": effective_agents,
                "tools": tool_list,
                "model": MULTI_AGENT_MODEL,
                "estimated_cost": "multi-agent run; ~110-150k input tokens and 12-14 tool calls at 4 agents",
            }
            if json_output:
                typer.echo(json.dumps(plan, indent=2, ensure_ascii=False))
                return
            rprint("[bold]Dry run[/bold] — no xAI call made")
            rprint(f"  query:  {query}")
            rprint(f"  effort: {final_effort}   agents: {plan['agents']}")
            rprint(f"  tools:  {', '.join(tool_list) or 'none'}")
            rprint(f"  model:  {MULTI_AGENT_MODEL}")
            return

        result = multi_agent_research(
            query,
            effort=final_effort,
            tools=tool_list if tool_list else [],
        )
        if not raw:
            # raw_response duplicates output_text and can be enormous
            result.pop("raw_response", None)

        if json_output:
            typer.echo(
                json.dumps(
                    {**result, "status": "success"}, indent=2, ensure_ascii=False, default=str
                )
            )
            return

        answer = result.get("output_text", "").strip()

        # Handle --html / --open using visual explainer style (Nico Preme style)
        if html or open_browser:
            try:
                html_path = _generate_visual_html_explainer(
                    content=answer,
                    title=query,
                    html_dir=html_dir,
                )

                if open_browser:
                    webbrowser.open(f"file://{html_path}")

                rprint(f"\n[green]✓ Visual HTML explainer generated:[/green] {html_path}")
                if html:
                    return

            except Exception as e:
                rprint(
                    f"[yellow]Warning:[/yellow] Could not generate visual HTML ({e}). Falling back to text output."
                )

        # Human-friendly output (only if we didn't exit for HTML)
        rprint(
            f"[bold]Multi-Agent Research[/bold]  (model: {result['model']}, effort: {result['effort']})"
        )
        rprint(f"Tools: {', '.join(result['tools_used']) or 'none'}")
        rprint(f"Query: [italic]{query}[/italic]\n")

        if answer:
            rprint(answer)
        else:
            rprint("[yellow]No final answer returned by leader agent.[/yellow]")

        # Usage summary
        usage = result.get("usage", {})
        if usage:
            total = usage.get("total_tokens", 0)
            tool_calls = usage.get("num_server_side_tools_used", 0)
            rprint(f"\n[dim]Usage: {total:,} tokens | {tool_calls} server-side tool calls[/dim]")

        return

    except ValueError as e:
        _handle_cli_error(e, "Invalid option", json_output=json_output)
    except RuntimeError as e:
        _handle_cli_error(e, "Error", json_output=json_output)
    except Exception as e:
        _handle_cli_error(e, "Unexpected error", json_output=json_output, exit_code=2)


@app.command()
def doctor(
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Show which credentials sgx will use and basic connectivity info."""
    console = Console()

    try:
        creds = resolve_credentials()
        provider = creds["provider"]
        source = creds.get("source", provider)
        base = creds["base_url"]
        diagnostics = creds.get("diagnostics", [])

        masked_key = _mask_token(str(creds["api_key"]))

        # Real probe in BOTH modes: --json consumers (agent preflight) must
        # not get ready=true for a token the API would reject.
        connectivity = probe_connectivity()
        ready = bool(connectivity.get("ok"))

        if json_output:
            result = {
                # An unready doctor is a failure, not a success: agents branch
                # on the exit code before they parse fields.
                "status": "success" if ready else "error",
                "credentials": {
                    "provider": provider,
                    "source": source,
                    "base_url": base,
                    "api_key_masked": masked_key,
                },
                "diagnostics": diagnostics,
                "connectivity": connectivity,
                "ready": ready,
            }
            if not ready:
                result["error"] = str(connectivity.get("detail") or "xAI API not reachable")
            typer.echo(json.dumps(result, indent=2, default=str))
            if not ready:
                raise typer.Exit(1)
            return

        table = Table(title="sgx doctor — credential status")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="green")

        table.add_row("Active provider", provider)
        table.add_row("Selected source", source)
        table.add_row("Base URL", base)
        table.add_row("API key (masked)", masked_key)

        console.print(table)

        for diagnostic in diagnostics:
            rprint(f"[yellow]Warning:[/yellow] {diagnostic}")

        if provider == "xai-oauth" and source == "hermes":
            rprint("\n[green]✓ Using Hermes SuperGrok OAuth (best experience)[/green]")
        elif provider == "xai-oauth":
            rprint(f"\n[green]✓ Using {source} xAI OAuth[/green]")
        else:
            rprint("\n[yellow]Using classic XAI_API_KEY (still works for search)[/yellow]")

        rprint("\nTrying a tiny connectivity check against the xAI API...")
        if ready:
            rprint(f"[green]✓ {connectivity['detail']}[/green]")
        elif connectivity.get("status_code") in (401, 403):
            rprint(f"[red]✗ {connectivity['detail']}[/red]")
        else:
            rprint(f"[yellow]Connectivity check: {connectivity['detail']}[/yellow]")

        if not ready:
            raise typer.Exit(1)

    except typer.Exit:
        # typer.Exit subclasses RuntimeError; re-raise before the error handlers
        # so the ready=false exit code is not rewritten as an error payload.
        raise
    except RuntimeError as e:
        _handle_cli_error(e, "Credential problem", json_output=json_output)
    except Exception as e:
        _handle_cli_error(e, "Unexpected error", json_output=json_output, exit_code=2)


# =============================================================================
# Thread Commands (Persistent Research Threads)
# =============================================================================


@thread_app.command("new")
def thread_new(
    name: str = typer.Argument(..., help="Name for the new research thread"),
    model: str = typer.Option("grok-4.7", "--model", "-m", help="Model to use for this thread"),
    force: bool = typer.Option(
        False, "--force", help="Recreate (discarding history) if the thread already exists"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Create a new persistent research thread."""
    storage = ThreadStorage()
    try:
        thread = storage.create(name=name, model=model, exist_ok=force)
        if json_output:
            typer.echo(
                json.dumps(
                    {"status": "success", "thread": {"name": thread.name, "model": thread.model}},
                    indent=2,
                    default=str,
                )
            )
            return

        rprint(f"[green]Created thread[/green] '{name}' (model: {model})")
        rprint("Use: sgx thread send " + name + ' "your first message"')
    except ThreadNameCollisionError as e:
        _handle_cli_error(e, "Thread name collision", json_output=json_output)
    except Exception as e:
        _handle_cli_error(e, "Error creating thread", json_output=json_output)


@thread_app.command("send")
def thread_send(
    name: str = typer.Argument(..., help="Name of the thread"),
    message: str = typer.Argument(..., help="Message to send to the thread"),
    web: bool = typer.Option(
        False, "--web", "-w", help="Augment this message with general web search"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Send a message to a persistent thread (continues the conversation)."""
    storage = ThreadStorage()

    tools = ["web_search", "x_search"] if web else None

    try:
        # Hold the thread lock across load -> create_response -> append: two
        # concurrent sends otherwise read the same previous_response_id and
        # branch the conversation (one turn silently vanishes from context).
        with storage.locked(name):
            thread = storage.load(name)
            previous_id = thread.response_ids[-1] if thread.response_ids else None
            result = create_response(
                input=[{"role": "user", "content": message}],
                model=thread.model,
                previous_response_id=previous_id,
                tools=tools,
            )
            new_id = result.get("id")
            output = result.get("output_text", "").strip()
            if new_id:
                # Persist the turn text locally: the retrieve endpoint does not
                # return user input, so this is the only durable transcript.
                storage.append_response_unlocked(name, new_id, user=message, grok=output)
            model = thread.model
    except ThreadNotFoundError as e:
        _handle_cli_error(
            e,
            "Thread not found",
            json_output=json_output,
            extra={"suggestion": f"sgx thread new {name}"},
        )
    except ThreadNameCollisionError as e:
        _handle_cli_error(e, "Thread name collision", json_output=json_output)
    except Exception as e:
        _handle_cli_error(e, "Error sending to thread", json_output=json_output)
        return

    if json_output:
        response_data = {
            "status": "success",
            "thread": name,
            "response_id": new_id,
            "output_text": output,
            "model": model,
            # Billed-token accounting for this turn (was silently dropped).
            "usage": result.get("usage", {}) or {},
        }
        typer.echo(json.dumps(response_data, indent=2, default=str))
        return

    if output:
        rprint(f"[bold]Thread:[/bold] {name}\n")
        rprint(output)
    else:
        rprint("[yellow]No response text returned.[/yellow]")


@thread_app.command("list")
def thread_list(
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """List all persistent research threads."""
    storage = ThreadStorage()
    threads = storage.list()

    if json_output:
        # Same envelope as every other command (was a bare array, which forced
        # clients to special-case it).
        result = {
            "status": "success",
            "threads": [
                {
                    "name": t.name,
                    "model": t.model,
                    "message_count": len(t.response_ids),
                    "last_used": t.last_used,
                }
                for t in threads
            ],
        }
        typer.echo(json.dumps(result, indent=2, default=str))
        return

    if not threads:
        rprint("[yellow]No threads found.[/yellow] Create one with 'sgx thread new <name>'")
        return

    console = Console()
    table = Table(title="Research Threads")
    table.add_column("Name", style="cyan")
    table.add_column("Model", style="magenta")
    table.add_column("Messages", justify="right")
    table.add_column("Last Used", style="dim")

    for t in threads:
        last = t.last_used[:19] if t.last_used else "-"
        table.add_row(t.name, t.model, str(len(t.response_ids)), last)

    console.print(table)


@thread_app.command("show")
def thread_show(
    name: str = typer.Argument(..., help="Name of the thread to inspect"),
    limit: int = typer.Option(10, "--limit", "-l", min=1, help="Number of recent turns to show"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Show the conversation history of a thread."""
    storage = ThreadStorage()

    try:
        thread = storage.load(name)
    except ThreadNotFoundError as e:
        _handle_cli_error(e, "Thread not found", json_output=json_output)
    except ThreadNameCollisionError as e:
        _handle_cli_error(e, "Thread name collision", json_output=json_output)

    if json_output:
        turns = thread_turns(thread, limit)

        result = {
            "status": "success",
            "thread": {
                "name": thread.name,
                "model": thread.model,
                "message_count": len(thread.response_ids),
                "last_used": thread.last_used,
            },
            "turns": turns,
        }
        typer.echo(json.dumps(result, indent=2, default=str))
        return

    rprint(f"[bold]Thread:[/bold] {thread.name}  (model: {thread.model})")
    rprint(f"Total messages: {len(thread.response_ids)}")
    rprint(f"Last used: {thread.last_used}\n")

    if not thread.response_ids:
        rprint("[yellow]This thread has no messages yet.[/yellow]")
        return

    # Show the most recent turns
    turns = thread_turns(thread, limit)
    first_turn_no = len(thread.response_ids) - len(turns) + 1

    for i, turn in enumerate(turns):
        user_msg = turn["user"].strip() or "(no user input captured)"
        assistant_msg = turn["grok"].strip() or "(no output text)"

        rprint(f"[bold cyan]Turn {first_turn_no + i}:[/bold cyan]")
        rprint(f"[green]User:[/green] {user_msg[:200]}{'...' if len(user_msg) > 200 else ''}")
        rprint(
            f"[blue]Grok:[/blue] {assistant_msg[:400]}{'...' if len(assistant_msg) > 400 else ''}\n"
        )


@thread_app.command("delete")
def thread_delete(
    name: str = typer.Argument(..., help="Name of the thread to delete"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Delete a thread and its stored history (irreversible)."""
    storage = ThreadStorage()
    try:
        storage.delete(name)
        if json_output:
            typer.echo(json.dumps({"status": "success", "thread": name, "deleted": True}, indent=2))
            return
        rprint(f"[green]Deleted thread[/green] '{name}'")
    except ThreadNotFoundError as e:
        _handle_cli_error(e, "Thread not found", json_output=json_output)
    except ThreadNameCollisionError as e:
        _handle_cli_error(e, "Thread name collision", json_output=json_output)
    except Exception as e:
        _handle_cli_error(e, "Error deleting thread", json_output=json_output)


# =============================================================================
# Auth Commands (credential management)
# =============================================================================


@auth_app.command("status")
def auth_status(
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Show which credential source is active and basic info."""
    console = Console()

    try:
        creds = resolve_credentials()
        provider = creds["provider"]
        base = creds["base_url"]
        masked = _mask_token(str(creds["api_key"]))

        if json_output:
            result = {
                "status": "success",
                "credentials": {
                    "provider": provider,
                    "source": creds.get("source", provider),
                    "base_url": base,
                    "api_key_masked": masked,
                },
                "diagnostics": creds.get("diagnostics", []),
            }
            typer.echo(json.dumps(result, indent=2, default=str))
            return

        table = Table(title="sgx auth status")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="green")

        table.add_row("Active provider", provider)
        table.add_row("Base URL", base)
        table.add_row("API key (masked)", masked)

        console.print(table)

        if provider == "xai-oauth":
            rprint("\n[green]✓ Using native sgx or Hermes SuperGrok OAuth[/green]")
        else:
            rprint("\n[yellow]Using XAI_API_KEY from environment[/yellow]")

        rprint("\n[dim]Use 'sgx auth logout' to clear the native sgx credential store.[/dim]")

    except RuntimeError as e:
        _handle_cli_error(e, "No credentials available", json_output=json_output)


@auth_app.command("logout")
def auth_logout(
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Clear credentials stored in the native sgx auth store (~/.sgx/auth.json)."""
    store = XaiAuthStore()
    try:
        store.clear()
        if json_output:
            typer.echo(
                json.dumps(
                    {"status": "success", "message": "Cleared native sgx credentials"}, indent=2
                )
            )
            return

        rprint("[green]Cleared native sgx credentials.[/green]")
        rprint("[dim]Hermes fallback (if present) and XAI_API_KEY env var are unaffected.[/dim]")
    except Exception as e:
        _handle_cli_error(e, "Error during logout", json_output=json_output)


def _mask_token(token: str) -> str:
    if len(token) <= 12:
        return "***"
    return token[:8] + "..." + token[-4:]


def _run_device_login(
    *,
    timeout: float,
    json_output: bool,
) -> None:
    store = XaiAuthStore()

    def show_device_code(device: dict) -> None:
        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "status": "authorization_required",
                        "verification_uri": device.get("verification_uri"),
                        "verification_uri_complete": device.get("verification_uri_complete")
                        or None,
                        "user_code": device.get("user_code"),
                        "expires_in": device.get("expires_in"),
                    },
                    separators=(",", ":"),
                    default=str,
                )
            )
            return

        verification_uri = str(device.get("verification_uri", "") or "")
        verification_uri_complete = str(device.get("verification_uri_complete", "") or "")
        user_code = str(device.get("user_code", "") or "")
        expires_in = device.get("expires_in")

        rprint("[bold]xAI device login[/bold]")
        rprint("Open this verification URL in a browser:")
        rprint(f"[bold cyan]{verification_uri}[/bold cyan]")
        if verification_uri_complete:
            rprint("\nOr open this pre-filled URL:")
            rprint(f"[cyan]{verification_uri_complete}[/cyan]")
        rprint("\nEnter this user code/key:")
        rprint(f"[bold yellow]{user_code}[/bold yellow]")
        if expires_in:
            rprint(f"\nWaiting for authorization (expires in {expires_in} seconds) ...")
        else:
            rprint("\nWaiting for authorization ...")

    def show_poll_status(status: str, interval: float) -> None:
        if json_output:
            return
        if status == "slow_down":
            rprint(f"[yellow]Provider requested slower polling; waiting {interval:.0f}s.[/yellow]")

    try:
        result = login_xai_device_oauth(
            store=store,
            timeout_seconds=timeout,
            on_device_code=show_device_code,
            on_poll_status=show_poll_status,
        )

        masked = _mask_token(str(result["api_key"]))

        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "status": "success",
                        "provider": result["provider"],
                        "api_key_masked": masked,
                        "verification_uri": result.get("verification_uri"),
                        "verification_uri_complete": result.get("verification_uri_complete")
                        or None,
                        "user_code": result.get("user_code"),
                    },
                    separators=(",", ":"),
                    default=str,
                )
            )
            return

        rprint("[green]✓ Device login successful![/green]")
        rprint(f"Active provider: [bold]{result['provider']}[/bold]")
        rprint(f"Token (masked): {masked}")
        rprint(
            "\nYou can now run [bold]sgx search[/bold], [bold]sgx research[/bold], "
            "etc. without any environment variables."
        )

    except Exception as e:
        _handle_cli_error(
            e,
            "Device login failed",
            json_output=json_output,
            compact_json=json_output,
        )


@auth_app.command("device-login")
def auth_device_login(
    timeout: float = typer.Option(
        900.0, "--timeout", "-t", help="Seconds to wait for device authorization"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Log in to xAI using OAuth device authorization (copy code/key flow)."""
    _run_device_login(timeout=timeout, json_output=json_output)


@app.command("device-login")
def device_login(
    timeout: float = typer.Option(
        900.0, "--timeout", "-t", help="Seconds to wait for device authorization"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Top-level alias for `sgx auth device-login`."""
    _run_device_login(timeout=timeout, json_output=json_output)


@auth_app.command("login")
def auth_login(
    no_browser: bool = typer.Option(
        False,
        "--no-browser",
        help="Print the authorization URL but do not open a browser automatically",
    ),
    import_grok_cli: bool = typer.Option(
        False,
        "--import-grok-cli",
        help="Import credentials from the official Grok CLI (~/.grok/auth.json) without prompting",
    ),
    timeout: float = typer.Option(
        180.0, "--timeout", "-t", help="Seconds to wait for the browser callback"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit machine-readable JSON only"),
):
    """Log in to xAI using your SuperGrok subscription (browser OAuth PKCE flow).

    This writes credentials directly into the native sgx store (~/.sgx/auth.json).
    After a successful login you can use all sgx commands without setting XAI_API_KEY.
    """
    store = XaiAuthStore()

    # Check for existing official Grok CLI credentials first (best UX).
    # Under --json there is no human to answer a confirm(), so importing is
    # opt-in via --import-grok-cli and the flow never blocks on a prompt.
    grok_creds = store.load_grok_cli_xai_oauth()
    if import_grok_cli and not grok_creds:
        # Explicitly asked for a non-interactive import: falling through to the
        # browser flow here would block a scripted caller for up to --timeout.
        _handle_cli_error(
            RuntimeError("No official Grok CLI credentials found in ~/.grok/auth.json"),
            "Failed to import Grok CLI credentials",
            json_output=json_output,
        )
    if grok_creds:
        use_grok_creds = import_grok_cli or (
            not json_output
            and typer.confirm(
                "Found existing official Grok CLI credentials in ~/.grok/auth.json. "
                "Use them instead of opening a new xAI OAuth login?",
                default=True,
            )
        )
        if use_grok_creds:
            try:
                # Import them into our native store
                tokens = {
                    "access_token": grok_creds["api_key"],
                }
                if "refresh_token" in grok_creds:
                    tokens["refresh_token"] = grok_creds["refresh_token"]

                store.save_xai_oauth(tokens)
                if json_output:
                    typer.echo(
                        json.dumps(
                            {
                                "status": "success",
                                "message": "Imported credentials from official Grok CLI",
                            },
                            indent=2,
                        )
                    )
                    return

                rprint("[green]✓ Imported credentials from official Grok CLI.[/green]")
                rprint("You can now use sgx without setting any environment variables.")
                return
            except Exception as e:
                _handle_cli_error(
                    e, "Failed to import Grok CLI credentials", json_output=json_output
                )

    # Normal full login flow. login_xai_oauth prints progress on stdout, so
    # under --json it is redirected to stderr to keep stdout parseable.
    try:
        with contextlib.redirect_stdout(sys.stderr) if json_output else contextlib.nullcontext():
            result = login_xai_oauth(
                store=store,
                open_browser=not no_browser,
                timeout_seconds=timeout,
            )

        if json_output:
            masked = _mask_token(str(result["api_key"]))
            typer.echo(
                json.dumps(
                    {
                        "status": "success",
                        "provider": result["provider"],
                        "api_key_masked": masked,
                    },
                    indent=2,
                    default=str,
                )
            )
            return

        rprint("[green]✓ Login successful![/green]")
        rprint(f"Active provider: [bold]{result['provider']}[/bold]")
        masked = _mask_token(str(result["api_key"]))
        rprint(f"Token (masked): {masked}")
        rprint(
            "\nYou can now run [bold]sgx search[/bold], [bold]sgx research[/bold], etc. without any environment variables."
        )

    except Exception as e:
        _handle_cli_error(e, "Login failed", json_output=json_output)


@app.command("mcp")
def mcp_serve(
    transport: str = typer.Option(
        "stdio",
        "--transport",
        "-t",
        help="stdio for local clients, or http for a remote (Streamable HTTP) server",
    ),
    host: Optional[str] = typer.Option(
        None, "--host", help="Bind host (http; default 127.0.0.1 or SGX_MCP_HOST)"
    ),
    port: Optional[int] = typer.Option(
        None, "--port", help="Bind port (http; default 8321 or SGX_MCP_PORT)"
    ),
    issuer_url: Optional[str] = typer.Option(
        None,
        "--issuer-url",
        help="Public base URL clients use, e.g. https://host.ts.net (or SGX_MCP_ISSUER_URL). "
        "The MCP endpoint is <issuer>/mcp.",
    ),
    no_auth: bool = typer.Option(
        False,
        "--no-auth",
        help="Serve HTTP without authentication (anyone with the URL can spend your xAI quota)",
    ),
):
    """Run sgx as an MCP server (tools: x_search, research, threads, sgx_status).

    Remote mode (`--transport http`) requires SGX_MCP_PASSWORD for OAuth so the
    server can be added to Claude (claude.ai, Desktop, Code) as a custom
    connector. See docs/remote-mcp.md.
    Requires the `mcp` extra: uv sync --extra mcp, or install it directly with
    uv tool install 'sgx[mcp] @ git+https://github.com/mikeyobrien/sgx'.
    """
    try:
        from .mcp_server import McpConfig, run as run_mcp
    except ImportError as e:
        # Plain echo: rich would swallow the "[mcp]" extra name as markup.
        typer.echo(
            "MCP support is not installed. Install the extra: "
            "uv sync --extra mcp  (or: uv tool install "
            "'sgx[mcp] @ git+https://github.com/mikeyobrien/sgx')",
            err=True,
        )
        rprint(f"[dim]{e}[/dim]")
        raise typer.Exit(1)

    try:
        config = McpConfig.from_env(
            transport=transport, host=host, port=port, issuer_url=issuer_url, no_auth=no_auth
        )
        run_mcp(config)
    except ValueError as e:
        _handle_cli_error(e, "Invalid MCP configuration")


if __name__ == "__main__":
    app()
