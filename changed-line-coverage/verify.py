"""Independent exhaustive oracle plus an end-to-end coverage.py JSON / Git check."""

import itertools
import json
import os
from fractions import Fraction
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from diff_gate import audit, lines
from pilot_lint import added_lines


def alignments(old, new):
    pairs = []
    # Enumerate index subsets on both sides, independent of any DP or edit path recurrence.
    for length in range(min(len(old), len(new)), -1, -1):
        for left in itertools.combinations(range(len(old)), length):
            for right in itertools.combinations(range(len(new)), length):
                if any(old[i] != new[j] for i, j in zip(left, right)):
                    continue
                added = tuple(j + 1 for j in range(len(new)) if j not in right)
                links = [(-1, -1), *zip(left, right), (len(old), len(new))]
                runs = sum(c != a + 1 or d != b + 1 for (a, b), (c, d) in zip(links, links[1:]))
                pairs.append((added, runs))
        if pairs:
            return length, pairs


def exhaustive():
    count = 0
    words = [w for size in range(4) for w in itertools.product("AB", repeat=size)]
    for old in words:
        for new in words:
            length, oracle = alignments(old, new)
            fewest = min(g for _, g in oracle)
            for choices in itertools.product("HM.", repeat=len(new)):
                hits = {j for j, c in enumerate(choices, 1) if c == "H"}
                misses = {j for j, c in enumerate(choices, 1) if c == "M"}
                for cut in (Fraction(4, 5), Fraction(1)):
                    def score(added):
                        measured = len((hits | misses).intersection(added))
                        margin = cut.denominator * len(hits.intersection(added)) - cut.numerator * measured
                        return margin, measured
                    for compact in (False, True):
                        options = [(a, g) for a, g in oracle if not compact or g == fewest]
                        values = [score(a) for a, _ in options]
                        bounds = audit(old, new, hits, misses, cut, compact)
                        assert bounds["lcs"] == length
                        for name, edge in (("low", min), ("high", max)):
                            target = edge(s for s, _ in values)
                            den = max(n for s, n in values if s == target)
                            point = bounds[name]
                            assert (point["margin"], point["measured"]) == (target, den)
                            assert (tuple(point["added"]), point["edit_runs"]) in options
                        count += 1
    return count


def end_to_end():
    script = Path(__file__).with_name("diff_gate.py").resolve()
    def step(repo, *args):
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    with TemporaryDirectory() as name:
        repo = Path(name)
        step(repo, "init", "-q")
        step(repo, "config", "user.email", "fixture@localhost")
        step(repo, "config", "user.name", "fixture")
        step(repo, "config", "core.autocrlf", "false")
        for idx, content in enumerate((b"pass\n", b"pass\npass\n")):
            (repo / "repeat.py").write_bytes(content)
            step(repo, "add", "repeat.py")
            step(repo, "-c", "commit.gpgSign=false", "commit", "-qm", str(idx))
        report = repo / "cov.json"
        cmd = [sys.executable, str(script), "--repo", str(repo), "--base", "HEAD^", "--head", "HEAD",
               "--coverage", str(report), "--threshold", "80", "--compact"]
        for hits, misses, code, label in [([1], [2], 2, "sensitive"), ([1, 2], [], 0, "pass"),
                                        ([], [1, 2], 1, "fail"), ([], [], 0, "empty"),
                                        ([], [2], 2, "fail-or-empty"), ([], [3], 3, "incomplete")]:
            report.write_text(json.dumps({"files": {"repeat.py": {"executed_lines": hits,
                                                                  "missing_lines": misses}}}))
            result = subprocess.run(cmd, capture_output=True)
            assert (result.returncode, json.loads(result.stdout)["status"]) == (code, label)
        report.write_text('{"files":{}}')
        assert subprocess.run(cmd, capture_output=True).returncode == 3
        report.write_text('{"files":{"repeat.py":{"executed_lines":[1],"missing_lines":[2]}}}')
        assert subprocess.run([*cmd, "--max-pairs", "1"], capture_output=True).returncode == 3
        if "--action" in sys.argv:
            import yaml
            definition = yaml.safe_load(script.with_name("action.yml").read_text(encoding="utf-8"))
            shell = definition["runs"]["steps"][0]["run"]
            # GitHub's shell invocation supplies bash strict options and a Python command.
            bindir = repo / "bin"
            bindir.mkdir()
            (bindir / "python").symlink_to(sys.executable)
            output = repo / "outputs"
            env = {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
                   "GITHUB_ACTION_PATH": str(script.parent), "GITHUB_OUTPUT": str(output),
                   "INPUT_BASE": "HEAD^", "INPUT_HEAD": "HEAD", "INPUT_COVERAGE": str(report),
                   "INPUT_THRESHOLD": "80", "INPUT_INCLUDE": "*.py"}
            result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", shell], cwd=repo,
                                    env=env, capture_output=True)
            assert result.returncode == 2 and output.read_text().strip() == "status=sensitive", result.stderr
            print("composite action YAML, Bash exit code and status output passed")
    assert lines(b"a\r\nb\rc\nend") == [b"a\r\n", b"b\rc\n", b"end"]
    sample = b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,0 +2,3 @@\n+\n++++ b/fake\n+third\n"
    assert dict(added_lines(sample)) == {"a.py": {2, 3, 4}}


if __name__ == "__main__":
    print("exhaustive comparisons", exhaustive(), flush=True)
    end_to_end()
    print("Git-to-coverage CLI and parser checks passed")
