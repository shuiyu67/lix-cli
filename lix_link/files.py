"""Lix Link 附件与回传文件打包/安全落盘。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import mimetypes
import os
import re
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

MB = 1024 * 1024
_RETURN_TAG_RE = re.compile(r"<lix_link_return>\s*(.*?)\s*</lix_link_return>", re.S)


class FileError(Exception):
    def __init__(self, code: str, message: str = ""):
        self.code = code
        self.message = message or code
        super().__init__(f"{self.code}: {self.message}")


def sanitize_filename(name: Any) -> str:
    """严格校验 manifest 文件名：必须是纯文件名，拒绝任何路径穿越。"""
    if not isinstance(name, str) or not name or not name.strip():
        raise FileError("INVALID_FILENAME", f"文件名非法: {name!r}")
    if len(name) > 200:
        raise FileError("INVALID_FILENAME", "文件名超过 200 字符")
    if name in (".", "..") or ".." in name:
        raise FileError("INVALID_FILENAME", f"文件名含 '..' 或点目录: {name!r}")
    if "/" in name or "\\" in name or "\x00" in name:
        raise FileError("INVALID_FILENAME", f"文件名含路径分隔符: {name!r}")
    if os.path.basename(name) != name:
        raise FileError("INVALID_FILENAME", f"非纯文件名: {name!r}")
    if name.lower().endswith(".part"):
        raise FileError("INVALID_FILENAME", f"文件名后缀 .part 保留: {name!r}")
    if any(ord(c) < 32 for c in name):
        raise FileError("INVALID_FILENAME", "文件名含控制字符")
    return name


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mime_for(name: str) -> str:
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def _is_symlink(path: str) -> bool:
    return os.path.islink(path) or Path(path).is_symlink()


def build_file_manifest(path: str, max_file_mb: float = 16, name: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(path, str) or not path.strip():
        raise FileError("INVALID_FILENAME", "文件路径必须为非空字符串")
    p = os.path.abspath(os.path.expanduser(path))
    if not os.path.exists(p):
        raise FileError("INVALID_FILENAME", f"附件不存在: {path}")
    if os.path.isdir(p):
        raise FileError("INVALID_FILENAME", f"拒绝目录附件: {path}")
    if _is_symlink(p):
        raise FileError("INVALID_FILENAME", f"拒绝符号链接附件: {path}")
    fname = sanitize_filename(name if name is not None else os.path.basename(p))
    size = os.path.getsize(p)
    if size > int(max_file_mb * MB):
        raise FileError("FILE_TOO_LARGE", f"文件 {fname} ({size}B) 超过单文件上限 {max_file_mb}MB")
    with open(p, "rb") as f:
        data = f.read()
    return {
        "file_id": uuid.uuid4().hex[:16],
        "name": fname,
        "size": len(data),
        "sha256": sha256_bytes(data),
        "mime": mime_for(fname),
        "content_b64": base64.b64encode(data).decode("ascii"),
    }


def _dedupe_name(name: str, used: set) -> str:
    if name not in used:
        used.add(name)
        return name
    stem, ext = os.path.splitext(name)
    i = 1
    while True:
        cand = f"{stem}_{i}{ext}"
        if cand not in used:
            used.add(cand)
            return cand
        i += 1


def _verify_manifest_dict(item: Dict[str, Any], max_file_mb: float) -> Dict[str, Any]:
    if not isinstance(item, dict):
        raise FileError("INVALID_MESSAGE", "文件 manifest 必须是对象")
    fname = sanitize_filename(item.get("name"))
    size = item.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise FileError("INVALID_MESSAGE", f"文件 {fname} size 非法")
    if size > int(max_file_mb * MB):
        raise FileError("FILE_TOO_LARGE", f"文件 {fname} 超过单文件上限 {max_file_mb}MB")
    b64 = item.get("content_b64")
    if not isinstance(b64, str):
        raise FileError("FILE_HASH_MISMATCH", f"文件 {fname} 缺少 content_b64")
    try:
        data = base64.b64decode(b64.encode("ascii"), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise FileError("FILE_HASH_MISMATCH", f"文件 {fname} base64 解码失败: {exc}") from exc
    if len(data) != size:
        raise FileError("FILE_HASH_MISMATCH", f"文件 {fname} 大小不符: {len(data)} != {size}")
    digest = sha256_bytes(data)
    if not isinstance(item.get("sha256"), str) or digest.lower() != item["sha256"].lower():
        raise FileError("FILE_HASH_MISMATCH", f"文件 {fname} sha256 不符")
    return {
        "file_id": str(item.get("file_id") or uuid.uuid4().hex[:16]),
        "name": fname,
        "size": size,
        "sha256": digest,
        "mime": str(item.get("mime") or mime_for(fname)),
        "content_b64": b64,
    }


def pack_files(files: Optional[Iterable[Any]], max_file_mb: float = 16,
               max_total_files_mb: float = 48) -> List[Dict[str, Any]]:
    """把本地路径列表（或已构造 manifest dict）打包为 manifest 列表并校验总量。"""
    if files is None:
        return []
    if not isinstance(files, (list, tuple)):
        raise FileError("INVALID_MESSAGE", "files 参数必须是列表")
    out: List[Dict[str, Any]] = []
    used: set = set()
    total = 0
    for item in files:
        if isinstance(item, str):
            m = build_file_manifest(item, max_file_mb=max_file_mb)
        elif isinstance(item, dict):
            m = _verify_manifest_dict(item, max_file_mb)
        else:
            raise FileError("INVALID_FILENAME", f"非法 files 元素: {type(item).__name__}")
        m["name"] = _dedupe_name(m["name"], used)
        total += m["size"]
        if total > int(max_total_files_mb * MB):
            raise FileError("FILE_TOO_LARGE", f"附件总大小超过 {max_total_files_mb}MB 上限")
        out.append(m)
    return out


def write_manifest_files(manifests: Optional[List[Dict[str, Any]]], dest_dir: str,
                         max_file_mb: float = 16, max_total_files_mb: float = 48) -> List[str]:
    """校验 sha256/size/路径安全后，先写 .part 再原子 rename 到目标目录。返回绝对路径列表。"""
    if not manifests:
        return []
    if not isinstance(manifests, list):
        raise FileError("INVALID_MESSAGE", "files manifest 必须是列表")
    # 先全部解码校验，避免半途写入半成品
    decoded: List[tuple] = []
    used: set = set()
    total = 0
    for item in manifests:
        m = _verify_manifest_dict(item, max_file_mb)
        m["name"] = _dedupe_name(m["name"], used)
        total += m["size"]
        if total > int(max_total_files_mb * MB):
            raise FileError("FILE_TOO_LARGE", f"附件总大小超过 {max_total_files_mb}MB")
        decoded.append((m["name"], base64.b64decode(m["content_b64"].encode("ascii"))))

    dest = os.path.abspath(dest_dir)
    os.makedirs(dest, exist_ok=True)
    saved: List[str] = []
    for name, data in decoded:
        final_path = os.path.abspath(os.path.join(dest, name))
        if os.path.commonpath([dest, final_path]) != dest:
            raise FileError("INVALID_FILENAME", f"路径逃逸: {name}")
        part_path = os.path.join(dest, f".{name}.{uuid.uuid4().hex}.part")
        with open(part_path, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            if _is_symlink(final_path):
                os.unlink(final_path)
            os.replace(part_path, final_path)
        finally:
            if os.path.exists(part_path):
                try:
                    os.unlink(part_path)
                except OSError:
                    pass
        saved.append(os.path.abspath(final_path))
    return saved


def extract_return_tag_paths(output_text: Optional[str]) -> List[str]:
    paths: List[str] = []
    if not isinstance(output_text, str) or not output_text:
        return paths
    for match in _RETURN_TAG_RE.finditer(output_text):
        raw = match.group(1).strip()
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                for p in arr:
                    if isinstance(p, str) and p.strip():
                        paths.append(p.strip())
        except json.JSONDecodeError as exc:
            logger.warning("lix_link_return 标签 JSON 解析失败: %s", exc)
    return paths


def collect_return_file_paths(outbox_dir: str, output_text: str = "",
                              max_file_mb: float = 16) -> List[str]:
    """收集 outbox 常规文件 + <lix_link_return> 标记文件（去重、过滤超限/目录/链接）。"""
    paths: List[str] = []
    seen_real: set = set()
    max_bytes = int(max_file_mb * MB)

    candidates: List[str] = []
    if os.path.isdir(outbox_dir):
        for entry in sorted(os.listdir(outbox_dir)):
            candidates.append(os.path.join(outbox_dir, entry))
    candidates.extend(extract_return_tag_paths(output_text))

    for p in candidates:
        try:
            ap = os.path.abspath(os.path.expanduser(p))
            if not os.path.exists(ap) or os.path.isdir(ap) or _is_symlink(ap):
                continue
            if ap.endswith(".part") or os.path.basename(ap).startswith("."):
                continue
            size = os.path.getsize(ap)
            if size > max_bytes:
                logger.warning("回传文件超限跳过: %s (%s bytes)", ap, size)
                continue
            real = os.path.realpath(ap)
            if real in seen_real:
                continue
            seen_real.add(real)
            paths.append(ap)
        except OSError as exc:
            logger.warning("收集回传文件异常 %s: %s", p, exc)
    return paths


def collect_return_files(outbox_dir: str, output_text: str = "",
                         return_max_file_mb: float = 16,
                         max_total_files_mb: float = 48) -> List[Dict[str, Any]]:
    paths = collect_return_file_paths(outbox_dir, output_text, max_file_mb=return_max_file_mb)
    return pack_files(paths, max_file_mb=return_max_file_mb, max_total_files_mb=max_total_files_mb)
