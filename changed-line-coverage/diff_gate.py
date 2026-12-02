"""Audit an added-line coverage threshold across minimum line edit scripts."""

import argparse
import bisect
from collections import defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys


def lines(data):
    """Git treats only LF as a line delimiter and distinguishes a missing final LF."""
    parts = data.split(b"\n")
    return [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def lcs_length(old, new):
    masks = {}
    for j, line in enumerate(new):
        masks[line] = masks.get(line, 0) | (1 << j)
    state = 0
    for line in old:
        candidates = state | masks.get(line, 0)
        state = candidates & ~(candidates - ((state << 1) | 1))
    return state.bit_count()


class WorkLimit(Exception):
    pass


@dataclass(slots=True)
class Match:
    rank: tuple
    old_pos: int
    new_pos: int
    parent: object


def prefer(first, second):
    return second if second.rank > first.rank else first


def match_candidates(old, new, length, limit):
    positions = defaultdict(list)
    for j, line in enumerate(new, 1):
        positions[line].append(j)
    deletions, insertions = len(old) - length, len(new) - length
    rows = []
    count = 0
    for i, line in enumerate(old, 1):
        js = positions[line]
        left = bisect.bisect_left(js, i - deletions)
        right = bisect.bisect_right(js, i + insertions)
        count += right - left
        if count > limit:
            raise WorkLimit(f"more than {limit} candidate equal-line pairs")
        rows.append(js[left:right])
    return rows


def endpoint(rows, size, weights, measured, sign, compact):
    # A prefix-max tree retrieves the best strictly increasing predecessor.
    start = Match((0, 0, 0, 0), 0, 0, None)
    tree = [start] * (size + 1)

    def prefix(j):
        best = start
        while j:
            best = prefer(best, tree[j])
            j -= j & -j
        return best

    def insert(j, entry):
        while j <= size:
            tree[j] = prefer(tree[j], entry)
            j += j & -j

    def after_gap(node):
        matches, gaps, score, measured_tie = node.rank
        return matches, gaps - int(compact), score, measured_tie

    previous = {0: start}
    for i, candidates in enumerate(rows, 1):
        current = {}
        for j in candidates:
            parent = prefix(j - 1)
            rank = after_gap(parent)
            adjacent = previous.get(j - 1)
            if adjacent is not None and adjacent.rank >= rank:
                rank, parent = adjacent.rank, adjacent
            matches, gaps, score, measured_tie = rank
            new_rank = (matches + 1, gaps, score + sign * weights[j],
                        measured_tie - measured[j])
            current[j] = Match(new_rank, i, j, parent)
        for j, entry in current.items():
            insert(j, entry)
        previous = current
    last = prefix(size)
    tail = previous.get(size)
    if tail is not None and tail.rank >= after_gap(last):
        last = tail
    matched = []
    while last.parent is not None:
        matched.append((last.old_pos, last.new_pos))
        last = last.parent
    matched.reverse()
    preserved = {j for _, j in matched}
    added = [j for j in range(1, size + 1) if j not in preserved]
    # Count actual edit runs, also when this was not an optimization objective.
    runs = 0
    prev_i, prev_j = 0, 0
    for i, j in [*matched, (len(rows) + 1, size + 1)]:
        runs += int(i > prev_i + 1 or j > prev_j + 1)
        prev_i, prev_j = i, j
    return {"margin": sum(weights[j] for j in added), "measured": sum(measured[j] for j in added),
            "edit_runs": runs, "added": added}


def audit(old, new, hits, misses, threshold=Fraction(4, 5), compact=False, limit=500000):
    if hits & misses or any(type(j) is not int or not 1 <= j <= len(new) for j in hits | misses):
        raise ValueError("coverage lines overlap or lie outside the head file")
    p, q = threshold.numerator, threshold.denominator
    weights = [0] * (len(new) + 1)
    measured = [0] * (len(new) + 1)
    for group, value in ((hits, q - p), (misses, -p)):
        for j in group:
            weights[j], measured[j] = value, 1
    length = lcs_length(old, new)
    rows = match_candidates(old, new, length, limit)
    result = {"lcs": length}
    for name, sign in (("low", 1), ("high", -1)):
        point = endpoint(rows, len(new), weights, measured, sign, compact)
        assert len(new) - len(point["added"]) == length
        point["hit"] = sum(j in hits for j in point["added"])
        result[name] = point
    return result


def status(low, high):
    if high["margin"] < 0:
        return "fail"
    if low["margin"] < 0:
        return "sensitive" if high["measured"] else "fail-or-empty"
    if high["margin"] == low["margin"] == 0 and not high["measured"]:
        return "empty"
    return "pass"


def git(repo, *args):
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if proc.returncode:
        raise ValueError(proc.stderr.decode("utf-8", "replace").strip())
    return proc.stdout


def commit(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()


def changed_blobs(repo, base, head):
    fields = git(repo, "diff", "--raw", "-z", "--no-abbrev", "--no-renames", "--no-ext-diff",
                 "--diff-filter=AMT", base, head, "--").split(b"\0")
    result = {}
    for header, rawpath in zip(fields[0:-1:2], fields[1::2]):
        oldmode, newmode, oldsha, newsha, _ = header[1:].decode().split()
        path = rawpath.decode("utf-8", "surrogateescape")
        result[path] = (oldmode, newmode, oldsha, newsha)
    return result


def read_blobs(repo, ids):
    ids = sorted(set(sha for sha in ids if sha.strip("0")))
    if not ids:
        return {}
    proc = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"],
                          input=("\n".join(ids) + "\n").encode(), capture_output=True, check=True)
    data = proc.stdout
    cursor = 0
    result = {}
    for sha in ids:
        end = data.index(b"\n", cursor)
        label, kind, size = data[cursor:end].split()
        if label.decode() != sha or kind != b"blob":
            raise ValueError("unexpected object from git cat-file")
        cursor = end + 1
        result[sha] = data[cursor:cursor + int(size)]
        cursor += int(size) + 1
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--coverage", required=True, type=Path, help="coverage.py JSON for the head commit")
    parser.add_argument("--include", action="append", help="repository-relative glob (default: *.py)")
    parser.add_argument("--threshold", default="80", help="percentage, e.g. 80 or 85.5")
    parser.add_argument("--compact", action="store_true", help="minimize edit runs after edit length")
    parser.add_argument("--max-pairs", type=int, default=500000, help="per-file work cap")
    args = parser.parse_args(argv)
    threshold = Fraction(args.threshold) / 100
    if not 0 <= threshold <= 1 or args.max_pairs < 1:
        raise ValueError("threshold must be 0..100 and max-pairs must be positive")
    report = json.loads(args.coverage.read_text(encoding="utf-8"))
    coverage = {key.replace("\\", "/"): val for key, val in report["files"].items()}
    base, head = commit(args.repo, args.base), commit(args.repo, args.head)
    changes = {path: info for path, info in changed_blobs(args.repo, base, head).items()
               if any(fnmatchcase(path, expr) for expr in (args.include or ["*.py"]))}
    supported = {path: info for path, info in changes.items()
                 if info[0] in {"000000", "100644", "100755"} and info[1] in {"100644", "100755"}}
    blobs = read_blobs(args.repo, [sha for _, _, left, right in supported.values() for sha in (left, right)])
    unknown = {path: "non-regular file" for path in changes.keys() - supported.keys()}
    files = {}
    total = {name: {"margin": 0, "measured": 0, "hit": 0} for name in ("low", "high")}
    for path, (_, _, oldsha, newsha) in supported.items():
        if path not in coverage:
            unknown[path] = "missing head coverage"
            continue
        old, new = blobs.get(oldsha, b""), blobs[newsha]
        if b"\0" in old or b"\0" in new:
            unknown[path] = "binary content"
            continue
        labels = coverage[path]
        try:
            bounds = audit(lines(old), lines(new), set(labels["executed_lines"]),
                           set(labels["missing_lines"]), threshold, args.compact, args.max_pairs)
        except (WorkLimit, ValueError, KeyError) as exc:
            unknown[path] = str(exc)
            continue
        files[path] = bounds
        for name, totals in total.items():
            for field in totals:
                totals[field] += bounds[name][field]
    verdict = "incomplete" if unknown else status(total["low"], total["high"])
    print(json.dumps({"status": verdict, "base": base, "head": head, "threshold_percent": args.threshold,
                      "compact": args.compact, "totals": total, "unknown": unknown, "files": files},
                     indent=2, ensure_ascii=True))
    return {"pass": 0, "empty": 0, "fail": 1, "sensitive": 2, "fail-or-empty": 2, "incomplete": 3}[verdict]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, ZeroDivisionError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(3)
