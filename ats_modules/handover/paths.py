"""Path ownership helpers shared by staleness and selection."""
from __future__ import annotations

import fnmatch


def _norm(path):
    text = str(path).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/")


def in_owned(path, owned_paths):
    """True when path is an owned file, inside an owned folder, or matches an owned glob."""
    path = _norm(path)
    for entry in owned_paths:
        entry = _norm(entry)
        if path == entry or path.startswith(entry + "/") or fnmatch.fnmatch(path, entry):
            return True
    return False


def touches(paths, owned_paths):
    """True when any of paths is owned, or an owned file lies inside a mentioned folder."""
    for path in paths:
        if in_owned(path, owned_paths):
            return True
        folder = _norm(path) + "/"
        if any(_norm(o).startswith(folder) for o in owned_paths):
            return True
    return False
