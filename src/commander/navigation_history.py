"""Per-tab history of visited local directories."""

from pathlib import Path


class NavigationHistory:
    def __init__(self, path: str):
        self._paths = [path]
        self._position = 0

    def record(self, path: str) -> None:
        if self._paths[self._position] == path:
            return
        del self._paths[self._position + 1:]
        self._paths.append(path)
        del self._paths[:-50]
        self._position = len(self._paths) - 1

    def move(self, step: int) -> str | None:
        """Return the next existing directory, skipping entries that vanished."""
        pos = self._position + step
        while 0 <= pos < len(self._paths):
            if Path(self._paths[pos]).is_dir():
                self._position = pos
                return self._paths[pos]
            pos += step
        return None
