"""Dedicated local storage and management for captured FGO account JSON files."""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.core.atomic_io import replace_file
from src.parser.chaldea_parser import ChaldeaParser

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        replace_file(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _detect_payload_region(raw_payload: Any, fallback: str = "CN") -> str:
    extracted = ChaldeaParser._extract_raw_payload(raw_payload)
    if isinstance(raw_payload, dict) and isinstance(raw_payload.get("region"), str):
        reg = raw_payload["region"].strip().upper()
        if reg in ("CN", "JP"):
            return reg
    if isinstance(extracted, dict):
        if isinstance(extracted.get("region"), str):
            reg = extracted["region"].strip().upper()
            if reg in ("CN", "JP"):
                return reg
        if "globalUser" in extracted:
            return "CN"
    return fallback if fallback in ("CN", "JP") else "CN"


class CaptureLibrary:
    """Manage captured account JSON snapshots with region and account metadata."""

    def __init__(self, root: Path | str):
        self.root = Path(root)

    def _validate_id(self, capture_id: str) -> str:
        if not isinstance(capture_id, str) or not _ID_RE.fullmatch(capture_id):
            raise ValueError("无效抓包文件 ID")
        return capture_id

    def _paths(self, capture_id: str) -> Tuple[Path, Path]:
        cid = self._validate_id(capture_id)
        return self.root / f"{cid}.json", self.root / f"{cid}.meta.json"

    def save_capture(
        self,
        raw_payload: Any,
        *,
        region: str = "CN",
        account_id: str = "",
        account_name: str = "",
        source_url: str = "",
        name: str = "",
    ) -> Dict[str, Any]:
        target_region = _detect_payload_region(raw_payload, fallback=region)
        parser = ChaldeaParser(region=target_region)
        if isinstance(raw_payload, (bytes, bytearray)):
            raw_text = raw_payload.decode("utf-8", errors="ignore")
            raw_obj = json.loads(raw_text)
        elif isinstance(raw_payload, str):
            raw_obj = raw_payload
        else:
            raw_obj = raw_payload
        parser.parse_data(raw_obj)
        if not parser.servants and not parser.craft_essences:
            raise ValueError("抓包数据不含有效从者或礼装记录，未保存")

        exported = parser.export_data()
        json_bytes = json.dumps(exported, ensure_ascii=False, indent=2).encode("utf-8")
        now = time.time()
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
        capture_id = f"{stamp}_{uuid.uuid4().hex[:8]}"
        json_path, meta_path = self._paths(capture_id)

        label = (name or "").strip()
        if not label:
            who = (account_name or "").strip() or "默认档案"
            region_label = "国服" if target_region == "CN" else "日服"
            label = f"{region_label}_{who}_{stamp}"

        meta: Dict[str, Any] = {
            "id": capture_id,
            "name": label[:80],
            "region": target_region,
            "account_id": (account_id or "").strip(),
            "account_name": (account_name or "").strip() or "默认档案",
            "source_url": (source_url or "")[:200],
            "captured_at": now,
            "captured_time_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "snapshot_time": parser.snapshot_time,
            "servants": len(parser.servants),
            "craft_essences": len(parser.craft_essences),
            "mystic_codes": len(parser.mystic_codes),
            "quest_records": len(parser.quest_records),
            "size_bytes": len(json_bytes),
        }
        _atomic_write_bytes(json_path, json_bytes)
        _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
        return meta

    def list_captures(
        self,
        *,
        region: Optional[str] = None,
        account_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not self.root.exists():
            return []
        rows: List[Dict[str, Any]] = []
        for meta_path in self.root.glob("*.meta.json"):
            cid = meta_path.name[:-len(".meta.json")]
            json_path = self.root / f"{cid}.json"
            if not json_path.is_file():
                continue
            try:
                meta = json.loads(meta_path.read_bytes())
            except Exception:
                continue
            if region and meta.get("region") != region:
                continue
            if account_id is not None and account_id != "__ALL__" and meta.get("account_id", "") != account_id:
                continue
            rows.append(meta)
        rows.sort(key=lambda item: float(item.get("captured_at") or 0), reverse=True)
        return rows

    def get_capture(self, capture_id: str) -> Tuple[Dict[str, Any], bytes]:
        json_path, meta_path = self._paths(capture_id)
        if not json_path.is_file() or not meta_path.is_file():
            raise FileNotFoundError("抓包文件不存在")
        meta = json.loads(meta_path.read_bytes())
        return meta, json_path.read_bytes()

    def update_capture(
        self,
        capture_id: str,
        *,
        name: Optional[str] = None,
        region: Optional[str] = None,
        account_id: Optional[str] = None,
        account_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        meta, _ = self.get_capture(capture_id)
        _, meta_path = self._paths(capture_id)
        if name is not None:
            cleaned = name.strip()
            if not 1 <= len(cleaned) <= 80:
                raise ValueError("名称长度须为 1 至 80 个字符")
            meta["name"] = cleaned
        if region is not None:
            if region not in ("CN", "JP"):
                raise ValueError("无效区服")
            meta["region"] = region
        if account_id is not None:
            meta["account_id"] = account_id.strip()
            meta["account_name"] = (account_name or "").strip() or "默认档案"
        _atomic_write_bytes(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
        return meta

    def delete_capture(self, capture_id: str) -> None:
        json_path, meta_path = self._paths(capture_id)
        if not json_path.exists() and not meta_path.exists():
            raise FileNotFoundError("抓包文件不存在")
        json_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
