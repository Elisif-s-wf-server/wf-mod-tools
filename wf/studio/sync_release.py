"""Single unchanged-geometry portrait replacement for an offline CDN handoff."""
from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from pathlib import Path

from PIL import Image

import wf_assets
from wf.deliver.archives import MAX_ZIP, zip_bytes
from wf.deliver.changeset import member_name, sha256
from wf.view.safety import local_output

VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
PORTRAIT = re.compile(r"character/[A-Za-z0-9_-]+/ui/full_shot_1440_1920_[0-9]+\.png")


def next_version(version: str) -> str:
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("需要有效的三段资源版本号")
    prefix, last = version.rsplit(".", 1)
    result = f"{prefix}.{int(last)+1}"
    if not VERSION.fullmatch(result):
        raise ValueError("版本超出范围")
    return result


def png_size(raw: bytes) -> tuple[int, int]:
    if not raw.startswith(wf_assets.PNG_REAL) or len(raw) > 16 * 1024 * 1024:
        raise ValueError("仅接受 16 MiB 以内的 PNG 图片")
    try:
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as image:
            if image.width > 4096 or image.height > 4096 or image.is_animated:
                raise ValueError("请使用边长不超过 4096 的静态 PNG")
            image.verify()
        with Image.open(io.BytesIO(raw), formats=["PNG"]) as image:
            image.load()
            return image.size
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("PNG 数据损坏或尺寸超限") from exc


def read_base(base: Path, logical: str, from_version: str, to_version: str):
    if not isinstance(logical, str) or not PORTRAIT.fullmatch(logical):
        raise ValueError("请从目录选择已有角色立绘")
    if to_version != next_version(from_version):
        raise ValueError("仅支持从当前版本升级一个小版本")
    info = json.loads((base.parent / "info.json").read_text("utf-8-sig"))
    if not isinstance(info, dict) or info.get("version") != from_version:
        raise ValueError("资源基线版本不一致，请刷新后重试")
    member = member_name("medium", logical)
    file = base / member
    if not file.resolve().is_relative_to(base.resolve()) or not file.is_file():
        raise ValueError(f"缺少原立绘：{logical}")
    original = file.read_bytes()
    size = png_size(wf_assets.png_decode(original))
    return member, original, size


def replacement(original: bytes, new: bytes, size: tuple[int, int]) -> bytes:
    plain = wf_assets.png_decode(new)
    if png_size(plain) != size:
        raise ValueError(f"新图尺寸必须为 {size[0]} × {size[1]}")
    if plain == wf_assets.png_decode(original):
        raise ValueError("新图与原图一致，没有可打包的改动")
    return wf_assets.png_encode(plain) if original.startswith(wf_assets.PNG_FAKE) else plain


def _json(data):
    return json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")


def build_release(base: Path, old: bytes, new: bytes, logical: str,
                  from_version: str, to_version: str, out: Path) -> Path:
    """Read the original again at build time. Never mutate or deploy to the baseline."""
    member, original, size = read_base(base, logical, from_version, to_version)
    if wf_assets.png_decode(original) != wf_assets.png_decode(old):
        raise ValueError("原立绘摘要已变化，请更新基线并重新预览")
    stored = replacement(original, new, size)
    prefix = f"patches/{to_version}/"
    entries = {}
    archives = []
    for layer in ("common", "medium", "android", "ios"):
        members = {member: (stored, {})} if layer == "medium" else {}
        data = zip_bytes(members.keys(), members)
        if len(data) > MAX_ZIP:
            raise ValueError("单张立绘压缩后超过 5 MiB，请优化 PNG")
        digest = sha256(data)
        name = f"archive-{layer}-diff/pinball-{from_version}-{to_version}-1-{digest[:8]}.zip"
        entries[prefix + name] = data
        archives.append(dict(relativePath=name, layer=layer, order=1, bytes=len(data), sha256=digest))
    manifest = dict(schema=1, baseVersion=from_version, targetVersion=to_version,
                    compatibleClient="CN 1.8.1", archives=archives)
    entries[prefix + "patch-manifest.json"] = _json(manifest)
    # EntityLists uses "+" -> "_" and "/" -> "-", reversed from RFC 4648 base64url.
    checksum = base64.b64encode(bytes.fromhex(sha256(stored)), altchars=b"_-").decode().rstrip("=")
    row = f"{member},{to_version},{len(stored)},{checksum},medium\n".encode()
    for name in ("PathFile.csv", "10939-ios_medium.csv", "10939-android_medium.csv"):
        entries["index-delta/" + name] = row
    entries["服主请先读.txt"] = f"""立绘更新候选包    {from_version} → {to_version}

本包仅修改 {logical}，尺寸 {size[0]} × {size[1]}。不包含角色图标、裁剪、战斗贴图或程序安装包。
PC 和安卓使用 medium 共享资源。iOS 仅提供待验证的资源清单与空平台层，需先在隔离环境验收。

一、先核对基线
确认服端资源版本为 {from_version}，目标版本 {to_version} 未被占用。核对当前实际文件
{member}
原 SHA-256    {sha256(original)}
新 SHA-256    {sha256(stored)}
若原摘要不同，停止处理并请作者按正确基线重新打包。已发布的同号版本不可覆盖。

二、在隔离环境演练
保存旧资源、索引和版本清单的备份。按 handoff.json 核对各文件摘要。
将 patches/{to_version} 作为增量候选，依照 patch-manifest.json 验证各分包。
index-delta 中的三个 CSV 各只有一行，须按第一列路径分别替换对应旧索引的同一行，
切勿直接覆盖整表。确认每张表只变更一行，内容、长度、摘要和层均正确。
原始索引中缺行、重行或无法识别时，停止并核对服端索引格式。

三、验收与恢复
旧客户端从桌面启动器或安卓客户端进入，检查下载量、角色页新图和重启后的版本。
若有异常，在隔离环境恢复备份，核对旧图摘要和显示结果。此包不会自动部署或签名。
本地相同版本目录禁止覆盖。重复取件可使用已生成的 ZIP；需重新制作时应先核对并归档原交付。
""".encode("utf-8-sig")
    entries["handoff.json"] = _json(dict(
        baseVersion=from_version, targetVersion=to_version, logical=logical, member=member,
        beforeSha256=sha256(original), sha256=sha256(stored), bytes=len(stored),
        files={name: sha256(raw) for name, raw in entries.items()},
        notes=["仅替换同尺寸整张立绘，未修改裁剪、图标或战斗贴图。",
               "服主须核对原文件摘要和版本，按路径合并 index-delta 单行增量，切勿整表替换。",
               "PC 与安卓共用资源，iOS 待验证。仅为本地 CDN 候选包，不含 APK、IPA 或程序更新。"]))
    bundle = zip_bytes(entries.keys(), {k: (v, {}) for k, v in entries.items()})
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        if any(archive.read(k) != v for k, v in entries.items()):
            raise ValueError("打包回读校验失败")
    target = local_output(out)
    if target.is_relative_to(base.parent.resolve()):
        raise ValueError("输出不得写入资源基线目录")
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise ValueError("目标交付已存在，已阻止覆盖。请使用已有交付或更换基线。") from None
    for name, raw in entries.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)
    result = target / f"sync-{to_version}.zip"
    partial = result.with_suffix(".tmp")
    with partial.open("xb") as stream:
        stream.write(bundle)
    if partial.read_bytes() != bundle:
        raise ValueError("交付写入后回读校验失败")
    partial.rename(result)
    return result
