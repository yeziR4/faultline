"""Read a repository as of a commit straight from git objects: no checkout, no files on disk."""
from __future__ import annotations

import subprocess


class Repo:
    def __init__(self, gitdir: str) -> None:
        self.gitdir = gitdir
        self._cat = subprocess.Popen(["git", "-C", gitdir, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._blobs: dict[str, str | None] = {}

    def tree(self, commit: str) -> list[tuple[str, str]]:
        """(path, blob sha) of every Python file at a commit, sorted by path."""
        out = subprocess.run(["git", "-C", self.gitdir, "ls-tree", "-r", "-z", commit], capture_output=True, check=True).stdout
        files = []
        for entry in out.decode("utf-8", "replace").split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            mode, kind, sha = meta.split(" ")
            if kind == "blob" and mode != "120000" and path.endswith(".py"):
                files.append((path, sha))
        return sorted(files)

    def text(self, sha: str) -> str | None:
        """A blob as text with LF line endings, or None when it is not UTF-8, is binary, or is over 1 MiB."""
        if sha in self._blobs:
            return self._blobs[sha]
        assert self._cat.stdin and self._cat.stdout
        self._cat.stdin.write(sha.encode() + b"\n")
        self._cat.stdin.flush()
        header = self._cat.stdout.readline().split()
        size = int(header[2])
        data = self._cat.stdout.read(size)
        self._cat.stdout.read(1)
        text: str | None
        if size > 2**20 or b"\x00" in data:
            text = None
        else:
            try:
                text = data.decode("utf-8").replace("\r\n", "\n").lstrip("﻿")
            except UnicodeDecodeError:
                text = None
        self._blobs[sha] = text
        return text

    def close(self) -> None:
        if self._cat.stdin:
            self._cat.stdin.close()
        self._cat.wait()
