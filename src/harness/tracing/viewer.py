"""Terminal and self-contained local HTML Trace Viewer (Phase 2).

Usage:
    python -m harness.tracing.viewer path/to/run.jsonl
    python -m harness.tracing.viewer path/to/run.jsonl --verbose
    python -m harness.tracing.viewer path/to/run.jsonl --html trace_report.html
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

from harness.tracing.events import EventType, TraceEvent
from harness.tracing.recorder import load_trace, summarize_trace


def _format_duration(ms: float | None) -> str:
    if ms is None:
        return "-"
    if ms >= 1000.0:
        return f"{ms / 1000.0:.2f}s"
    return f"{ms:.0f} ms"


def _event_label(ev: TraceEvent) -> str:
    if ev.event == EventType.MODEL_GENERATE:
        return "LLM Generate"
    if ev.event == EventType.TOOL_EXECUTE:
        return ev.tool or "tool.execute"
    if ev.event == EventType.TOOL_CALL:
        return f"call:{ev.tool or '?'}"
    return ev.event.value


def _event_description(ev: TraceEvent) -> str:
    if ev.event == EventType.MODEL_GENERATE:
        if ev.tool_calls:
            names = ", ".join(tc.get("name", "?") for tc in ev.tool_calls)
            return f"Requested tool(s): {names} (in={ev.input_tokens or 0}, out={ev.output_tokens or 0})"
        snippet = (ev.content or "").replace("\n", " ").strip()
        if len(snippet) > 80:
            snippet = snippet[:77] + "..."
        return f"Final response: {snippet or '(empty)'} (in={ev.input_tokens or 0}, out={ev.output_tokens or 0})"

    if ev.event == EventType.TOOL_EXECUTE:
        args_preview = json.dumps(ev.arguments or {}, ensure_ascii=False)
        if len(args_preview) > 64:
            args_preview = args_preview[:61] + "..."
        if ev.status == "success":
            return f"args={args_preview}"
        err = (ev.error or "error").replace("\n", " ")
        if len(err) > 70:
            err = err[:67] + "..."
        return f"FAILED: {err}"

    if ev.event == EventType.RECOVERY:
        meta = ev.metadata or {}
        cat = meta.get("category") or "unknown"
        action = meta.get("action") or meta.get("decision") or ""
        attempt = meta.get("attempt")
        delay = meta.get("delay_seconds")
        parts = [f"category={cat}", f"decision={action}", f"outcome={ev.status or '-'}"]
        if attempt is not None:
            parts.append(f"attempt={attempt}")
        if delay:
            parts.append(f"backoff={delay}s")
        return ", ".join(parts)

    if ev.event == EventType.ERROR:
        return f"{ev.error_type or 'Error'}: {ev.error or ''}"

    if ev.event == EventType.CONTEXT_MODIFY:
        meta = ev.metadata or {}
        before = meta.get("tokens_before")
        after = meta.get("tokens_after")
        constraints = meta.get("preserved_constraints") or []
        if before is not None and after is not None:
            return (
                f"Compacted ({ev.status or 'unknown'}): "
                f"{before} -> {after} tokens, constraints={len(constraints)}"
            )
        return f"Context modified ({ev.status or 'updated'})"

    return ev.status or ""


def _timeline_events(events: list[TraceEvent]) -> list[TraceEvent]:
    """Select primary timeline events matching the Phase 2 viewer layout."""
    primary_types = {
        EventType.MODEL_GENERATE,
        EventType.TOOL_EXECUTE,
        EventType.CONTEXT_MODIFY,
        EventType.RECOVERY,
        EventType.ERROR,
    }
    return [ev for ev in events if ev.event in primary_types]


def render_terminal(events: list[TraceEvent], *, verbose: bool = False) -> str:
    """Render a structured Trace into a readable terminal report."""
    summary = summarize_trace(events)
    timeline = _timeline_events(events)

    lines = [
        "=== Agent Execution Trace ===",
        f"Run ID      : {summary.run_id}",
        f"Task        : {summary.task or '(unknown)'}",
        f"Status      : {summary.status}",
        f"Steps       : {summary.steps}",
        f"Tool Calls  : {summary.tool_calls} (failed={summary.failed_tool_calls}, invalid={summary.invalid_tool_calls})",
        f"Total Tokens: {summary.total_tokens:,} (in={summary.input_tokens:,}, out={summary.output_tokens:,}, cached={summary.cached_tokens:,})",
        f"Wall Time   : {_format_duration(summary.wall_time_ms)}",
        "",
    ]

    if not timeline:
        lines.append("(no timeline events recorded)")
        return "\n".join(lines)

    header = f"{'#':>3} | {'Step':>4} | {'Event':<16} | {'Status':<8} | {'Latency':>9} | Detail"
    lines.append(header)
    lines.append("-" * max(len(header) + 20, 88))

    for idx, ev in enumerate(timeline, start=1):
        label = _event_label(ev)[:16]
        status = (ev.status or "-")[:8]
        latency = _format_duration(ev.duration_ms)
        detail = _event_description(ev)
        lines.append(f"{idx:>3} | {ev.step:>4} | {label:<16} | {status:<8} | {latency:>9} | {detail}")

        if verbose:
            if ev.event == EventType.TOOL_EXECUTE:
                if ev.arguments is not None:
                    lines.append(f"      arguments: {json.dumps(ev.arguments, ensure_ascii=False)}")
                if ev.result:
                    preview = ev.result if len(ev.result) <= 400 else ev.result[:397] + "..."
                    lines.append(f"      result   : {preview}")
                if ev.error:
                    lines.append(f"      error    : {ev.error}")
            elif ev.event == EventType.MODEL_GENERATE:
                if ev.content:
                    preview = ev.content if len(ev.content) <= 400 else ev.content[:397] + "..."
                    lines.append(f"      content  : {preview}")
                if ev.tool_calls:
                    lines.append(f"      calls    : {json.dumps(ev.tool_calls, ensure_ascii=False)}")

    return "\n".join(lines)


def render_html(events: list[TraceEvent]) -> str:
    """Render a self-contained local HTML Trace report with expandable event payloads."""
    summary = summarize_trace(events)
    timeline = _timeline_events(events)

    status_class = "status-ok" if summary.status == "completed" else "status-err"

    rows_html: list[str] = []
    for idx, ev in enumerate(timeline, start=1):
        payload_json = html.escape(
            json.dumps(ev.model_dump(mode="json", exclude_none=True), ensure_ascii=False, indent=2)
        )
        badge_cls = "badge-ok" if ev.status == "success" else "badge-err"
        if ev.event == EventType.MODEL_GENERATE:
            badge_cls = "badge-llm"
        rows_html.append(
            f"""
            <tr class="event-row" onclick="togglePayload('payload-{idx}')">
              <td class="num">{idx}</td>
              <td class="num">{ev.step}</td>
              <td><span class="badge {badge_cls}">{html.escape(_event_label(ev))}</span></td>
              <td>{html.escape(ev.status or "-")}</td>
              <td class="num">{html.escape(_format_duration(ev.duration_ms))}</td>
              <td class="detail">{html.escape(_event_description(ev))}</td>
            </tr>
            <tr id="payload-{idx}" class="payload-row hidden">
              <td colspan="6"><pre>{payload_json}</pre></td>
            </tr>
            """
        )

    final_output_html = html.escape(summary.final_output or "(none)")
    rows_joined = "\n".join(rows_html) if rows_html else '<tr><td colspan="6">No events recorded.</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>MiniHarness Trace — {html.escape(summary.run_id)}</title>
<style>
  :root {{
    --bg: #0f172a;
    --card: #1e293b;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --ok: #22c55e;
    --err: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }}
  .container {{ max-width: 1120px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; }}
  .subtitle {{ color: var(--muted); margin-bottom: 18px; font-size: 14px; }}
  .cards {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin-bottom: 20px;
  }}
  .card {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 14px;
  }}
  .card-label {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }}
  .card-value {{ font-size: 20px; font-weight: 600; margin-top: 4px; }}
  .status-ok {{ color: var(--ok); }}
  .status-err {{ color: var(--err); }}
  .task-box {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
    margin-bottom: 20px;
  }}
  .task-box strong {{ color: var(--accent); }}
  table {{
    width: 100%;
    border-collapse: collapse;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
  }}
  th, td {{
    padding: 10px 12px;
    border-bottom: 1px solid var(--border);
    text-align: left;
    font-size: 13px;
    vertical-align: top;
  }}
  th {{ background: #0b1220; color: var(--muted); font-weight: 600; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
  .event-row {{ cursor: pointer; }}
  .event-row:hover {{ background: #273549; }}
  .badge {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    white-space: nowrap;
  }}
  .badge-llm {{ background: rgba(56, 189, 248, 0.16); color: #7dd3fc; }}
  .badge-ok {{ background: rgba(34, 197, 94, 0.16); color: #86efac; }}
  .badge-err {{ background: rgba(239, 68, 68, 0.18); color: #fca5a5; }}
  .payload-row.hidden {{ display: none; }}
  pre {{
    margin: 0;
    padding: 12px;
    background: #0b1220;
    border-radius: 8px;
    overflow-x: auto;
    font-size: 12px;
    color: #cbd5e1;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  .hint {{ color: var(--muted); font-size: 12px; margin: 0 0 10px; }}
</style>
</head>
<body>
<div class="container">
  <h1>Agent Execution Trace</h1>
  <div class="subtitle">Run ID: <code>{html.escape(summary.run_id)}</code> &middot; Started: {html.escape(summary.started_at or "-")}</div>

  <div class="task-box">
    <strong>Task:</strong> {html.escape(summary.task or "(unknown)")}
  </div>

  <div class="cards">
    <div class="card">
      <div class="card-label">Status</div>
      <div class="card-value {status_class}">{html.escape(summary.status)}</div>
    </div>
    <div class="card">
      <div class="card-label">Steps</div>
      <div class="card-value">{summary.steps}</div>
    </div>
    <div class="card">
      <div class="card-label">Total Tokens</div>
      <div class="card-value">{summary.total_tokens:,}</div>
      <div class="card-label">in {summary.input_tokens:,} / out {summary.output_tokens:,}</div>
    </div>
    <div class="card">
      <div class="card-label">Tool Calls</div>
      <div class="card-value">{summary.tool_calls}</div>
      <div class="card-label">failed {summary.failed_tool_calls} / invalid {summary.invalid_tool_calls}</div>
    </div>
    <div class="card">
      <div class="card-label">Wall Time</div>
      <div class="card-value">{html.escape(_format_duration(summary.wall_time_ms))}</div>
    </div>
  </div>

  <p class="hint">Click any event row to expand or collapse its full JSON trace payload.</p>
  <table>
    <thead>
      <tr>
        <th class="num">#</th>
        <th class="num">Step</th>
        <th>Event</th>
        <th>Status</th>
        <th class="num">Latency</th>
        <th>Summary</th>
      </tr>
    </thead>
    <tbody>
      {rows_joined}
    </tbody>
  </table>

  <div class="task-box" style="margin-top: 20px;">
    <strong>Final Output:</strong>
    <pre style="margin-top: 8px;">{final_output_html}</pre>
  </div>
</div>
<script>
  function togglePayload(id) {{
    const el = document.getElementById(id);
    if (el) el.classList.toggle('hidden');
  }}
</script>
</body>
</html>
"""


def export_html(trace_path: Path | str, output_html_path: Path | str) -> Path:
    """Load a JSONL trace and write a self-contained HTML viewer file."""
    events = load_trace(trace_path)
    out = Path(output_html_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(events), encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="miniharness-trace",
        description="Inspect a MiniHarness JSONL trace in terminal or export local HTML.",
    )
    parser.add_argument("trace_file", type=Path, help="Path to a .jsonl trace file.")
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Show arguments, content, and tool result excerpts in terminal output.",
    )
    parser.add_argument(
        "--html",
        type=Path,
        default=None,
        help="Export a self-contained HTML trace viewer to the given path.",
    )
    args = parser.parse_args()

    events = load_trace(args.trace_file)
    print(render_terminal(events, verbose=args.verbose))
    if args.html is not None:
        out = export_html(args.trace_file, args.html)
        print(f"\nExported HTML trace viewer to: {out}")


if __name__ == "__main__":
    main()
