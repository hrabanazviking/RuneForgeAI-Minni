"""Minni command line: the M-07 maintenance doors.

Usage:
  python -m minni [--config PATH] export CONVERSATION_ID [--output PATH]
  python -m minni [--config PATH] check

``export`` writes one conversation's full log as JSONL (the truth,
portable) to stdout, or to --output when given. ``check`` runs the
store integrity self-check, prints its verdict line plus one line
per problem, and exits 0 when the store is clean, 1 when it is not.
Configuration follows the usual law: --config, else MINNI_CONFIG,
else ./minni.toml — never an invented endpoint or path.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from minni.config import load_config
from minni.maintenance import check_store, conversation_jsonl
from minni.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="minni", description="Minni maintenance commands")
    parser.add_argument("--config", default=None,
                        help="path to the instance's minni.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="export a conversation as JSONL")
    exp.add_argument("conversation_id", type=int)
    exp.add_argument("--output", default=None,
                     help="write here instead of stdout")
    sub.add_parser("check", help="run the store integrity self-check")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    with Store(config.store.path) as store:
        if args.command == "export":
            text = conversation_jsonl(store, args.conversation_id)
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
            else:
                sys.stdout.write(text)
            return 0
        check = check_store(store)
        print(check.summary_line())
        for problem in check.problems:
            print(f"  PROBLEM: {problem}")
        return 0 if check.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
