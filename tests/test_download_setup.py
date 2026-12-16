"""A Spotify playlist cannot be queued while Spotify downloads are not set up.

Without Username, Client ID and Client Secret under Settings > Spotify the GUI
refuses every Spotify download. Queued anyway, the item showed a warning box
per attempt and ended as a failed entry. Now queueing is refused up front with
the missing fields, the Playlists tab offers a button to those settings, and
nothing lands in the queue.
"""

from __future__ import annotations

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from hires.controllers import UiDispatcher  # noqa: E402
from hires.download_setup import missing_download_settings  # noqa: E402
from hires.models import HiresError, PlaylistRef, SetupRequiredError, TrackRef  # noqa: E402
from hires.playlists_controller import PlaylistsController  # noqa: E402
from hires.queue_store import QueueStore  # noqa: E402
from test_playlists_tab import FakeService  # noqa: E402

FULL = {"credentials": {"Spotify": {"username": "me", "client_id": "cid", "client_secret": "secret"}}}
PLAYLIST = PlaylistRef(id="sp1", name="Road", platform="Spotify",
                       url="https://open.spotify.com/playlist/sp1")


def make(tmp_path, settings):
    queue = QueueStore(str(tmp_path / "queue.json"))
    services = {name: FakeService(name) for name in ("Spotify", "YouTube")}
    controller = PlaylistsController(
        {name: (lambda s=s: s) for name, s in services.items()},
        queue,
        dispatch=UiDispatcher(None),
        output_provider=lambda: str(tmp_path),
        download_setup=lambda service: missing_download_settings(settings, service),
    )
    return controller, queue


class TestMissingDownloadSettings:
    def test_nothing_missing_when_spotify_is_set_up(self):
        assert missing_download_settings(FULL, "Spotify") == []

    def test_names_every_missing_spotify_field(self):
        settings = {"credentials": {"Spotify": {"client_id": "cid", "client_secret": "  "}}}
        assert missing_download_settings(settings, "Spotify") == ["Username", "Client Secret"]

    @pytest.mark.parametrize("settings", [None, {}, {"credentials": None}, {"credentials": {"Spotify": None}}])
    def test_no_settings_at_all_means_all_missing(self, settings):
        assert missing_download_settings(settings, "Spotify") == ["Username", "Client ID", "Client Secret"]

    def test_other_services_need_nothing_here(self):
        assert missing_download_settings({}, "YouTube") == []


class TestQueueingWithoutSpotifySetup:
    def test_a_spotify_playlist_is_refused_and_not_queued(self, tmp_path):
        controller, queue = make(tmp_path, {"credentials": {}})

        with pytest.raises(SetupRequiredError) as excinfo:
            controller.enqueue_playlist("Spotify", PLAYLIST)

        assert queue.list() == [], "no item, so no failed entry later"
        assert excinfo.value.service == "Spotify"
        assert excinfo.value.missing == ["Username", "Client ID", "Client Secret"]
        assert "Settings" in str(excinfo.value)
        assert isinstance(excinfo.value, HiresError)

    def test_several_playlists_and_picked_tracks_are_refused_too(self, tmp_path):
        controller, queue = make(tmp_path, {"credentials": {}})
        track = TrackRef(id="t1", title="Song", artists=["A"], url="https://open.spotify.com/track/t1",
                         platform="Spotify")

        with pytest.raises(SetupRequiredError):
            controller.enqueue_many("Spotify", [PLAYLIST])
        with pytest.raises(SetupRequiredError):
            controller.enqueue_tracks("Spotify", PLAYLIST, [track])
        assert queue.list() == []

    def test_a_spotify_playlist_is_queued_once_set_up(self, tmp_path):
        controller, queue = make(tmp_path, FULL)

        controller.enqueue_playlist("Spotify", PLAYLIST)

        assert [item.url for item in queue.list()] == [PLAYLIST.url]

    def test_other_services_do_not_need_the_spotify_settings(self, tmp_path):
        controller, queue = make(tmp_path, {"credentials": {}})
        controller.enqueue_playlist("YouTube", PlaylistRef(id="PLx", name="Set",
                                                           url="https://www.youtube.com/playlist?list=PLx"))
        assert len(queue.list()) == 1


def test_the_gui_wiring_reads_the_settings_live():
    """integration.make_download_setup sees settings the user saves after start."""
    from hires.integration import make_download_setup
    from test_integration import FakeGui

    gui = FakeGui()
    check = make_download_setup(gui)
    assert check("Spotify") == ["Username"]  # FakeGui has client id and secret only

    gui.current_settings["credentials"]["Spotify"]["username"] = "me"
    assert check("Spotify") == []


# -- The Playlists tab: warning with a button to the settings ---------------------

from test_playlists_tab import assemble, window  # noqa: E402,F401  (fixture)


def test_playlists_tab_offers_the_settings_instead_of_queueing(window, tmp_path):  # noqa: F811
    """FakeGui has the Spotify client id and secret, but no username."""
    _view, result = assemble(window, tmp_path)
    tab, queue = result["tabs"]["playlists"], result["queue"]
    assert tab.open_settings is not None, "setup_tabs passes the Settings opener on"
    opened = []
    tab.open_settings = opened.append
    fake = FakeService("Spotify")
    tab.controller.providers["Spotify"] = lambda: fake
    tab.set_service("Spotify")
    tab.list.set_playlists([PLAYLIST])
    tab.list.selected = PLAYLIST

    tab.enqueue_selected()
    window.update()

    assert queue.list() == [], "nothing queued, so no failed entry"
    assert "Username" in tab.status_label.cget("text")
    assert tab.settings_button.winfo_manager() == "pack", "the button to the settings is shown"
    assert "Spotify" in tab.settings_button.cget("text")

    tab.settings_button.invoke()
    window.update()

    assert opened == ["Spotify"]
    assert tab.settings_button.winfo_manager() == ""


def test_switching_service_hides_the_settings_button(window, tmp_path):  # noqa: F811
    _view, result = assemble(window, tmp_path)
    tab = result["tabs"]["playlists"]
    fake = FakeService("Spotify")
    tab.controller.providers["Spotify"] = lambda: fake
    tab.set_service("Spotify")
    tab.list.set_playlists([PLAYLIST])
    tab.list.selected = PLAYLIST
    tab.enqueue_selected()
    window.update()
    assert tab.settings_button.winfo_manager() == "pack"

    tab.set_service("TIDAL")
    window.update()

    assert tab.settings_button.winfo_manager() == "", "a warning for Spotify must not stay under TIDAL"
