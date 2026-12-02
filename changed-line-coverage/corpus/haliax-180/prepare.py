"""Fetch precisely identified public inputs for replay.py; no installation is performed."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen


HERE = Path(__file__).resolve().parent
ASSETS = HERE / "inputs"
BASE = "7b0fd0985a8ab4cb717339d60e7da1eeeedd01db"
HEAD = "584e92511664d27cc0ba784f31b8f9dcbb3275b4"
PATH = "src/haliax/core.py"
REPO = "https://github.com/stanford-crfm/haliax.git"
ART = ("https://raw.githubusercontent.com/SageSELab/Agentic-Pull-Request-Test-Coverage/"
       "8bd7ca541a19f549692d945ff0981c8a4560a8b3/python-pr-analysis/")
PACKAGES = [("diff-cover", "11.0.5"), ("chardet", "5.2.0"), ("Jinja2", "3.1.6"),
            ("pluggy", "1.6.0"), ("Pygments", "2.19.2"), ("MarkupSafe", "3.0.3")]


def read(url):
    with urlopen(Request(url, headers={"User-Agent": "Public-coverage-replication"}), timeout=45) as r:
        return r.read()


def git(folder, *arguments, data=None):
    return subprocess.run(["git", "-C", str(folder), *arguments], input=data, check=True,
                          stdout=subprocess.PIPE, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout


def main():
    ASSETS.mkdir(exist_ok=True)
    files = {}

    def add(name, data, url, expected=None):
        actual = hashlib.sha256(data).hexdigest()
        if expected and actual != expected:
            raise ValueError(name + " digest mismatch")
        (ASSETS / name).write_bytes(data)
        files[name] = {"bytes": len(data), "sha256": actual, "source": url}

    for name, relative in [("coverage.xml", "after-pr-coverage-report/3249196962.xml"),
                           ("author.diff", "py-pr-patches/3249196962.diff")]:
        url = ART + relative
        expected = "2bfc5d5f2650d1de3461377e941a5fe852bb86d799f19de469a7b9d8dafcce41" if name.endswith("xml") else None
        add(name, read(url), url, expected)
    for package, version in PACKAGES:
        api = f"https://pypi.org/pypi/{package}/{version}/json"
        dist = json.loads(read(api))
        if package == "MarkupSafe":
            # The c extension is optional. The sdist contains the portable Python fallback.
            wanted = [s for s in dist["urls"] if s["packagetype"] == "sdist"]
        else:
            wanted = [s for s in dist["urls"] if s["filename"].endswith("none-any.whl")]
        if len(wanted) != 1:
            raise ValueError(f"{package} has {len(wanted)} matching distributions")
        one = wanted[0]
        add(one["filename"], read(one["url"]), one["url"], one["digests"]["sha256"])
    with TemporaryDirectory(dir=HERE, prefix="tmp-src-") as tmp:
        folder = Path(tmp).resolve()
        assert folder.parent == HERE
        git(folder, "init", "--bare", "--quiet")
        git(folder, "remote", "add", "origin", REPO)
        git(folder, "fetch", "--quiet", "--filter=blob:none", "--no-tags", "--depth=1", "origin", BASE, HEAD)
        objects = {BASE, HEAD}
        for rev in (BASE, HEAD):
            objects.add(git(folder, "rev-parse", f"{rev}^{{tree}}").decode().strip())
            listing = git(folder, "ls-tree", "-r", "-t", "-z", rev).split(b"\0")
            for entry in filter(None, listing):
                meta, name = entry.split(b"\t", 1)
                _, kind, oid = meta.decode().split()
                if kind == "tree" or name.decode() == PATH or name.split(b"/")[-1] == b".gitattributes":
                    objects.add(oid)
            if rev == HEAD:
                license_data = git(folder, "show", f"{HEAD}:LICENSE")
                add("haliax-LICENSE", license_data, f"https://raw.githubusercontent.com/stanford-crfm/haliax/{HEAD}/LICENSE")
        ids = ("\n".join(sorted(objects)) + "\n").encode()
        pack = git(folder, "pack-objects", "--stdout", data=ids)
        add("git-objects.pack", pack, REPO)
    (HERE / "inputs.json").write_text(json.dumps({"base": BASE, "head": HEAD, "path": PATH,
                "git_object_ids": sorted(objects), "files": files}, indent=2) + "\n", encoding="utf-8")
    print(f"Stored {len(files)} files; {sum(f['bytes'] for f in files.values()):,} bytes")


if __name__ == "__main__":
    main()
