# Patches for the OrpheusDL core

The release build clones the latest core and puts these changes into it
(`apply.py`, called from `.github/workflows/build-release.yml`).

`core-playlist-sync.patch` makes the playlist sync more careful:

- It deletes nothing while the list a service sent looks shortened or empty.
- Otherwise it deletes a file only after its track was missing in two syncs in a row.
- One missing track no longer ends the queue when another module downloads it.

This is no full protection: a list that is only a little too short still looks
normal, and two playlists with the same name share one folder and one list.

## When the build stops here

The core is not pinned, so it can change under the patch. The build then stops
at one of two steps instead of building an app without the change:

1. **Assemble OrpheusDL tree:** the patch does not fit. The core changed in the
   same places, or it now has its own version of the change.
2. **Check the patched playlist sync:** the patch fits, but not all of its tests
   pass, because the core changed somewhere else.

To adapt it, in a fresh clone of the core:

1. `git apply --reject <this folder>/core-playlist-sync.patch`, then make the
   changes from the `.rej` files by hand.
2. `python -m pytest tests/test_playlist_sync.py`
3. `git add -u`, `git add orpheus/playlist_sync.py tests/test_playlist_sync.py`
   (not the `.rej` files), then
   `git diff --cached --full-index --output=<this folder>/core-playlist-sync.patch`
4. In `apply.py`, set `MADE_FOR` to the new core commit and `TEST_COUNT` to the
   number of tests. `tests/test_core_patch.py` changes two lines of the core to
   test the stop; adapt them if the core no longer has these lines.

If the core has its own protection by now, remove this folder, the two build
steps, `tests/test_core_patch.py` and the job `core-patch` in `tests.yml`.
