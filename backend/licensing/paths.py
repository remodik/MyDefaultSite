"""Canonical paths for uploaded Python files and ZIP members."""

from pathlib import PurePosixPath


def normalize_project_path(value: str) -> str:
    if "\\" in value or ":" in value or any(ord(char) < 32 for char in value):
        raise ValueError("relative_path must use POSIX separators and contain no drive prefix")

    path = PurePosixPath(value.strip())
    if path.is_absolute() or ".." in path.parts or any(part.endswith((" ", ".")) for part in path.parts):
        raise ValueError("relative_path must stay within the project")
    cleaned = path.as_posix()
    if not cleaned.endswith(".py"):
        raise ValueError("relative_path must be a .py file")
    return cleaned
