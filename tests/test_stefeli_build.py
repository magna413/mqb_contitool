"""The stefeli build has its own version suffix and update source."""

from contitool import __version__, updates
from contitool.updates import CHANNEL_CANDIDATE, default_channel, newer_release, version_key


def test_stefeli_versions_sort_between_upstream_versions() -> None:
    order = ["2.3.0-rc59", "2.3.0-rc59+stefeli.1", "2.3.0-rc59+stefeli.2", "2.3.0-rc59+stefeli.10",
             "2.3.0-rc60", "2.3.0-rc60+stefeli.1", "2.3.0", "2.3.0+stefeli.1", "2.3.1"]
    keys = [version_key(v) for v in order]
    assert all(keys) and keys == sorted(set(keys))


def test_this_build_is_marked_and_asks_our_fork() -> None:
    assert "+stefeli." in __version__ and version_key(__version__)
    for url in (updates.RELEASES_API, updates.RELEASES_LIST_API, updates.RELEASES_PAGE, updates.RELEASES_ALL_PAGE):
        assert "/magna413/mqb_contitool/" in url


def test_the_next_stefeli_build_is_offered() -> None:
    release = {"tag_name": "v2.3.0-rc59+stefeli.2", "prerelease": True, "assets": []}
    assert default_channel("2.3.0-rc59+stefeli.1") == CHANNEL_CANDIDATE
    found = newer_release([release], "2.3.0-rc59+stefeli.1", "win32", channel=CHANNEL_CANDIDATE)
    assert found is not None and found.version == "2.3.0-rc59+stefeli.2"
    assert newer_release([release], "2.3.0-rc59+stefeli.2", "win32", channel=CHANNEL_CANDIDATE) is None
