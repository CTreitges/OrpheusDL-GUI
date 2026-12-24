"""What a service needs under Settings before the GUI can download from it.

One table for both places that check it: gui.py before a download starts, and
the Playlists tab before it queues anything -- a queued item the GUI then
refuses only ends as a failed entry.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

#: service -> (settings key under credentials.<service>, label in Settings)
REQUIRED: Dict[str, Tuple[Tuple[str, str], ...]] = {
    # Spotify downloads go through librespot: Developer app plus account name.
    "Spotify": (("username", "Username"), ("client_id", "Client ID"), ("client_secret", "Client Secret")),
}


def missing_download_settings(settings: Any, service: str) -> List[str]:
    """Labels of the settings ``service`` still needs for downloads; empty when ready."""
    credentials = (settings or {}).get("credentials") if isinstance(settings, dict) else None
    values = (credentials or {}).get(service) or {}
    return [label for key, label in REQUIRED.get(service, ()) if not str(values.get(key) or "").strip()]
