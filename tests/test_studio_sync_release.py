import base64
import io
import json
import zipfile

import pytest
from PIL import Image

from wf.studio import sync_routes as api
from wf.studio.server import StudioApp
from wf.studio.sync_release import member_name, sha256, wf_assets

KEY = "character/test/ui/full_shot_1440_1920_0.png"
MEMBER = member_name("medium", KEY)
QUERY = dict(logical=KEY, fromVersion="1.4.89", toVersion="1.4.90")


def png(color, size=(32, 48)):
    buffer = io.BytesIO()
    Image.new("RGBA", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def upload(raw):
    return api.PNG_PREFIX + base64.b64encode(raw).decode()


@pytest.fixture
def session(tmp_path, monkeypatch):
    root = tmp_path / "cdn"
    target = root / "download" / MEMBER
    target.parent.mkdir(parents=True)
    original = wf_assets.png_encode(png("navy"))
    target.write_bytes(original)
    (root / "info.json").write_text(json.dumps({"version": "1.4.89"}))
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({KEY: {"label": "test", "sha256": sha256(original)}}))
    monkeypatch.setenv("WF_SYNC_CDN", str(root))
    monkeypatch.setenv("WF_SYNC_CATALOG", str(catalog))
    monkeypatch.setattr(api, "OUTPUT", tmp_path / "out")
    app = StudioApp.__new__(StudioApp)
    app.routes = api.routes()

    def invoke(action, **kw):
        return app.dispatch("POST" if kw else "GET", "/api/sync-release/" + action, {}, kw)

    return invoke, target


def test_handoff(session):
    invoke, target = session
    assert json.loads(invoke("defaults").body)["items"][0]["logical"] == KEY
    assert json.loads(invoke("preview", **QUERY).body)["original"] == upload(png("navy"))
    image = png("red")
    request = dict(QUERY, image=upload(image))
    preview = json.loads(invoke("preview", **request).body)
    request.update(beforeSha256=preview["beforeSha256"], sha256=preview["sha256"])
    receipt = json.loads(invoke("build", **request).body)
    assert invoke("build", **request).status == 400
    bundle = invoke("download/1.4.90").body
    assert receipt["packageSha256"] == sha256(bundle)
    assert target.read_bytes() == wf_assets.png_encode(png("navy"))
    stored = wf_assets.png_encode(image)
    with zipfile.ZipFile(io.BytesIO(bundle)) as z:
        report = json.loads(z.read("handoff.json"))
        assert report["beforeSha256"] == sha256(target.read_bytes())
        assert all(sha256(z.read(n)) == h for n, h in report["files"].items())
        prefix = "patches/1.4.90/"
        manifest = json.loads(z.read(prefix + "patch-manifest.json"))
        assert [a["layer"] for a in manifest["archives"]] == ["common", "medium", "android", "ios"]
        for archive in manifest["archives"]:
            data = z.read(prefix + archive["relativePath"])
            assert sha256(data) == archive["sha256"] and len(data) == archive["bytes"]
            with zipfile.ZipFile(io.BytesIO(data)) as part:
                if archive["layer"] == "medium":
                    assert part.namelist() == [MEMBER]
                    assert part.read(MEMBER) == stored
                else:
                    assert not part.namelist()
        rows = [z.read(n).decode().strip().split(",") for n in z.namelist() if n.endswith(".csv")]
        assert len(rows) == 3
        for path, version, length, checksum, layer in rows:
            assert (path, version, int(length), layer) == (MEMBER, "1.4.90", len(stored), "medium")
            assert base64.b64decode(checksum + "=", altchars=b"_-").hex() == sha256(stored)


def test_reject_drift(session):
    invoke, target = session
    request = dict(QUERY, image=upload(png("red")))
    preview = json.loads(invoke("preview", **request).body)
    request.update(beforeSha256=preview["beforeSha256"], sha256=preview["sha256"])
    assert invoke("build", **dict(request, image=upload(png("blue")))).status == 400
    target.write_bytes(wf_assets.png_encode(png("purple")))
    assert invoke("build", **request).status == 400
    assert not api.OUTPUT.exists()


@pytest.mark.parametrize("changes", [
    dict(image=upload(png("navy"))), dict(image=upload(png("green", (3, 2)))),
    dict(image=upload(b"broken")), dict(logical="../unsafe.png"),
    dict(fromVersion="1.4.88"), dict(toVersion="1.4.91"), dict(toVersion="1.4.89"),
])
def test_invalid(session, changes):
    invoke, _ = session
    request = dict(QUERY, image=upload(png("red")))
    request.update(changes)
    assert invoke("preview", **request).status == 400
    assert not api.OUTPUT.exists()
