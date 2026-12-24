"""Reading an address."""
import time

import httpx

SECONDS = 20
MAX_BYTES = 900_000  # also what a Kafka message can hold


def body(answer: httpx.Response, end: float) -> str:
    """The text of a streamed answer. ValueError when it is too long, or too slow."""
    content = b""
    for chunk in answer.iter_bytes():
        content += chunk
        if len(content) > MAX_BYTES:
            raise ValueError("answer over 900 kB")
        if time.monotonic() > end:
            raise ValueError("answer still incomplete at the time limit")
    try:
        return content.decode(answer.encoding or "utf-8", "replace").replace("\x00", "")
    except LookupError:
        return content.decode("utf-8", "replace").replace("\x00", "")


def fetch(url: str, params: dict | None = None, headers: dict | None = None, explain: bool = False) -> str:
    """explain: add what the server says when it refuses."""
    end = time.monotonic() + SECONDS
    with httpx.stream("GET", url.strip(), params=params, timeout=SECONDS, follow_redirects=True,
                      headers={"user-agent": "tisserin", **(headers or {})}) as answer:
        if not answer.is_success:
            detail = ": " + answer.read()[:400].decode("utf-8", "replace") if explain else ""
            raise ValueError(f"HTTP {answer.status_code}{detail}")
        return body(answer, end)
