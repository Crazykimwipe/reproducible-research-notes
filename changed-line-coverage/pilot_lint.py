"""Replay the fixed three-project history with one pinned Ruff configuration."""

import argparse
import ast
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from diff_gate import WorkLimit, audit, changed_blobs, commit, git, lines, read_blobs


PROJECTS = (("click", "pallets/click", "8.1.7"), ("packaging", "pypa/packaging", "24.2"),
            ("pygments", "pygments/pygments", "2.18.0"))
ALGORITHMS = ("myers", "minimal", "histogram", "patience")
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def added_lines(patch):
    result = defaultdict(set)
    path = None
    current = None
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):
            path, current = None, None
        elif current is None and line.startswith(b"+++ "):
            field = line[4:]
            if field.startswith(b'"'):
                field = ast.literal_eval(field.rstrip(b"\t").decode("latin1")).encode("latin1")
            else:
                field = field.rstrip(b"\t")
            if field.startswith(b"b/"):
                path = field[2:].decode("utf-8", "surrogateescape")
        elif header := HUNK.match(line):
            current = int(header[1])
        elif current is not None and line.startswith((b"+", b" ")):
            if path is not None and line.startswith(b"+"):
                result[path].add(current)
            current += 1
    return result


def actual(repo, base, head, algorithm, indent, context=0):
    output = git(repo, "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff",
                 "--no-textconv", "--text", "--no-renames", "--unified=" + str(context), "--inter-hunk-context=0",
                 "--src-prefix=a/", "--dst-prefix=b/", "--diff-algorithm=" + algorithm,
                 "--indent-heuristic" if indent else "--no-indent-heuristic", base, head, "--", "*.py")
    return added_lines(output)


def lint(ruff, blobs, heads):
    # Preserve original directory structure within each snapshot. Ruff never imports the files.
    answers = {}
    with TemporaryDirectory() as folder:
        root = Path(folder)
        locations = {}
        for sha, path in sorted(heads):
            target = root / sha / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blobs[sha])
            locations[target.resolve()] = (sha, path)
            answers[sha, path] = (set(), set())
        args = [ruff, "check", "--isolated", "--no-cache", "--no-respect-gitignore", "--select",
                "E501,F401,F841", "--line-length", "88", "--output-format", "json", "--exit-zero"]
        # Explicit paths also check example files under Ruff's default excluded directories.
        batch, size = [], 0
        def run_batch(paths):
            proc = subprocess.run([*args, *paths], check=True, capture_output=True)
            for row in json.loads(proc.stdout):
                target = Path(row["filename"]).resolve()
                flags, errors = answers[locations[target]]
                code = row["code"]
                if code in {"E501", "F401", "F841"}:
                    flags.add(row["location"]["row"])
                else:
                    errors.add(str(code))
        for target in locations:
            if size + len(str(target)) > 16000:
                run_batch(batch)
                batch, size = [], 0
            batch.append(str(target))
            size += len(str(target)) + 3
        if batch:
            run_batch(batch)
    return answers


def project(repo, slug, ruff, limit, context):
    head = commit(repo, "HEAD")
    revisions = git(repo, "rev-list", "--first-parent", "--max-count=61", head).decode().splitlines()
    if len(revisions) != 61:
        raise ValueError(f"need 61 revisions at {slug}")
    changes = []
    for tip, base in zip(revisions, revisions[1:]):
        changes.append({p: info for p, info in changed_blobs(repo, base, tip).items() if p.endswith(".py")})
    blob_ids = [sha for change in changes for _, _, left, right in change.values() for sha in (left, right)]
    blobs = read_blobs(repo, blob_ids)
    heads = {(info[3], p) for change in changes for p, info in change.items() if info[1].startswith("100")}
    diagnostics = lint(ruff, blobs, heads)
    rows = []
    for (tip, base), change in zip(zip(revisions, revisions[1:]), changes):
        row = {"repo": slug, "head": tip, "base": base, "files": len(change), "unknown": {},
               "warnings_in_heads": 0, "all_bounds": [0, 0], "compact_bounds": [0, 0],
               "git_counts": {}, "theory_examples": {}}
        flags = {}
        for path, (oldmode, mode, left, right) in change.items():
            if oldmode not in {"100644", "100755", "000000"} or mode not in {"100644", "100755"}:
                row["unknown"][path] = "non-regular file"
                continue
            warnings, errors = diagnostics[right, path]
            if errors:
                row["unknown"][path] = "Ruff: " + ",".join(sorted(errors))
                continue
            if not warnings:
                continue
            flags[path] = warnings
            row["warnings_in_heads"] += len(warnings)
            old, new = lines(blobs.get(left, b"")), lines(blobs[right])
            for policy, compact in (("all_bounds", False), ("compact_bounds", True)):
                try:
                    result = audit(old, new, set(), warnings, Fraction(1), compact, limit)
                except WorkLimit as error:
                    row["unknown"][path] = str(error)
                    break
                subsets = [sorted(warnings.intersection(result[name]["added"])) for name in ("high", "low")]
                for idx, subset in enumerate(subsets):
                    row[policy][idx] += len(subset)
                if subsets[0] != subsets[1]:
                    row["theory_examples"].setdefault(path, {})[policy] = subsets
        variants = [(alg, setting) for alg in ALGORITHMS for setting in (True, False)]
        if flags:
            with ThreadPoolExecutor(max_workers=4) as executor:
                patches = list(executor.map(lambda v: actual(repo, base, tip, *v, context), variants))
        else:
            patches = [{}] * len(variants)
        examples = []
        for (alg, setting), patch in zip(variants, patches):
            name = alg if setting else alg + "/no-indent"
            visible = {p: sorted(w.intersection(patch.get(p, ()))) for p, w in flags.items()}
            visible = {p: points for p, points in visible.items() if points}
            row["git_counts"][name] = sum(map(len, visible.values()))
            examples.append(visible)
        row["git_line_ids_vary"] = any(example != examples[0] for example in examples)
        if row["git_line_ids_vary"]:
            row["git_witnesses"] = dict(zip(row["git_counts"], examples))
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repos", type=Path, required=True, help="contains linegate-research-{click,packaging,pygments}")
    parser.add_argument("--ruff", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-pairs", type=int, default=500000)
    parser.add_argument("--context", type=int, default=0)
    args = parser.parse_args()
    version = subprocess.check_output([args.ruff, "--version"]).decode().strip()
    if version != "ruff 0.11.13":
        raise ValueError(version)
    results = []
    with args.out.open("w", encoding="utf-8", newline="\n") as target:
        for name, slug, tag in PROJECTS:
            repo = args.repos / ("linegate-research-" + name)
            rows = project(repo, slug, args.ruff, args.max_pairs, args.context)
            for row in rows:
                row["tag"] = tag
                row["context"] = args.context
                target.write(json.dumps(row, sort_keys=True) + "\n")
            target.flush()
            results.extend(rows)
            print(slug, len(rows), rows[0]["head"], flush=True)
    print("complete", sum(not r["unknown"] for r in results), "of", len(results))


if __name__ == "__main__":
    main()
