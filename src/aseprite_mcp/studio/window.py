"""The app window: the studio page in a window of its own, not a browser tab.

The window is the system web view (WebView2 on Windows, WebKit on macOS and Linux)
pointed at the same loopback page, so there is one page to maintain and the window adds
no second way in: it goes through the same token and the same routes as a browser would.

`pywebview` is part of the `studio` extra. Where it is missing, or the system has no web
view for it to use, the studio opens in the browser instead and says so.
"""

from __future__ import annotations

TITLE = "Aseprite Studio"
SIZE = (1320, 860)
MIN_SIZE = (960, 600)


def available() -> bool:
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    return True


def run(url: str) -> None:
    """Show the window and return when the person closes it. Call on the main thread."""
    import webview

    webview.create_window(
        TITLE,
        url,
        width=SIZE[0],
        height=SIZE[1],
        min_size=MIN_SIZE,
        background_color="#16171c",
        # Off by default in a web view; a conversation is something people copy from.
        text_select=True,
    )
    # Private mode keeps nothing on disk between runs: the page stores nothing itself,
    # and the launch token in the URL should not outlive the launch.
    webview.start(private_mode=True)
