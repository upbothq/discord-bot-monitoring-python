from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Optional

#: Distributions installing the `discord` module, the first one installed names the library.
#: Python 3.9 does not normalize names: discord.py is found as discord_py there.
_DISCORD_DISTRIBUTIONS = (
    ("discord.py", ("discord.py", "discord-py", "discord_py")),
    ("py-cord", ("py-cord", "py_cord")),
)


@dataclass(frozen=True)
class Library:
    """The Discord library a client comes from, and what differs between them."""

    #: Distribution name, e.g. "discord.py" or "disnake".
    name: str
    version: str

    @property
    def label(self) -> str:
        """Sent to the dashboard as `library`, e.g. "discord.py 2.7.1"."""
        return f"{self.name} {self.version}"

    @property
    def supported(self) -> bool:
        return self.name in ("discord.py", "disnake")


def _distribution_version(names: tuple[str, ...]) -> Optional[str]:
    from importlib.metadata import PackageNotFoundError, version

    for name in names:
        try:
            return version(name)
        except PackageNotFoundError:
            continue

    return None


def detect_library(client: Any) -> Library:
    """Reads the library from the module the client class comes from: `discord` or `disnake`."""
    module = (type(client).__module__ or "").split(".")[0]

    if module == "disnake":
        version = _distribution_version(("disnake",)) or getattr(
            sys.modules.get("disnake"), "__version__", "unknown"
        )

        return Library("disnake", version)

    for name, candidates in _DISCORD_DISTRIBUTIONS:
        version = _distribution_version(candidates)

        if version is not None:
            return Library(name, version)

    version = getattr(sys.modules.get(module), "__version__", "unknown")

    return Library(module or "unknown", version)
