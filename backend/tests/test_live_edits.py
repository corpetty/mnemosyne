"""Live lines corrected while recording (routes/live_flags.py `edits_router`,
services/live_flags.py `edit_pairs` / `correct`): the live transcript shows the correction, the
copilot reads it, and the final transcript makes the same correction where it heard the same."""

from mnemosyne import access
from mnemosyne.models.live_flag import LiveEdit
from mnemosyne.models.session import Session
from mnemosyne.services.live_flags import correct, edit_pairs
from tests.test_live_flags import (  # noqa: F401
    SourceEngine,
    _events,
    _meeting,
    _transcribe,
    seg,
    team,
)


def _edit(client, sid, heard="the nemo seen app", text="the Mnemosyne app", **extra):
    body = {"source": "mic", "start": 10.0, "end": 12.0, "heard": heard, "text": text, **extra}
    return client.put(f"/api/sessions/{sid}/live-edits", json=body)


def test_what_changed_between_heard_and_typed():
    assert edit_pairs("the nemo seen app", "the Mnemosyne app") == [
        (["nemo", "seen"], ["Mnemosyne"])
    ]
    # Only a capital: still a correction. Only punctuation: none.
    assert edit_pairs("ask waku", "ask Waku") == [(["waku"], ["Waku"])]
    assert edit_pairs("yes we can", "Yes, we can.") == [(["yes"], ["Yes,"])]
    assert edit_pairs("so yes", "so yes.") == []
    # Words only removed or only added take a word they sit next to.
    assert edit_pairs("I I think so", "I think so") == [(["I", "I"], ["I"])]
    assert edit_pairs("ship it Friday", "ship it on Friday") == [(["it"], ["it", "on"])]
    assert edit_pairs("um okay", "okay") == [(["um", "okay"], ["okay"])]
    assert edit_pairs("", "something") == []


def _ed(heard, text, start=10.0, end=12.0, source="mic"):
    return LiveEdit(id="e", source=source, start=start, end=end, heard=heard, text=text)


def test_corrections_land_on_the_same_words_nearby():
    final = [
        seg("Then the nemo seen app.", 9.5, 11.5),  # overlaps, same words: corrected
        seg("The nemo seen team", 30.0, 32.0),  # same words, too far away: kept
        seg("nemo seen", 10.0, 12.0, "Ann"),  # other source: kept
    ]
    kinds = {id(final[0]): "mic", id(final[1]): "mic", id(final[2]): "system"}
    out, made = correct(final, kinds, [_ed("the nemo seen app", "the Mnemosyne app")])
    assert made == 1
    # The final transcript's own capital and punctuation stay around the corrected words.
    assert [s.text for s in out] == ["Then the Mnemosyne app.", "The nemo seen team", "nemo seen"]
    assert out[0].words is None  # word timings no longer match


def test_a_final_transcript_that_heard_it_otherwise_is_left_alone():
    final = [seg("the Mnemosyne app", 10.0, 12.0)]
    out, made = correct(
        final, {id(final[0]): "mic"}, [_ed("the nemo seen app", "the Mnemosyne app")]
    )
    assert made == 0 and out[0].text == "the Mnemosyne app"
    # A source nobody can name (an engine that does not say) is not touched.
    out, made = correct(final, {}, [_ed("the Mnemosyne app", "the Mnemosyne apps")])
    assert made == 0
    # One file for every source ("mixed") is matched against any source's corrections.
    out, made = correct(final, {id(final[0]): "mixed"}, [_ed("Mnemosyne app", "Mnemosyne apps")])
    assert made == 1 and out[0].text == "the Mnemosyne apps"


def test_set_list_correct_again_and_take_back(client):
    sid = client.post("/api/sessions", json={"name": "m"}).json()["id"]
    assert client.get(f"/api/sessions/{sid}/live-edits").json() == []
    edit = _edit(client, sid).json()
    assert edit["heard"] == "the nemo seen app" and edit["text"] == "the Mnemosyne app"
    assert edit["part"] == 0 and edit["id"]
    # Corrected again (a window that read the corrected text sends it as heard): what was first
    # heard is kept, and so is the id.
    again = _edit(client, sid, heard="the Mnemosyne app", text="the  Mnemosyne  apps ").json()
    assert again["id"] == edit["id"] and again["heard"] == "the nemo seen app"
    assert again["text"] == "the Mnemosyne apps"
    assert len(client.get(f"/api/sessions/{sid}/live-edits").json()) == 1
    # Typed back to what was heard: the correction goes.
    assert _edit(client, sid, heard="x", text="the nemo seen app").json() is None
    assert client.get(f"/api/sessions/{sid}/live-edits").json() == []
    made = _edit(client, sid).json()
    assert client.delete(f"/api/sessions/{sid}/live-edits/{made['id']}").status_code == 200
    assert client.delete(f"/api/sessions/{sid}/live-edits/{made['id']}").status_code == 404


