"""Update check and staging: versions, the feed, the download, the unpack.

Qt-free and network-free on purpose - a fake opener stands in for the network,
so these run the same on Windows and Linux and never touch GitHub.
"""

import hashlib
import io
import json
import zipfile

import pytest

from app.core import update


class FakeResponse(io.BytesIO):
    """Just enough of an HTTP response for urllib's call shape."""

    def __init__(self, payload: bytes):
        super().__init__(payload)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def fake_opener(payload: bytes, calls: list | None = None):
    def opener(request, timeout=None):
        if calls is not None:
            calls.append(request)
        return FakeResponse(payload)

    return opener


def feed_payload(**overrides) -> bytes:
    payload = {
        "version": "1.0.3",
        "url": "https://example.invalid/TimeManager-windows-portable.zip",
        "sha256": "a" * 64,
        "size": 1234,
        "commit": "deadbee",
        "built": "2026-12-20T15:14:13Z",
    }
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


def test_parse_version_accepts_tag_and_plain():
    assert update.parse_version("1.0.2") == (1, 0, 2)
    assert update.parse_version("v1.2.10") == (1, 2, 10)
    assert update.parse_version("TimeManager 1.0.2 build") == (1, 0, 2)


def test_parse_version_rejects_junk():
    assert update.parse_version("") is None
    assert update.parse_version("latest") is None
    assert update.parse_version(None) is None
    assert update.parse_version(102) is None


def test_is_newer_only_for_strictly_newer():
    assert update.is_newer("1.0.3", "1.0.2") is True
    assert update.is_newer("1.1.0", "1.0.9") is True
    assert update.is_newer("1.0.2", "1.0.2") is False
    assert update.is_newer("1.0.1", "1.0.2") is False
    assert update.is_newer("nonsense", "1.0.2") is False
    assert update.is_newer("1.0.3", "nonsense") is False


def test_parse_feed_keeps_every_field():
    info = update.parse_feed(json.loads(feed_payload()))
    assert info.version == "1.0.3"
    assert info.sha256 == "a" * 64
    assert info.size == 1234
    assert info.commit == "deadbee"
    assert info.url == "https://example.invalid/TimeManager-windows-portable.zip"


def test_parse_feed_falls_back_to_the_stable_url():
    info = update.parse_feed(json.loads(feed_payload(url="")))
    assert info.url == update.ASSET_URL


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"version": "1.0.3"},
        {"version": "latest", "sha256": "a" * 64},
        {"version": "1.0.3", "sha256": "short"},
        [],
        "not an object",
    ],
)
def test_parse_feed_rejects_incomplete_payloads(payload):
    with pytest.raises(update.UpdateError):
        update.parse_feed(payload)


def test_fetch_feed_reads_the_published_shape():
    info = update.fetch_feed(opener=fake_opener(feed_payload()))
    assert info.version == "1.0.3"


def test_fetch_feed_survives_a_bom():
    payload = b"\xef\xbb\xbf" + feed_payload()
    assert update.fetch_feed(opener=fake_opener(payload)).version == "1.0.3"


def test_fetch_feed_reports_a_broken_network():
    def boom(request, timeout=None):
        raise OSError("no route to host")

    with pytest.raises(update.UpdateError):
        update.fetch_feed(opener=boom)


def test_fetch_feed_reports_non_json():
    with pytest.raises(update.UpdateError):
        update.fetch_feed(opener=fake_opener(b"<html>nope</html>"))


def test_download_verifies_and_writes(tmp_path):
    payload = b"PK\x03\x04 pretend this is a zip"
    digest = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "build.zip"
    update.download(
        "https://example.invalid/x.zip",
        target,
        digest,
        expected_size=len(payload),
        opener=fake_opener(payload),
    )
    assert target.read_bytes() == payload


def test_download_deletes_a_mismatched_file(tmp_path):
    payload = b"tampered"
    target = tmp_path / "build.zip"
    with pytest.raises(update.UpdateError):
        update.download(
            "https://example.invalid/x.zip",
            target,
            "b" * 64,
            opener=fake_opener(payload),
        )
    assert not target.exists()


def test_download_deletes_a_truncated_file(tmp_path):
    payload = b"12345"
    digest = hashlib.sha256(payload).hexdigest()
    target = tmp_path / "build.zip"
    with pytest.raises(update.UpdateError):
        update.download(
            "https://example.invalid/x.zip",
            target,
            digest,
            expected_size=99,
            opener=fake_opener(payload),
        )
    assert not target.exists()


def make_zip(path, names):
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, b"x")
    return path


def test_stage_unpacks_into_a_clean_folder(tmp_path):
    archive = make_zip(tmp_path / "build.zip", ["TimeManagerTray.exe", "_internal/base_library.zip"])
    target = tmp_path / "staging"
    target.mkdir()
    (target / "stale.txt").write_text("old")
    result = update.stage(archive, target)
    assert result == target
    assert (target / "TimeManagerTray.exe").exists()
    assert (target / "_internal" / "base_library.zip").exists()
    assert not (target / "stale.txt").exists()


def test_stage_refuses_a_path_that_escapes_the_folder(tmp_path):
    archive = make_zip(tmp_path / "evil.zip", ["../escape.exe"])
    with pytest.raises(update.UpdateError):
        update.stage(archive, tmp_path / "staging")
    assert not (tmp_path / "escape.exe").exists()


# --------------------------------------------------------------- release notes
def _feed(**extra):
    payload = {"version": "1.8.29", "sha256": "a" * 64,
               "url": "https://example.invalid/x.zip", "size": 10}
    payload.update(extra)
    return payload


def test_notes_carry_both_languages():
    info = update.parse_feed(_feed(notes={"ar": ["أول", "  تاني  "],
                                         "en": ["first thing"]}))
    assert info.notes_ar == ("أول", "تاني")
    assert info.notes_en == ("first thing",)


def test_the_older_one_list_feed_is_read_as_arabic():
    """The feed was Arabic-only before it was bilingual."""
    info = update.parse_feed(_feed(notes=["- أول\n- تاني"]))
    assert info.notes_ar == ("أول", "تاني")
    assert info.notes_en == ()


def test_notes_for_picks_the_language_and_falls_back_to_the_other():
    both = update.parse_feed(_feed(notes={"ar": ["أول"], "en": ["first"]}))
    assert both.notes_for("ar") == ("أول",)
    assert both.notes_for("ar-EG") == ("أول",)
    assert both.notes_for("en") == ("first",)
    # A release with one language written still has something to say.
    arabic_only = update.parse_feed(_feed(notes={"ar": ["أول"]}))
    assert arabic_only.notes_for("en") == ("أول",)
    english_only = update.parse_feed(_feed(notes={"en": ["first"]}))
    assert english_only.notes_for("ar") == ("first",)


def test_a_feed_without_notes_is_not_an_error():
    """Every build published before now has no notes at all."""
    for value in (None, {"unexpected": "shape"}, [1, "", "  "], 7, ""):
        info = update.parse_feed(_feed(notes=value))
        assert info.notes_ar == () and info.notes_en == (), value
    assert update.parse_feed(_feed()).notes_ar == ()
