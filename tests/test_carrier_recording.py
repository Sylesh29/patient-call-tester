"""SignalWire recording fetch against a mocked Recordings API (shape from
https://signalwire.com/docs/apis/rest/recordings/list-call-recordings)."""

import json

import httpx
import pytest

from patient_bot import recording

ANSWERED = "2026-10-20T15:00:05+00:00"
RealClient = httpx.Client  # captured before any test patches httpx.Client


def rec(rid, created, status="finished", stereo=True):
    return {"id": rid, "created_at": created, "status": status, "stereo": stereo, "duration_in_seconds": 130,
            "price": 0.004, "url": f"/api/relay/rest/recordings/{rid}"}


def api(pages, audio=b"ID3audio", seen=None):
    """pages: list of lists of recordings; served with links.next chaining."""
    def handler(request: httpx.Request):
        if seen is not None:
            seen.append((request.url.path, request.headers.get("authorization", "")))
        path = request.url.path
        if path.endswith(".mp3"):
            return httpx.Response(200, content=audio)
        page = int(request.url.params.get("page", "0"))
        body = {"data": pages[page], "links": {"self": path}}
        if page + 1 < len(pages):
            body["links"]["next"] = f"/api/relay/rest/recordings?page={page + 1}"
        return httpx.Response(200, json=body)
    return RealClient(base_url="https://test.signalwire.com", auth=("proj", "tok"), transport=httpx.MockTransport(handler))


def test_pick_closest_recording_in_window_preferring_stereo():
    recs = [
        rec("old", "2026-10-20T14:50:00Z"),              # an earlier call: outside the window
        rec("mono", "2026-10-20T15:00:06Z", stereo=False),
        rec("ours", "2026-10-20T15:00:07Z"),
    ]
    assert recording.pick_recording(recs, ANSWERED)["id"] == "ours"
    assert recording.pick_recording([recs[0]], ANSWERED) is None


def test_real_signalwire_date_format():
    # format observed on the first real call (RFC 2822, not ISO 8601)
    recs = [rec("real", "Mon, 20 Oct 2026 15:00:06 +0000"), rec("old", "Mon, 20 Oct 2026 14:00:00 +0000")]
    assert recording.pick_recording(recs, ANSWERED)["id"] == "real"


def test_list_follows_pagination():
    with api([[rec("a", "2026-10-20T15:10:00Z")], [rec("b", "2026-10-20T15:00:06Z")]]) as http:
        assert [r["id"] for r in recording.list_recordings(http)] == ["a", "b"]


def test_wait_returns_finished_and_raises_on_no_input():
    with api([[rec("ours", "2026-10-20T15:00:06Z")]]) as http:
        assert recording.wait_for_recording(http, ANSWERED, timeout=0)["id"] == "ours"
    with api([[rec("ours", "2026-10-20T15:00:06Z", status="no_input")]]) as http:
        with pytest.raises(RuntimeError, match="no audio"):
            recording.wait_for_recording(http, ANSWERED, timeout=0)
    with api([[rec("ours", "2026-10-20T15:00:06Z", status="recording")]]) as http:
        with pytest.raises(TimeoutError, match="recording"):
            recording.wait_for_recording(http, ANSWERED, timeout=0)


def test_fetch_downloads_mp3_with_auth(tmp_path, monkeypatch):
    seen = []

    def fake_client(**kw):
        assert kw["base_url"] == "https://test.signalwire.com" and kw["auth"] == ("proj", "tok")
        return api([[rec("ours", "2026-10-20T15:00:06Z")]], seen=seen)

    monkeypatch.setattr(recording.httpx, "Client", fake_client)
    info = recording.fetch_carrier_recording({"answered_at": ANSWERED}, tmp_path, space="test.signalwire.com",
                                             project_id="proj", token="tok")

    assert (tmp_path / "recording.mp3").read_bytes() == b"ID3audio"
    assert info == {"source": "signalwire", "file": "recording.mp3", "channels": 2, "recording_id": "ours",
                    "recording_start_utc": "2026-10-20T15:00:06Z", "recording_duration_s": 130, "price_usd": 0.004}
    assert seen[-1][0] == "/api/relay/rest/recordings/ours.mp3"
    assert all(auth.startswith("Basic ") for _, auth in seen)


def test_mono_recording_reports_one_channel(tmp_path):
    with api([[rec("m", "2026-10-20T15:00:06Z", stereo=False)]]) as http:
        r = recording.wait_for_recording(http, ANSWERED, timeout=0)
        assert recording.download_mp3(http, r, tmp_path / "r.mp3") == 1
    json.dumps(r)  # plain JSON-able dict


def test_call_numbers_continue_after_failed_dials(tmp_path, monkeypatch):
    from patient_bot import config, run

    monkeypatch.setattr(config, "CALLS_DIR", tmp_path)
    (tmp_path / "23_stress_real_person_unclear").mkdir()
    (tmp_path / "failed_dials" / "28_refill_wrong_pharmacy").mkdir(parents=True)
    assert run.next_call_dir("office_hours").name == "29_office_hours"