def test_bad_requests(client):
    sid = client.post("/api/sessions", json={"name": "m"}).json()["id"]
    assert _edit(client, sid, text="  ").status_code == 422  # dropping a line is Not said
    assert _edit(client, sid, start=5.0, end=4.0).status_code == 422
    assert _edit(client, sid, source=" ").status_code == 422
    assert _edit(client, "nope").status_code == 404


class Live:
    """Stands in for the LiveTranscriber: only `set_text`."""

    def __init__(self):
        self.calls = []

    def set_text(self, kind, start, end, text):
        self.calls.append((kind, start, end, text))
        return True


def test_the_live_transcriber_gets_the_text_and_the_windows_hear(client, ctx, fake_pipewire):
    # No live job: it would put its own transcriber in ctx.live, after (or before) this one.
    ctx.settings.live_transcription = False
    sid = client.post("/api/audio/start", json={"device_ids": [1]}).json()["session_id"]
    live = Live()
    ctx.live[sid] = live
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        edit = _edit(client, sid).json()
        while (msg := ws.receive_json())["type"] != "live_edits":
            pass
        assert msg["session_id"] == sid
    assert live.calls == [("mic", 10.0, 12.0, "the Mnemosyne app")]
    client.delete(f"/api/sessions/{sid}/live-edits/{edit['id']}")
    assert live.calls[-1] == ("mic", 10.0, 12.0, "the nemo seen app")  # as heard again
    # A line of an earlier part is not the live transcriber's.
    _edit(client, sid, part=5)
    assert len(live.calls) == 2
    ctx.live.pop(sid, None)


def test_the_final_transcript_keeps_the_corrections(client, ctx, tmp_path):
    ctx.settings.auto_summarize = False
    ctx.models._engine = SourceEngine(
        {
            "mic": [seg("We ship the nemo seen app", 9.0, 12.5), seg("on Friday", 13.0, 14.0)],
            "system": [seg("Okay", 15.0, 16.0, "Ann")],
        }
    )
    sid = _meeting(client, ctx, tmp_path)
    _edit(client, sid)
    _edit(client, sid, start=40.0, end=41.0, heard="nothing", text="Nothing")  # no final line
    assert _transcribe(client, sid)["status"] == "completed"
    texts = [s["text"] for s in client.get(f"/api/sessions/{sid}").json()["transcript"]]
    assert texts == ["We ship the Mnemosyne app", "on Friday", "Okay"]
    kept = [e for e in _events(client, sid) if e["kind"] == "live_corrections_kept"]
    assert len(kept) == 1 and kept[0]["detail"]["count"] == 1


def test_only_someone_who_can_change_the_meeting_corrects_it(team):  # noqa: F811
    client, ctx, people = team
    user = people["Ann"][0]
    reset = access.current.set(access.Principal(user.id, user.name, user.role))
    try:
        sid = ctx.repo.save(Session(name="Ann's")).id
    finally:
        access.current.reset(reset)
    ann, bob, rex = (people[n][1] for n in ("Ann", "Bob", "Rex"))
    url = f"/api/sessions/{sid}/live-edits"
    body = {"source": "mic", "start": 1, "end": 2, "heard": "a", "text": "A"}
    edit = client.put(url, json=body, headers=ann).json()
    assert client.put(url, json=body, headers=bob).status_code == 404  # cannot even see it
    assert client.get(url, headers=bob).status_code == 404
    assert client.put(url, json=body, headers=rex).status_code == 403  # reads, cannot change
    assert len(client.get(url, headers=rex).json()) == 1
    assert client.delete(f"{url}/{edit['id']}", headers=rex).status_code == 403
    assert client.delete(f"{url}/{edit['id']}", headers=ann).status_code == 200
