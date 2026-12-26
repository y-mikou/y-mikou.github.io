"""Read feeds and manage the local list of followed peers."""

import fcntl
import os
import re
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

UNSAFE_FIELD = re.compile(r"[\s\x00-\x1f\x7f-\x9f]")
UNSAFE_OUTPUT = dict.fromkeys((*range(9), *range(11, 32), 127))
TIMESTAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T")


class Peer(NamedTuple):
    alias: str
    nick: str
    url: str


def valid_feed_url(url):
    if UNSAFE_FIELD.search(url) or any(char in url for char in "<>\\"):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https") and bool(parts.hostname)
                and parts.port != 0)
    except ValueError:
        return False


def peer_file():
    return Path.home() / ".config" / "utt" / "peers.tsv"


def parse_peers(text):
    for line in text.split("\n"):
        fields = line.removesuffix("\r").split("\t")
        if len(fields) == 3 and not line.lstrip().startswith("#"):
            yield Peer(*fields)


def lookup_peer(alias):
    path = peer_file()
    try:
        peers = [peer for peer in parse_peers(path.read_text(encoding="utf-8"))
                 if peer.alias == alias]
    except OSError as error:
        raise ValueError(f"相手リストを読めません: {path}") from error
    if len(peers) > 1:
        raise ValueError(f"相手リストでaliasが重複しています: {alias}")
    if not peers:
        raise ValueError(f"相手リストにaliasが見つかりません: {alias}")
    if not valid_feed_url(peers[0].url):
        raise ValueError(f"フィード URL が不正です: {alias}")
    return peers[0]


def fetch_feed(url):
    result = subprocess.run(
        ["curl", "--disable", "--fail", "--silent", "--show-error", "--location",
         "--globoff", "--proto", "=http,https", "--proto-redir", "=http,https",
         "--max-time", "30", "--", url],
        stdout=subprocess.PIPE, check=True,
    )
    return result.stdout.decode("utf-8", errors="replace")


def follow_peer(url, alias):
    if not valid_feed_url(url):
        raise ValueError("フォローするフィードの HTTP または HTTPS URL を指定してください。")
    metadata = {}
    try:
        feed = fetch_feed(url)
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"警告: フィードを取得できません: {url}") from error
    for line in feed.split("\n"):
        match = re.match(r"^#\s*([a-zA-Z]+)\s*=\s*(.*)", line)
        if match and match[2].strip():
            metadata.setdefault(match[1].lower(), match[2].strip())

    nick = metadata.get("nick", "")
    feed_url = metadata.get("url", "")
    if (not nick or UNSAFE_FIELD.search(nick) or re.search(r"[<>]", nick)
            or not valid_feed_url(feed_url)):
        raise ValueError(f"警告: 有効な nick または url がありません: {url}")
    alias = alias or nick
    if alias.startswith("#") or alias == "--" or UNSAFE_FIELD.search(alias):
        raise ValueError(f"警告: 相手リストに登録できない alias です: {alias}")

    path = peer_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8", newline="") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        existing = file.read()
        for peer in parse_peers(existing):
            if peer.nick == nick:
                raise ValueError(f"警告: 相手リストに同じ nick が登録されています: {nick}")
            if peer.alias == alias:
                raise ValueError(f"警告: 相手リストに同じ alias が登録されています: {alias}")
        prefix = "\n" if existing and not existing.endswith("\n") else ""
        file.write(f"{prefix}{alias}\t{nick}\t{feed_url}\n")
    print(f"フォローしました: {alias} ({nick})")


def list_following():
    path = peer_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as error:
        raise ValueError(f"相手リストを読めません: {path}") from error

    hyperlinks = sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb"
    count = 0
    for alias, nick, url in parse_peers(text):
        if (not alias or not nick or not valid_feed_url(url)
                or any(UNSAFE_FIELD.search(field) for field in (alias, nick))):
            continue
        label = alias if alias == nick else f"{alias} ({nick})"
        link = f"\x1b]8;;{url}\x1b\\{url}\x1b]8;;\x1b\\" if hyperlinks else url
        print(f"{label}\t{link}")
        count += 1
    if not count:
        print("フォロー先はまだ登録されていません。")


def recent_posts(peer):
    try:
        feed = fetch_feed(peer.url)
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"フィードを取得できません: {peer.nick}") from error

    return deque(
        (line.removesuffix("\r") for line in feed.split("\n")
         if "\t" in line and TIMESTAMP.match(line)),
        maxlen=5,
    )
