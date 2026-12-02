"""Find identical trees and one-line differences between local Git revisions with opposite test labels."""

import argparse
from functools import lru_cache
import json
from pathlib import Path
import subprocess
import sys


def split_lines(data):
    parts = data.split(b"\n")
    return [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def one_edit(left, right):
    """Return (kind, zero-based position), retaining LF and missing-final-LF differences."""
    m, n = len(left), len(right)
    if abs(m - n) > 1:
        return None
    # Binary search uses native list comparisons for long shared prefixes.
    low, high = 0, min(m, n)
    while low < high:
        mid = (low + high + 1) // 2
        if left[:mid] == right[:mid]:
            low = mid
        else:
            high = mid - 1
    k = low
    if m == n:
        if k == m:
            return "identical", k
        return ("replace", k) if left[k + 1:] == right[k + 1:] else None
    if m < n:
        return ("insert", k) if left[k:] == right[k + 1:] else None
    return ("delete", k) if left[k + 1:] == right[k:] else None


def describe(left, right, edit):
    kind, k = edit
    return {"kind": kind, "pass_line": k + 1 if kind != "insert" else None,
            "fail_line": k + 1 if kind != "delete" else None,
            "pass_text": left[k].decode("utf-8", "backslashreplace") if kind != "insert" else None,
            "fail_text": right[k].decode("utf-8", "backslashreplace") if kind != "delete" else None}


def git(repo, *args):
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def compare(repo, passing, failing):
    def tree(ref):
        return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{tree}").decode().strip()
    trees = {ref: tree(ref) for ref in dict.fromkeys(passing + failing)}

    @lru_cache(maxsize=64)
    def blob(sha):
        raw = git(repo, "cat-file", "blob", sha)
        return None if b"\0" in raw else split_lines(raw)

    @lru_cache(maxsize=None)
    def change(first, second):
        if first == second:
            return {"kind": "identical"}
        data = git(repo, "diff-tree", "-r", "--no-renames", "--no-ext-diff", "--raw", "--no-abbrev",
                   "-z", first, second, "--")
        fields = data.split(b"\0")
        if len(fields) != 3:
            return None
        oldmode, newmode, oldblob, newblob, _ = fields[0][1:].decode().split()
        if oldmode != newmode or oldmode not in {"100644", "100755"}:
            return None
        left, right = blob(oldblob), blob(newblob)
        if left is None or right is None:
            return None
        edit = one_edit(left, right)
        if not edit:
            return None
        return {"path": fields[1].decode("utf-8", "backslashreplace"), **describe(left, right, edit)}

    pairs = []
    for p in passing:
        for f in failing:
            difference = change(trees[p], trees[f])
            if difference is not None:
                pairs.append({"pass_ref": p, "fail_ref": f, "pass_tree": trees[p],
                              "fail_tree": trees[f], **difference})
    return {"comparisons": len(passing) * len(failing), "matches": pairs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--pass-ref", action="append", required=True)
    parser.add_argument("--fail-ref", action="append", required=True)
    args = parser.parse_args()
    print(json.dumps(compare(args.repo, list(dict.fromkeys(args.pass_ref)), list(dict.fromkeys(args.fail_ref))),
                     ensure_ascii=True, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
