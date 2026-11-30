#!/usr/bin/env python3
"""Fast-forward the primary checkout's `main` to origin/main without ever touching local work.

Run by the aisis-main-sync.timer every few minutes (and by hand: `aisis_main_sync.py [REPO]`). `gh ship` fast-forwards
the primary after a merge only when it is clean, so a dirty primary used to stay behind. This job never stashes, resets
or restores anything: it only runs `git merge --ff-only --no-overwrite-ignore`, which keeps local edits in files the update
does not touch and refuses (changing nothing) when an edit or an untracked/ignored file is in the way.
  - not on main, an operation in progress, local commits origin/main lacks, or already up to date -> do nothing, exit 0
  - dirty tree: `rig checkpoint save` first (once per origin/main commit, so a standing blocker does not pile up
    checkpoints), then untracked files byte-identical to origin/main are dropped (they would block the merge), then the merge
  - the merge refuses -> exit 1 with git's reason (the files in the way are named); the owner or an agent resolves it,
    nothing was moved and the checkpoint holds the whole tree
Only one run at a time (flock under .git). Environment: AISIS_SYNC_CHECKPOINT overrides the checkpoint command (it receives
the repo path as its last argument).
"""
import fcntl
import os
import shlex
import subprocess
import sys
from pathlib import Path

GIT = "git"


class SyncError(Exception):
    pass


def run_git(repo: Path, *args: str, check: bool = True, raw: bool = False) -> subprocess.CompletedProcess:
    done = subprocess.run([GIT, "-C", str(repo), *args], capture_output=True, text=not raw, errors=None if raw else "replace", timeout=120)
    if check and done.returncode != 0:
        err = done.stderr.decode(errors="replace") if raw else done.stderr
        raise SyncError(f"git {' '.join(args)} failed ({done.returncode}): {err.strip()}")
    return done


def out(repo: Path, *args: str) -> str:
    return run_git(repo, *args).stdout.strip()


def git_path(repo: Path, name: str) -> Path:
    return Path(out(repo, "rev-parse", "--path-format=absolute", "--git-path", name))


def primary_checkout() -> Path:
    here = Path(__file__).resolve().parent
    return Path(out(here, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent


def checkpoint(repo: Path, origin_sha: str) -> None:
    marker = git_path(repo, "aisis-main-sync-checkpointed")
    if marker.exists() and marker.read_text().strip() == origin_sha:
        return
    override = os.environ.get("AISIS_SYNC_CHECKPOINT")
    cmd = [*shlex.split(override), str(repo)] if override else ["rig", "checkpoint", "-C", str(repo), "-m", "aisis-main-sync", "save"]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        raise SyncError(f"checkpoint failed ({done.returncode}): {done.stderr.strip()}")
    marker.write_text(origin_sha + "\n")


def operation_in_progress(repo: Path) -> bool:
    markers = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")
    return any(git_path(repo, m).exists() for m in markers)


def untracked(repo: Path) -> list[str]:
    raw = run_git(repo, "ls-files", "-o", "--exclude-standard", "-z", raw=True).stdout
    return [os.fsdecode(p) for p in raw.split(b"\0") if p]


def same_as_origin(repo: Path, rel: str) -> bool:
    shown = run_git(repo, "show", f"origin/main:{rel}", check=False, raw=True)
    path = repo / rel
    return shown.returncode == 0 and path.is_file() and not path.is_symlink() and path.read_bytes() == shown.stdout


def added_upstream(repo: Path) -> set[str]:
    raw = run_git(repo, "diff", "--no-renames", "--name-only", "--diff-filter=A", "-z", "HEAD", "origin/main", raw=True).stdout
    return {os.fsdecode(p) for p in raw.split(b"\0") if p}


def forward(repo: Path) -> subprocess.CompletedProcess:
    return run_git(repo, "merge", "--ff-only", "--no-overwrite-ignore", "--no-autostash", "--quiet", "origin/main", check=False)


def sync(repo: Path) -> int:
    run_git(repo, "fetch", "--quiet", "origin", "main")
    if run_git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip() != "main":
        print("primary is not on main: skipped")
        return 0
    if operation_in_progress(repo):
        print("a merge/rebase/cherry-pick is in progress: skipped")
        return 0
    if run_git(repo, "merge-base", "--is-ancestor", "origin/main", "HEAD", check=False).returncode == 0:
        return 0
    if run_git(repo, "merge-base", "--is-ancestor", "HEAD", "origin/main", check=False).returncode != 0:
        print("main has local commits origin/main lacks: skipped")
        return 0
    if out(repo, "status", "--porcelain", "--untracked-files=all"):
        checkpoint(repo, out(repo, "rev-parse", "origin/main"))
        # Only paths the update adds can block the merge. An identical copy is moved aside for the merge (origin/main brings the
        # file back), then deleted if the merge went through or moved back in place if it refused.
        incoming = added_upstream(repo)
        identical = [rel for rel in untracked(repo) if rel in incoming and same_as_origin(repo, rel)]
        for rel in identical:
            (repo / rel).rename(repo / f"{rel}.aisis-main-sync")
        moved = forward(repo)
        for rel in identical:
            leftover = repo / f"{rel}.aisis-main-sync"
            if moved.returncode == 0:
                leftover.unlink()
                print(f"dropped {rel}: identical to origin/main")
            else:
                leftover.rename(repo / rel)
    else:
        moved = forward(repo)
    if moved.returncode != 0:
        raise SyncError(f"main not fast-forwarded, nothing was changed: {moved.stderr.strip() or moved.stdout.strip()}")
    print("fast-forwarded main")
    return 0


def main() -> int:
    repo = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else primary_checkout()
    try:
        with open(git_path(repo, "aisis-main-sync.lock"), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("another sync is running: skipped")
                return 0
            return sync(repo)
    except (SyncError, OSError, subprocess.SubprocessError) as error:
        print(f"aisis-main-sync: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
