from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from .dump_parser import (
    summarize_dump,
    write_csv,
    write_markdown_report,
)
from .models import ChatMessage
from .replay import ReplayDumpProvider


def cmd_analyze_dump(args: argparse.Namespace) -> int:
    summary = summarize_dump(args.dump)
    out = Path(args.out) if args.out else Path(args.dump).with_suffix(".analysis.md")
    write_markdown_report(summary, out)

    if args.csv_dir:
        csv_dir = Path(args.csv_dir)
        csv_dir.mkdir(parents=True, exist_ok=True)
        write_csv(csv_dir / "send_text_inputs.csv", summary.send_text_inputs)
        write_csv(csv_dir / "deferred_frames.csv", summary.deferred_frames)
        write_csv(csv_dir / "offers.csv", summary.offers)
        write_csv(csv_dir / "rephrase_items.csv", summary.rephrase_items)
        write_csv(csv_dir / "component_counts.csv", [{"component": k, "count": v} for k, v in summary.component_counts.items()])

    print(json.dumps({
        "report": str(out),
        "records": summary.total_records,
        "text_input_count": summary.text_input_count,
        "deferred_count": summary.deferred_count,
        "final_deferred_count": summary.final_deferred_count,
        "max_elapsed_ms": summary.max_elapsed_ms,
        "max_partial_num": summary.max_partial_num,
        "offer_like_count": len(summary.offers),
        "components": summary.component_counts,
    }, ensure_ascii=False, indent=2))
    return 0


async def _replay(args: argparse.Namespace) -> int:
    provider = ReplayDumpProvider(args.dump)
    answer = await provider.ask([ChatMessage(role="user", content=args.prompt)])
    print(answer.content)
    if args.metadata:
        print(json.dumps(answer.metadata, ensure_ascii=False, indent=2))
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    return asyncio.run(_replay(args))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="alice-dump")
    sub = parser.add_subparsers(dest="command", required=True)

    analyze = sub.add_parser("analyze-dump", help="Analyze a redacted logger JSONL dump")
    analyze.add_argument("dump")
    analyze.add_argument("--out")
    analyze.add_argument("--csv-dir")
    analyze.set_defaults(func=cmd_analyze_dump)

    replay = sub.add_parser("replay", help="Replay assistant text from a redacted dump")
    replay.add_argument("dump")
    replay.add_argument("--prompt", default="replay")
    replay.add_argument("--metadata", action="store_true")
    replay.set_defaults(func=cmd_replay)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
