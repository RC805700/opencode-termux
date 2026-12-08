#!/usr/bin/env python3
"""Resolve the highest stable OpenCode 2.x tag from GitHub ref data.

The upstream project maintains separate 1.x and 2.x release lines. The latest
GitHub release endpoint can therefore point at 1.x while this Termux runtime
tracks 2.x. Only direct commit tags matching v2.MAJOR.MINOR are accepted.

Input is either GitHub's matching-refs JSON (default) or the tab-separated
output of `git ls-remote --tags` (`--ls-remote`). The latter needs no
authentication and avoids the anonymous GitHub API rate limit.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any


TAG_PATTERN = re.compile(r"refs/tags/(v2[.][0-9]+[.][0-9]+)")
SHA_PATTERN = re.compile(r"[0-9a-f]{40}")


def _select(candidates: list[tuple[tuple[int, int, int], str, str, str]]) -> tuple[str, str, str]:
    if not candidates:
        raise ValueError("No stable official v2.x.y OpenCode commit tags were found")
    _, tag, version, sha = max(candidates)
    return tag, version, sha


def resolve(payload: str) -> tuple[str, str, str]:
    refs: Any = json.loads(payload)
    if not isinstance(refs, list):
        raise ValueError("GitHub matching-refs response must be a JSON array")

    candidates: list[tuple[tuple[int, int, int], str, str, str]] = []
    for item in refs:
        if not isinstance(item, dict):
            continue
        match = TAG_PATTERN.fullmatch(str(item.get("ref", "")))
        if match is None:
            continue
        obj = item.get("object")
        if not isinstance(obj, dict):
            continue
        sha = obj.get("sha", "")
        if obj.get("type") != "commit" or not isinstance(sha, str) or not SHA_PATTERN.fullmatch(sha):
            continue
        tag = match.group(1)
        version = tag[1:]
        candidates.append((tuple(map(int, version.split("."))), tag, version, sha))
    return _select(candidates)


def resolve_ls_remote(payload: str) -> tuple[str, str, str]:
    """Resolve from `git ls-remote --tags` output.

    Annotated tags appear twice: the tag object and a `^{}` peeled commit.
    Prefer the peeled commit so callers always receive a source commit SHA.
    """
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in payload.splitlines():
        sha, separator, ref = line.partition("\t")
        if not separator:
            continue
        is_peeled = ref.endswith("^{}")
        match = TAG_PATTERN.fullmatch(ref.removesuffix("^{}"))
        if match is None:
            continue
        (peeled if is_peeled else direct)[match.group(1)] = sha

    candidates: list[tuple[tuple[int, int, int], str, str, str]] = []
    for tag, direct_sha in direct.items():
        sha = peeled.get(tag, direct_sha)
        if not SHA_PATTERN.fullmatch(sha):
            continue
        version = tag[1:]
        candidates.append((tuple(map(int, version.split("."))), tag, version, sha))
    return _select(candidates)


if __name__ == "__main__":
    args = sys.argv[1:]
    try:
        if args == ["--ls-remote"]:
            print(*resolve_ls_remote(sys.stdin.read()), sep=" ")
        elif not args:
            print(*resolve(sys.stdin.read()), sep=" ")
        else:
            raise ValueError("usage: upstream_tags.py [--ls-remote]")
    except (json.JSONDecodeError, ValueError) as error:
        raise SystemExit(f"upstream-tags: {error}") from error
