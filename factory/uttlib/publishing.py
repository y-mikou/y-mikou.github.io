"""Append a post and publish it through the existing Git workflow."""

import fcntl
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2] / "docs"
MAX_POST_LENGTH = 140


def publish(words, peer=None, post_hash=None):
    if words:
        message = " ".join(words)
    else:
        try:
            message = input("> " if sys.stdin.isatty() else "")
        except EOFError:
            message = ""
    message = message.replace("\r", "").replace("\n", "").strip()
    if not message:
        raise ValueError("本文が空のため中止しました。")
    if peer is not None:
        message = f"@<{peer.nick} {peer.url}> {message}"
    if post_hash is not None:
        message = f"(#{post_hash}) {message}"
    if len(message) > MAX_POST_LENGTH:
        raise ValueError(
            f"警告: 投稿文が{len(message)}字で、上限の{MAX_POST_LENGTH}字を超えたため投稿を中断しました。"
        )

    filename = os.environ.get("TWTXT_FILE_NAME") or "twtxt.txt"
    target = REPO_DIR / filename
    if (Path(filename).is_absolute() or target.resolve() != target
            or not target.resolve().is_relative_to(REPO_DIR) or target.is_dir()):
        raise ValueError("投稿先には docs 内の通常ファイルを指定してください。")

    git_dir = Path(git("rev-parse", "--absolute-git-dir"))
    with (git_dir / "utt.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        journal = git_dir / "utt-pending.json"
        try:
            publish_locked(target, message, journal)
        except (OSError, subprocess.CalledProcessError):
            if journal.exists():
                print("投稿処理が中断されました。原因を解消後、同じ投稿を再実行すると再開します。",
                      file=sys.stderr)
            raise


def git(*args):
    return subprocess.check_output(
        ["git", "--literal-pathspecs", *args], cwd=REPO_DIR, text=True
    ).strip()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def publish_locked(target, message, journal):
    filename = str(target.relative_to(REPO_DIR))
    branch = git("symbolic-ref", "--short", "HEAD")
    remote = git("config", "--get", f"branch.{branch}.remote")
    ref = git("config", "--get", f"branch.{branch}.merge")
    request = [branch, remote, ref, filename, digest(message.encode())]
    pending = None
    if journal.exists():
        pending = json.loads(journal.read_text(encoding="utf-8"))
        if pending["request"] != request:
            raise ValueError("未完了の投稿があります。先に同じブランチで元の投稿を再実行してください。")

    elif not target.parent.is_dir() or git("status", "--porcelain", "--", filename):
        raise ValueError(f"{filename} に未確定の変更があるか、投稿先が存在しません。確認してください。")

    git("fetch", "--no-tags", remote, ref)
    upstream = git("rev-parse", "FETCH_HEAD")
    if pending is None:
        if git("rev-list", "--count", f"{upstream}..HEAD") != "0":
            raise ValueError("未送信のコミットがあります。投稿前に確認してください。")
        if git("rev-parse", "HEAD") != upstream:
            git("merge", "--ff-only", upstream)
        if target.resolve() != target or git("status", "--porcelain", "--", filename):
            raise ValueError("更新後の投稿先を確認してください。")
        original = target.read_bytes() if target.exists() else b""
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        pending = dict(request=request, base=upstream, timestamp=timestamp,
                       original=digest(original))
        temporary = journal.with_suffix(".tmp")
        temporary.write_text(json.dumps(pending), encoding="utf-8")
        temporary.replace(journal)

    base = pending["base"]
    timestamp = pending["timestamp"]
    suffix = f"{timestamp}\t{message}\n".encode()
    content = target.read_bytes() if target.exists() else b""
    head = git("rev-parse", "HEAD")
    if head == base:
        if digest(content) == pending["original"]:
            prefix = b"\n" if content and not content.endswith(b"\n") else b""
            with target.open("ab") as file:
                file.write(prefix + suffix)
        elif not matches_post(content, suffix, pending["original"]):
            raise ValueError("投稿先が変更されています。未完了の投稿を確認してください。")
        git("add", "--intent-to-add", "--", filename)
        git("commit", "--only", "-m", f"twtxt: {timestamp}", "--", filename)
        head = git("rev-parse", "HEAD")

    # A crash after commit or a failed push leaves the journal for this check.
    repo_path = git("rev-parse", "--show-prefix") + filename
    if (git("rev-list", "--parents", "-1", head) != f"{head} {base}"
            or git("diff", "--name-only", "-z", base, head) != repo_path + "\0"):
        raise ValueError("未完了の投稿とコミット履歴が一致しません。Git の状態を確認してください。")
    committed = subprocess.check_output(["git", "show", f"{head}:{repo_path}"], cwd=REPO_DIR)
    if not matches_post(committed, suffix, pending["original"]):
        raise ValueError("コミット内容と投稿が一致しないため送信を停止しました。")
    if git("rev-list", "--count", f"{upstream}..{head}") != "0":
        if upstream != base:
            raise ValueError("送信先の履歴が変わりました。投稿コミットを保持しています。Git の状態を確認してください。")
        git("push", "--no-follow-tags", remote, f"{head}:{ref}")
    journal.unlink()


def matches_post(content, suffix, original):
    if not content.endswith(suffix):
        return False
    before = content[:-len(suffix)]
    return digest(before) == original or (
        before.endswith(b"\n") and digest(before[:-1]) == original
    )
