"""The keys that encrypt: given in the environment, or made once, at the first start, in a folder that lasts."""
import os
import secrets
from pathlib import Path


def key(name: str, folder: str) -> str:
    """name: the variable that holds it; folder: the one that says where to keep it. "" without either."""
    if given := os.environ.get(name, "").strip():
        return given
    if not (place := os.environ.get(folder, "").strip()):
        return ""
    file = Path(place) / "key"
    try:
        if not file.exists():
            made = file.with_name(f".{secrets.token_hex(8)}")
            made.touch(0o600)
            made.write_text(secrets.token_hex(32))
            try:
                os.link(made, file)  # whole or not at all: several programs may start together
            except FileExistsError:
                pass
            made.unlink()
        found = file.read_text().strip()
    except OSError as error:
        raise SystemExit(f"{folder}={place}: {error.strerror}. This folder must exist, and Tisserin must be able to write in it.")
    if not found:
        raise SystemExit(f"{file} is empty")
    return found
