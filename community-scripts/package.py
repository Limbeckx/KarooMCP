#!/usr/bin/env python3
"""Render a repository-specific DevScripts contribution tree."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from urllib.parse import quote, urlsplit


TOKEN_RE = re.compile(r"@@[A-Z0-9_]+@@")
GITHUB_COMPONENT_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?")
REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
FILES = (
    Path("ct/hammerhead-karoo-mcp.sh"),
    Path("install/hammerhead-karoo-mcp-install.sh"),
    Path("json/hammerhead-karoo-mcp.json"),
)


def component(value: str) -> str:
    if not GITHUB_COMPONENT_RE.fullmatch(value) or value in {".", ".."}:
        raise argparse.ArgumentTypeError(f"invalid GitHub owner/repository component: {value!r}")
    return value


def revision(value: str) -> str:
    if not REF_RE.fullmatch(value) or ".." in value or "//" in value or value.endswith("/"):
        raise argparse.ArgumentTypeError(f"invalid GitHub ref/release: {value!r}")
    return value


def test_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or not re.fullmatch(r"/community-scripts/DevScripts/issues/[1-9][0-9]*", parsed.path)
        or parsed.query
        or parsed.fragment
    ):
        raise argparse.ArgumentTypeError(
            "test URL must be a community-scripts/DevScripts GitHub issue URL"
        )
    return value


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", required=True, type=component, help="GitHub repository owner")
    parser.add_argument("--repo", required=True, type=component, help="GitHub repository name")
    parser.add_argument(
        "--test-url",
        required=True,
        type=test_url,
        help="DevScripts issue URL used for testing feedback",
    )
    revision_group = parser.add_mutually_exclusive_group()
    revision_group.add_argument("--ref", type=revision, default="main", help="branch, tag, or commit (default: main)")
    revision_group.add_argument("--release", type=revision, help="exact GitHub release tag")
    parser.add_argument("--output", required=True, type=Path, help="output DevScripts tree")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repository_url = f"https://github.com/{args.owner}/{args.repo}"
    if args.release:
        source_ref = f"refs/tags/{args.release}"
    else:
        source_ref = args.ref
    source_url = (
        f"https://codeload.github.com/{args.owner}/{args.repo}/tar.gz/"
        f"{quote(source_ref, safe='')}"
    )

    substitutions = {
        "@@REPOSITORY_URL@@": repository_url,
        "@@SOURCE_ARCHIVE_URL@@": source_url,
        "@@TEST_URL@@": args.test_url,
    }
    template_root = Path(__file__).with_name("templates")
    for relative in FILES:
        rendered = (template_root / relative).read_text(encoding="utf-8")
        for token, value in substitutions.items():
            rendered = rendered.replace(token, value)
        unresolved = TOKEN_RE.findall(rendered)
        if unresolved:
            raise RuntimeError(f"unresolved template tokens in {relative}: {unresolved}")
        destination = args.output / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(rendered, encoding="utf-8", newline="\n")
        if destination.suffix == ".sh":
            destination.chmod(0o755)

    print(f"Rendered {len(FILES)} DevScripts files in {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
