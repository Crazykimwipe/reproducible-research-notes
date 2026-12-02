"""Offline Haliax PR 180 reproduction. Requires Python 3.11+ and Git."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
INPUTS = HERE / "inputs"
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def git(repo, *args, data=None):
    return subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false", *args],
                          input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV,
                          check=True).stdout


def extract_dependencies(lib):
    for archive in INPUTS.glob("*.whl"):
        with ZipFile(archive) as whl:
            for item in whl.infolist():
                target = (lib / item.filename).resolve()
                if not target.is_relative_to(lib):
                    raise ValueError("unexpected path in wheel")
            whl.extractall(lib)
    (lib / "markupsafe").mkdir()
    with tarfile.open(next(INPUTS.glob("*.tar.gz")), mode="r:gz") as tar:
        for item in tar.getmembers():
            m = re.fullmatch(r"[^/]+/src/markupsafe/([a-zA-Z_]+\.py)", item.name)
            if m and item.isfile():
                (lib / "markupsafe" / m[1]).write_bytes(tar.extractfile(item).read())


def git_lines(data):
    parts = data.split(b"\n")
    return [line + b"\n" for line in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def lcs(old, new):
    masks = {}
    for j, line in enumerate(new):
        masks[line] = masks.get(line, 0) | 1 << j
    state = 0
    for line in old:
        combined = state | masks.get(line, 0)
        state = combined & ~(combined - ((state << 1) | 1))
    return state.bit_count()


def edits(patch):
    added = []
    deletions = 0
    pos = None
    for line in patch.split(b"\n"):
        match = HUNK.match(line)
        if match:
            pos = int(match[1])
        elif pos is not None and line.startswith(b"+"):
            added.append(pos)
            pos += 1
        elif pos is not None and line.startswith(b" "):
            pos += 1
        elif pos is not None and line.startswith(b"-"):
            deletions += 1
    return added, deletions


def trimmed_suffix(old, new):
    """Reproduce trim_common_tail in git v2.50.0 xdiff-interface.c."""
    n = 0
    while n + 1024 <= min(len(old), len(new)):
        a = old[len(old) - n - 1024:len(old) - n]
        b = new[len(new) - n - 1024:len(new) - n]
        if a != b:
            break
        n += 1024
    if not n:
        return 0
    first_lf = old[-n:].find(b"\n")
    return 0 if first_lf < 0 else n - (first_lf + 1)


def run_diff_cover(repo, lib, mode, options):
    # Invoke the upstream console entry point inside the unpacked, hash-verified release.
    runner = ("import sys;sys.path.insert(0,sys.argv.pop(1));"
              "from diff_cover.diff_cover_tool import main;sys.exit(main())")
    report = mode + ".json"
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-c", runner, str(lib),
               "coverage.xml", "--fail-under=80", "--format", "json:" + report, *options]
    proc = subprocess.run(command, cwd=repo, capture_output=True, env=ENV)
    if proc.returncode not in (0, 1) or not (repo / report).is_file():
        raise RuntimeError(proc.stderr.decode("utf-8", "replace"))
    info = json.loads((repo / report).read_bytes())
    measured, missed = info["total_num_lines"], info["total_num_violations"]
    return {"hits": measured - missed, "measured": measured, "display_percent": info["total_percent_covered"],
            "exit_code": proc.returncode}


def main():
    if sys.version_info < (3, 11):
        raise SystemExit("diff-cover 11.0.5 requires Python 3.11 or later")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path, help="also write the observations as JSON")
    args = parser.parse_args()
    spec = json.loads((HERE / "inputs.json").read_bytes())
    for name, metadata in spec["files"].items():
        data = (INPUTS / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != metadata["sha256"]:
            raise ValueError("SHA-256 mismatch " + name)
    base, head, path = (spec[n] for n in ("base", "head", "path"))
    result = {"repo": "stanford-crfm/haliax", "pr": 180, "base": base, "head": head, "path": path,
              "diff_cover": "11.0.5", "xml_sha256": spec["files"]["coverage.xml"]["sha256"], "runs": {}}
    with TemporaryDirectory(dir=HERE, prefix="tmp-replay-") as name:
        work = Path(name).resolve()
        assert work.parent == HERE
        repo, lib = work / "repo", work / "deps"
        repo.mkdir()
        lib.mkdir()
        extract_dependencies(lib)
        git(repo, "init", "--quiet")
        git(repo, "unpack-objects", "-q", data=(INPUTS / "git-objects.pack").read_bytes())
        for oid in spec["git_object_ids"]:
            git(repo, "cat-file", "-e", oid)
        git(repo, "update-ref", "refs/heads/replay", head)
        git(repo, "symbolic-ref", "HEAD", "refs/heads/replay")
        (repo / ".git" / "shallow").write_text(base + "\n" + head + "\n", encoding="ascii")
        result["git"] = git(repo, "--version").decode().strip()
        files = git(repo, "diff", "--no-renames", "--name-only", base, head).decode().splitlines()
        if files != [path]:
            raise ValueError(f"unexpected changed files: {files}")
        old = git(repo, "show", base + ":" + path)
        new = git(repo, "show", head + ":" + path)
        old_lines, new_lines = git_lines(old), git_lines(new)
        length = lcs(old_lines, new_lines)
        result.update({"old_lines": len(old_lines), "new_lines": len(new_lines), "lcs_length": length,
                       "base_blob": git(repo, "rev-parse", base + ":" + path).decode().strip(),
                       "head_blob": git(repo, "rev-parse", head + ":" + path).decode().strip()})
        f = repo / path
        f.parent.mkdir(parents=True)
        f.write_bytes(old)
        original = (INPUTS / "author.diff").read_bytes()
        git(repo, "apply", "--whitespace=nowarn", "-", data=original)
        if f.read_bytes() != new:
            raise ValueError("applying the published patch did not reproduce the head")
        (repo / "coverage.xml").write_bytes((INPUTS / "coverage.xml").read_bytes())
        patches = {f"U{n}": git(repo, "diff", "--no-color", "--no-ext-diff", "--no-textconv",
                   "--diff-algorithm=myers", "--indent-heuristic", f"-U{n}", base, head) for n in (0, 1, 3)}
        patches["author"] = original
        patches["U0-function-context"] = git(repo, "diff", "--no-color", "--no-ext-diff", "--no-textconv",
                "--diff-algorithm=myers", "--indent-heuristic", "-U0", "--function-context", base, head)
        chosen = {}
        for mode, patch in patches.items():
            added, deleted = edits(patch)
            if (len(added), deleted) != (len(new_lines) - length, len(old_lines) - length):
                raise ValueError("nonminimal diff " + mode)
            chosen[mode] = set(added)
            filename = mode + ".diff"
            (repo / filename).write_bytes(patch)
            run = run_diff_cover(repo, lib, mode, ["--diff-file", filename])
            run.update({"added": len(added), "deleted": deleted})
            result["runs"][mode] = run
        result["runs"]["diff-cover-default-context"] = run_diff_cover(repo, lib, "internal",
                ["--compare-branch", base, "--diff-range-notation", "..", "--ignore-staged", "--ignore-unstaged"])
        if chosen["U1"] != chosen["U3"] or chosen["U3"] != chosen["author"]:
            raise ValueError("published additions differ from the context-enabled patches")
        result["only_added_at_U0"] = sorted(chosen["U0"] - chosen["U3"])
        result["only_added_at_U3"] = sorted(chosen["U3"] - chosen["U0"])
        line_hits = {int(line.attrib["number"]): int(line.attrib["hits"])
                     for cls in ET.fromstring((repo / "coverage.xml").read_bytes()).iter("class")
                     if cls.attrib["filename"] == path for line in cls.iter("line")}
        result["switched_lines"] = {str(n): {"text": new_lines[n-1].decode().rstrip("\n"), "xml_hits": line_hits.get(n)}
                                    for n in sorted(chosen["U0"] ^ chosen["U3"])}
        trimmed = trimmed_suffix(old, new)
        tail = old[-trimmed:]
        if not trimmed or tail != new[-trimmed:]:
            raise ValueError("expected an identical trimmable suffix")
        (repo / "trimmed-old").write_bytes(old[:-trimmed])
        (repo / "trimmed-new").write_bytes(new[:-trimmed])
        control = subprocess.run(["git", "-c", "core.autocrlf=false", "diff", "--no-index", "--text",
                "--diff-algorithm=myers", "--indent-heuristic", "-U3", "--", "trimmed-old", "trimmed-new"],
                cwd=repo, env=ENV, capture_output=True)
        if control.returncode != 1 or set(edits(control.stdout)[0]) != chosen["U0"]:
            raise ValueError("trimming the suffix did not reproduce U0's changed lines")
        result["suffix_control"] = {"removed_bytes": trimmed, "removed_LF": tail.count(b"\n"),
                                    "trimmed_U3_has_exactly_full_U0_additions": True}
        expected = {"U0": (15, 19, 1), "U1": (16, 20, 0), "U3": (16, 20, 0),
                    "author": (16, 20, 0), "U0-function-context": (16, 20, 0),
                    "diff-cover-default-context": (15, 19, 1)}
        for mode, r in result["runs"].items():
            observed = r["hits"], r["measured"], r["exit_code"]
            print(f"{mode:26s} {r['hits']}/{r['measured']} covered   exit {r['exit_code']}")
            if observed != expected[mode]:
                raise RuntimeError(f"{mode} produced {observed}; expected {expected[mode]}")
    print(f"{result['git']}, diff-cover {result['diff_cover']}, LCS {length}, +41/-17")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
