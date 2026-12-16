"""HIRES.md names the Spotify redirect URI the app really listens on.

The code moved from ``:8888/callback`` to ``:4381/login`` (the URI the
settings panel offers); the docs kept the old one, so anyone following them
registered a URI that never works. This keeps docs and code in step.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hires.spotify_source import DEFAULT_REDIRECT_URI  # noqa: E402

HIRES_MD = os.path.join(ROOT, "HIRES.md")


def _docs():
    with open(HIRES_MD, encoding="utf-8") as handle:
        return handle.read()


def test_hires_md_names_the_redirect_uri_the_app_uses():
    assert DEFAULT_REDIRECT_URI in _docs()


def test_hires_md_no_longer_mentions_the_old_port():
    assert ":8888/callback" not in _docs()
