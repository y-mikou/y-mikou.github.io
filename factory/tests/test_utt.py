import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from uttlib import peers, publishing


class PublishingTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        docs = self.root / "docs"
        docs.mkdir()
        self.feed = docs / "twtxt.txt"
        self.feed.write_text("old")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "utt test")
        self.git("config", "user.email", "utt@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("add", "docs")
        self.git("commit", "-qm", "initial")
        self.git("init", "-q", "--bare", "remote.git")
        self.git("remote", "add", "origin", str(self.root / "remote.git"))
        self.git("push", "-qu", "origin", "main")
        for change in (patch.object(publishing, "REPO_DIR", docs),
                       patch.dict(os.environ, TWTXT_FILE_NAME="twtxt.txt")):
            change.start()
            self.addCleanup(change.stop)

    def test_post_at_limit(self):
        publishing.publish(["あ" * 140])
        self.assertIn("あ" * 140, self.git("show", "origin/main:docs/twtxt.txt"))

    def test_over_limit_stops_before_git(self):
        peer = peers.Peer("alice", "alice", "https://example.test/a")
        with patch.object(publishing, "git") as git:
            for body, reply, post_hash in [
                ("あ" * 141, None, None),
                ("a" * 140, peer, None),
                ("a" * 140, None, "abc"),
            ]:
                with self.subTest(reply=reply, post_hash=post_hash):
                    with self.assertRaisesRegex(ValueError, "警告.*140字"):
                        publishing.publish([body], reply, post_hash)
            git.assert_not_called()
        self.assertEqual(self.feed.read_text(), "old")

    def test_other_staged_files_stay_local(self):
        (self.root / "draft").write_text("private")
        self.git("add", "draft")
        publishing.publish(["投稿"])
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "draft")
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "origin/main"),
                         "docs/twtxt.txt")
        self.assertIn("old\n", self.feed.read_text())

    def test_dirty_target(self):
        self.feed.write_text("draft")
        with self.assertRaisesRegex(ValueError, "未確定"):
            publishing.publish(["post"])
        self.assertEqual(self.feed.read_text(), "draft")

    def test_unpublished_commit(self):
        self.git("commit", "--allow-empty", "-qm", "private")
        with self.assertRaisesRegex(ValueError, "未送信"):
            publishing.publish(["post"])
        self.assertEqual(self.feed.read_text(), "old")

    def retry_after_failure(self, stage):
        real_git = publishing.git

        def fail(*args):
            if stage == "lost-response" and args[0] == "push":
                real_git(*args)
                raise subprocess.CalledProcessError(1, args)
            if args[0] == stage:
                raise subprocess.CalledProcessError(1, args)
            return real_git(*args)

        with patch.object(publishing, "git", fail):
            with self.assertRaises(subprocess.CalledProcessError):
                publishing.publish(["message"])
        with self.assertRaisesRegex(ValueError, "未完了"):
            publishing.publish(["different"])
        publishing.publish(["message"])
        self.assertEqual(self.git("show", "origin/main:docs/twtxt.txt").count("message"), 1)
        self.assertEqual(self.git("rev-list", "--count", "origin/main"), "2")
        self.assertFalse((self.root / ".git/utt-pending.json").exists())

    def test_commit_retry(self):
        self.retry_after_failure("commit")

    def test_push_retry(self):
        self.retry_after_failure("push")

    def test_lost_push_response(self):
        self.retry_after_failure("lost-response")

    def test_new_file(self):
        with patch.dict(os.environ, TWTXT_FILE_NAME="new.txt"):
            publishing.publish(["post"])
        self.assertIn("post", self.git("show", "origin/main:docs/new.txt"))


class PeerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "peers.tsv"
        self.path.write_text("alice\tone\thttps://example.test/a\n")
        change = patch.object(peers, "peer_file", return_value=self.path)
        change.start()
        self.addCleanup(change.stop)

    def test_duplicate_alias_and_nick(self):
        original = self.path.read_bytes()
        for alias, nick in [("alice", "two"), ("bob", "one")]:
            with patch.object(peers, "fetch_feed",
                              return_value=f"# nick = {nick}\n# url = https://example.test/b"):
                with self.assertRaises(ValueError):
                    peers.follow_peer("https://example.test/b", alias)
        self.assertEqual(self.path.read_bytes(), original)

    def test_invalid_urls(self):
        for url in ("ftp://example.test", "http:///a", "https://x:abc", "https://x\x1b"):
            with self.subTest(url=url), patch.object(peers, "fetch_feed") as fetch:
                with self.assertRaises(ValueError):
                    peers.follow_peer(url, "bob")
                fetch.assert_not_called()
                fetch.return_value = f"# nick = bob\n# url = {url}"
                with self.assertRaises(ValueError):
                    peers.follow_peer("https://example.test/b", "bob")
        self.assertEqual(len(self.path.read_text().splitlines()), 1)

    def test_follow_list_lookup(self):
        url = "https://example.test/b"
        output = io.StringIO()
        with redirect_stdout(output), patch.object(
            peers, "fetch_feed", return_value=f"# nick = two\n# url = {url}"
        ):
            peers.follow_peer(url, "bob")
            peers.list_following()
        self.assertIn(f"bob (two)\t{url}", output.getvalue())
        self.assertEqual(peers.lookup_peer("bob").url, url)
