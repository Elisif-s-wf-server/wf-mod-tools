"""Studio HTTP endpoints for local, single-portrait resource updates."""
import base64
import json
import os
import re
from pathlib import Path

from wf.deliver.changeset import sha256
from wf.paths import REPOSITORY
from wf.view.safety import local_output
from wf_assets import png_decode
from .drafts import DraftError
from .server import Response, json_response
from .sync_release import PORTRAIT, VERSION, build_release, next_version, read_base, replacement

OUTPUT = REPOSITORY / "work" / "sync-releases"
PNG_PREFIX = "data:image/png;base64,"


def settings():
    root, catalog = os.getenv("WF_SYNC_CDN"), os.getenv("WF_SYNC_CATALOG")
    if not root or not catalog:
        raise ValueError("请先配置共享 CDN 目录及已核对的立绘目录表")
    root = Path(root)
    info = json.loads((root / "info.json").read_text("utf-8-sig"))
    docs = json.loads(Path(catalog).read_text("utf-8-sig"))
    if not isinstance(info, dict) or not isinstance(docs, dict) or not docs:
        raise ValueError("资源版本或立绘目录表无效")
    version = info.get("version")
    for key, item in docs.items():
        if not (PORTRAIT.fullmatch(key) and isinstance(item, dict)
                and isinstance(item.get("label"), str)
                and re.fullmatch("[a-f0-9]{64}", str(item.get("sha256")))):
            raise ValueError("立绘目录缺少目标、角色名或原图摘要")
    return root / "download", docs, version, next_version(version)


def defaults(query):
    try:
        _, items, version, target = settings()
    except (ValueError, OSError) as exc:
        return json_response(dict(configured=False, items=[], fromVersion="", toVersion="",
                                  message=str(exc) if isinstance(exc, ValueError) else "无法读取本地资源配置"))
    return json_response(dict(configured=True, items=[dict(logical=k, label=v["label"])
                                                     for k, v in items.items()],
                              fromVersion=version, toVersion=target))


def process(query, body, action):
    try:
        base, catalog, version, target = settings()
        logical = body.get("logical")
        if not isinstance(logical, str) or logical not in catalog:
            raise DraftError("请选择目录内的立绘")
        if (body.get("fromVersion"), body.get("toVersion")) != (version, target):
            raise DraftError("版本不一致，请刷新资源基线后重试")
        _, old, size = read_base(base, logical, version, target)
        if sha256(old) != catalog[logical]["sha256"]:
            raise DraftError(f"基线与立绘目录原图摘要不符：{logical}")
        data = dict(logical=logical, fromVersion=version, toVersion=target, beforeSha256=sha256(old),
                    width=size[0], height=size[1],
                    original=PNG_PREFIX + base64.b64encode(png_decode(old)).decode())
        image = body.get("image")
        if action == "preview" and not image:
            return json_response(data)
        if not isinstance(image, str) or not image.startswith(PNG_PREFIX):
            raise DraftError("请选择 PNG 文件")
        try:
            raw = base64.b64decode(image[len(PNG_PREFIX):], validate=True)
        except ValueError as exc:
            raise DraftError("无法解码 PNG 文件") from exc
        stored = replacement(old, raw, size)
        data.update(sha256=sha256(stored), bytes=len(stored))
        if action == "build":
            if any(body.get(k) != data[k] for k in ("beforeSha256", "sha256")):
                raise DraftError("原图或新图在预览后变化，请重新预览")
            result = build_release(base, old, raw, logical, version, target, OUTPUT / target)
            data.update(name=result.name, downloadUrl=f"/api/sync-release/download/{target}",
                        packageBytes=result.stat().st_size, packageSha256=sha256(result.read_bytes()))
        return json_response(data)
    except OSError as exc:
        raise DraftError("读写失败，请检查本地资源、输出目录和磁盘空间") from exc
    except ValueError as exc:
        raise DraftError(str(exc)) from exc


def download(query, version):
    if not VERSION.fullmatch(version):
        raise DraftError("无效资源版本")
    name = f"sync-{version}.zip"
    try:
        path = local_output(OUTPUT / version / name)
        if not path.is_relative_to(OUTPUT.resolve()):
            raise DraftError("无效交付路径")
        return Response(200, path.read_bytes(), "application/zip", cache="no-store",
                        headers=(("Content-Disposition", f'attachment; filename="{name}"'),))
    except OSError as exc:
        raise DraftError("找不到交付，请确认打包已完成") from exc


def routes():
    return [
        ("GET", re.compile(r"^/api/sync-release/defaults$"), defaults),
        ("POST", re.compile(r"^/api/sync-release/(?P<action>preview|build)$"), process),
        ("GET", re.compile(r"^/api/sync-release/download/(?P<version>[0-9.]+)$"), download),
    ]
