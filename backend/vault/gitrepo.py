"""Git-история vault через dulwich.

dulwich — чистый Python: бинарника ``git`` в контейнере хостинга может не
быть, и внешний процесс на каждое сохранение обходился бы дороже. Формат
репозитория обычный, так что ``git log`` / ``git clone`` с ним работают.

Все функции синхронные — сервис вызывает их через ``asyncio.to_thread``.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import BinaryIO

from dulwich.object_store import commit_tree_changes, tree_lookup_path
from dulwich.objects import Tree
from dulwich.repo import Repo

COMMIT_EMAIL = "vault@localhost"


def lock_root(root: Path) -> BinaryIO:
    root.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    lock_path = root / ".vault.lock"
    if lock_path.is_symlink():
        raise OSError("Vault lock file must be a regular file")
    handle = os.fdopen(os.open(lock_path, flags, 0o600), "r+b")
    try:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("Vault lock file must be a regular file")
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise
    return handle


def _worktree(repo: Repo):
    # dulwich 1.x вынес stage/commit в WorkTree; в 0.2x они были методами Repo.
    return repo.get_worktree() if hasattr(repo, "get_worktree") else repo


def ensure_repo(root: Path) -> None:
    """Создаёт каталог и git-репозиторий, если их ещё нет. Идемпотентно."""
    root.mkdir(parents=True, exist_ok=True)
    git_dir = root / ".git"
    if git_dir.is_symlink() or (git_dir.exists() and not git_dir.is_dir()):
        raise OSError("Vault requires a local .git directory")
    if not git_dir.exists():
        Repo.init(str(root)).close()


def commit_paths(root: Path, rel_paths: list[str], message: str, author: str) -> str | None:
    """Коммитит перечисленные пути (включая удалённые). Возвращает sha или
    None, если изменений нет.

    В индекс попадают только названные пути: чужие незакоммиченные правки на
    диске (внешний редактор, синхронизация) в коммит автора не подмешиваются.
    """
    repo = Repo(str(root))
    try:
        worktree = _worktree(repo)
        paths = [name.encode("utf-8") for name in rel_paths]
        original_index = repo.open_index()
        try:
            head_tree = repo[repo.head()].tree
        except KeyError:
            head_tree = None
        worktree.stage(rel_paths)
        try:
            staged = repo.open_index()
            changes = []
            for path in paths:
                if path in staged:
                    changes.append((path, staged.get_mode(path), staged.get_sha1(path)))
                elif head_tree is not None:
                    try:
                        tree_lookup_path(repo.object_store.__getitem__, head_tree, path)
                    except KeyError:
                        continue
                    changes.append((path, None, None))
            tree_id = commit_tree_changes(repo.object_store, head_tree or Tree(), changes)
            if head_tree == tree_id:
                return None

            identity = f"{author} <{COMMIT_EMAIL}>".encode("utf-8")
            commit = getattr(worktree, "commit", None) or repo.do_commit
            sha = commit(message=message.encode("utf-8"), author=identity, committer=identity, tree=tree_id)
            return sha.decode("ascii") if isinstance(sha, bytes) else str(sha)
        except Exception:
            original_index.write()
            raise
    finally:
        repo.close()


def head_commit(root: Path) -> str | None:
    repo = Repo(str(root))
    try:
        return repo.head().decode("ascii")
    except KeyError:
        return None
    finally:
        repo.close()


def log(root: Path, limit: int = 20) -> list[dict[str, str]]:
    """Последние коммиты: sha, автор, сообщение, время (unix)."""
    repo = Repo(str(root))
    try:
        try:
            head = repo.head()
        except KeyError:
            return []
        out: list[dict[str, str]] = []
        for entry in repo.get_walker(include=[head], max_entries=limit):
            commit = entry.commit
            author = commit.author.decode("utf-8", "replace")
            out.append(
                {
                    "sha": commit.id.decode("ascii"),
                    "author": author.split(" <", 1)[0],
                    "message": commit.message.decode("utf-8", "replace").strip(),
                    "time": str(commit.commit_time),
                }
            )
        return out
    finally:
        repo.close()
