"""Rebuild dust/integration: main plus every branch in integration-branches.txt, merged in order.

The feature branches stay clean, one feature each (they are what goes upstream as pull requests);
dust/integration is only for using and testing them together, and is rebuilt from scratch rather
than edited. Works the same on Windows and Linux:

    python scripts/rebuild_integration.py            # rebuild, then run the tests
    python scripts/rebuild_integration.py --no-tests
    python scripts/rebuild_integration.py --push     # also push it to your fork (force: it is rebuilt)

Run it from a clean working tree. When two branches change the same lines, it stops and says which;
fix it on the later feature branch (so its pull request carries the fix too) and run it again.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = "dust/integration"
BASE = "main"
LIST = "integration-branches.txt"
ATTRIBUTES = ("# dust/integration only: the feature branches each add their own \"Unreleased\" section here,\n"
              "# so keep every side when they meet instead of stopping on a conflict.\n"
              "CHANGELOG.md merge=union\n")


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], text=True, capture_output=True, check=check)


def branches(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-tests", action="store_true")
    ap.add_argument("--push", action="store_true", help=f"push {TARGET} to origin (with --force-with-lease)")
    ap.add_argument("--remote", default="origin")
    args = ap.parse_args()

    if git("status", "--porcelain").stdout.strip():
        print("The working tree has changes: commit or stash them first.")
        return 2
    # The list and this script live on the integration branch: read them before switching.
    listed = branches((ROOT / LIST).read_text(encoding="utf-8"))
    script = Path(__file__).read_text(encoding="utf-8")
    workflow = ROOT / ".github" / "workflows" / "tests.yml"
    workflow_text = workflow.read_text(encoding="utf-8") if workflow.is_file() else ""
    # Named refspecs, so a clone that tracks only some branches gets these too.
    git("fetch", args.remote, *[f"+refs/heads/{b}:refs/remotes/{args.remote}/{b}" for b in [BASE, *listed]],
        check=False)
    git("fetch", args.remote, f"+refs/heads/{TARGET}:refs/remotes/{args.remote}/{TARGET}", check=False)  # for --push
    for b in [BASE, *listed]:
        if git("rev-parse", "--verify", "--quiet", f"{args.remote}/{b}", check=False).returncode != 0:
            print(f"{args.remote}/{b} doesn't exist: push it first, or take it out of {LIST}.")
            return 2

    git("checkout", "-q", "-B", TARGET, f"{args.remote}/{BASE}")
    (ROOT / ".gitattributes").write_text(ATTRIBUTES, encoding="utf-8")
    (ROOT / LIST).write_text("# Branches merged into dust/integration, in this order, by "
                             "scripts/rebuild_integration.py.\n# One per line; add a new feature branch at the "
                             "end. Lines starting with # are skipped.\n" + "\n".join(listed) + "\n", encoding="utf-8")
    (ROOT / "scripts").mkdir(exist_ok=True)
    (ROOT / "scripts" / "rebuild_integration.py").write_text(script, encoding="utf-8")
    keep = [".gitattributes", LIST, "scripts/rebuild_integration.py"]
    if workflow_text:                  # the Windows + Linux test run on GitHub
        workflow.parent.mkdir(parents=True, exist_ok=True)
        workflow.write_text(workflow_text, encoding="utf-8")
        keep.append(".github/workflows/tests.yml")
    git("add", *keep)
    git("commit", "-q", "-m", "Integration branch: merge list, rebuild script, test workflow, keep every CHANGELOG section")
    for b in listed:
        r = git("merge", "--no-ff", "--no-edit", "-q", f"{args.remote}/{b}", check=False)
        if r.returncode != 0:
            clash = git("diff", "--name-only", "--diff-filter=U").stdout.split()
            git("merge", "--abort", check=False)
            print(f"{b} clashes with the branches before it in: {', '.join(clash) or '(see git output)'}\n"
                  f"Fix it on {b} (merge or rebase it onto the branch it clashes with), push, and run this again.")
            print(r.stdout + r.stderr)
            return 1
        print(f"merged {b}")
    if not args.no_tests:
        print("Running the tests ...")
        rc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT).returncode
        if rc != 0:
            print("Some tests failed (see above). Not pushed.")
            return rc
    if args.push:
        # Replace the pushed branch only if it is still what was fetched above (nothing pushed since).
        seen = git("rev-parse", "--verify", "--quiet", f"refs/remotes/{args.remote}/{TARGET}", check=False).stdout.strip()
        r = git("push", f"--force-with-lease={TARGET}:{seen}", "-u", args.remote, TARGET, check=False)
        if r.returncode != 0:
            print(f"Couldn't push {TARGET}:\n{r.stderr}")
            return 1
        print(f"pushed {TARGET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
