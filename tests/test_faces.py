from fastapi.testclient import TestClient

from secretary.config import AppConfig, SttConfig, TtsConfig
from secretary.faces import load_faces, save_faces, to_yaml
from secretary.persona import Expression
from secretary.server import create_app
from tests.conftest import ROOT


def make_client(tmp_path, faces_file=None):
    config = AppConfig(
        secretary_dir=tmp_path,
        state_file=tmp_path / "state.json",
        persona_file=ROOT / "personas" / "juniper.yaml",
        faces_file=faces_file or tmp_path / "avatar-faces.yaml",
        tts=TtsConfig(engine="none"),
        stt=SttConfig(engine="none"),
    )
    return TestClient(create_app(config)), config


def test_faces_round_trip_through_the_file(tmp_path):
    path = tmp_path / "faces.yaml"
    faces = {
        "happy": Expression(mix={"relaxed": 0.4, "happy": 0.2}, talk_scale=0.3),
        "sad": Expression(preset="sad", weight=0.35),
    }
    save_faces(path, faces)
    loaded = load_faces(path)
    assert loaded["happy"].faces() == {"relaxed": 0.4, "happy": 0.2}
    assert loaded["happy"].talk_scale == 0.3
    assert loaded["sad"].faces() == {"sad": 0.35}
    assert "happy: { mix: { relaxed: 0.4, happy: 0.2 }, talk_scale: 0.3 }" in to_yaml(loaded)


def test_bad_or_missing_faces_file_is_ignored(tmp_path):
    assert load_faces(tmp_path / "nope.yaml") == {}
    bad = tmp_path / "bad.yaml"
    bad.write_text("expressions:\n  happy: { mix: { grin: 0.5 } }\n", encoding="utf-8")
    assert load_faces(bad) == {}
    odd = tmp_path / "odd.yaml"
    odd.write_text("expressions:\n  smug: { preset: happy, weight: 0.2 }\n", encoding="utf-8")
    assert load_faces(odd) == {}  # unknown mood skipped


def test_saved_face_is_used_at_once_and_survives_a_restart(tmp_path):
    client, config = make_client(tmp_path)
    before = client.get("/api/faces").json()
    assert before["moods"]["happy"]["tuned"] is False
    assert "neutral" not in before["presets"]

    r = client.put("/api/faces/happy", json={"mix": {"happy": 0.7, "sad": 0}, "talk_scale": 0.25})
    assert r.status_code == 200
    assert r.json()["faces"] == {"happy": 0.7}
    assert r.json()["talk_faces"] == {"happy": 0.175}
    assert r.json()["tuned"] is True
    assert config.faces_file.exists()

    # A fresh app (a restart) picks the saved face up.
    again, _ = make_client(tmp_path)
    assert again.get("/api/faces").json()["moods"]["happy"]["faces"] == {"happy": 0.7}

    # Back to default restores the persona's face and empties the file's entry.
    r = again.delete("/api/faces/happy")
    assert r.json()["faces"] == before["moods"]["happy"]["faces"]
    assert r.json()["tuned"] is False
    assert load_faces(config.faces_file) == {}


def test_saved_face_reaches_her_next_reply(tmp_path, monkeypatch):
    import secretary.server as server

    seen = {}
    real = server.Assistant

    def spy(*args, **kwargs):
        seen["persona"] = kwargs["persona"]
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "Assistant", spy)
    client, _ = make_client(tmp_path)
    client.put("/api/faces/sad", json={"mix": {"sad": 0.2, "relaxed": 0.1}})
    assert seen["persona"].expression("sad").faces() == {"sad": 0.2, "relaxed": 0.1}


def test_bad_requests_are_refused(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.put("/api/faces/smug", json={"mix": {"happy": 0.5}}).status_code == 404
    assert client.put("/api/faces/neutral", json={"mix": {"happy": 0.5}}).status_code == 422
    assert client.put("/api/faces/happy", json={"mix": {"grin": 0.5}}).status_code == 422
    assert client.put("/api/faces/happy", json={"mix": {"happy": 1.5}}).status_code == 422


def test_preview_and_avatar_info_over_the_websocket(tmp_path):
    client, _ = make_client(tmp_path)
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "status"
        ws.send_json({"type": "avatar_info", "expressions": ["happy", "relaxed", "aa"]})
        client.post(
            "/api/faces/preview",
            json={"mix": {"relaxed": 0.6, "happy": 0.2}, "talk_scale": 0.5, "talking": True},
        )
        while (e := ws.receive_json())["type"] != "face_preview":
            pass  # live notes status, brief list
        assert e == {
            "type": "face_preview",
            "faces": {"relaxed": 0.6, "happy": 0.2},
            "talk_faces": {"relaxed": 0.3, "happy": 0.1},
            "talking": True,
        }
        client.post("/api/faces/preview/end")
        assert ws.receive_json() == {"type": "face_preview_end"}
    names = client.get("/api/faces").json()["model_expressions"]
    assert names == ["happy", "relaxed", "aa"]


def test_lip_sync_settings_preview_save_and_reload(tmp_path):
    client, config = make_client(tmp_path)
    default = {
        "strength": 1.0,
        "shapes": 1.0,
        "closed": 0.0,
        "closed_talking": 0.0,
        "closed_moods": 0.5,
    }
    assert client.get("/api/faces").json()["lip_sync"] == default
    with client.websocket_connect("/ws") as ws:
        while (e := ws.receive_json())["type"] != "lip_sync":
            pass
        assert e == {"type": "lip_sync", **default}
        client.post("/api/lip-sync/preview", json={"strength": 1.4, "shapes": 0.5})
        while (e := ws.receive_json())["type"] != "lip_sync":
            pass
        assert e["strength"] == 1.4
    assert client.put("/api/lip-sync", json={"strength": 3}).status_code == 422
    assert client.put("/api/lip-sync", json={"closed": 1.5}).status_code == 422
    saved = {"strength": 1.2, "shapes": 0.8, "closed": 0.8, "closed_talking": 0.6}
    assert client.put("/api/lip-sync", json=saved).status_code == 200
    client.put("/api/faces/sad", json={"mix": {"sad": 0.3}})  # saving a face keeps lip sync
    again, _ = make_client(tmp_path)
    assert again.get("/api/faces").json()["lip_sync"] == {**saved, "closed_moods": 0.5}
    assert (
        "lip_sync: { strength: 1.2, shapes: 0.8, closed: 0.8, closed_talking: 0.6, "
        "closed_moods: 0.5 }" in config.faces_file.read_text()
    )
