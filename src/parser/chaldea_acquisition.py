"""Offline decoding, account selection and validation of Chaldea exports."""
import base64
import binascii
import json
import zlib
from typing import Any
from urllib.parse import unquote

from src.parser.chaldea_parser import ChaldeaParser


def _source_text(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        text = None
        decode_error = exc
    if text is not None and text.startswith(("{", "[")):
        return text
    for framing in (47, -15):
        try:
            unpacked = zlib.decompress(raw, framing)
        except zlib.error:
            continue
        return unpacked.decode("utf-8-sig").strip()
    if text is None:
        raise ValueError("导出内容无法按 UTF-8、gzip、zlib 或 raw DEFLATE 解码") from decode_error
    return text


def decode_chaldea_source(raw: bytes | str | dict | list) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not isinstance(raw, (str, bytes)):
        raise ValueError("导出内容必须为 JSON 对象、数组、文本或字节")
    text = _source_text(raw) if isinstance(raw, bytes) else raw.strip().removeprefix("\ufeff").strip()
    if "%" in text and not text.startswith(("{", "[")):
        text = unquote(text, errors="strict").strip()
    if not text.startswith(("{", "[")):
        encoded = "".join(text.split())
        try:
            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
        except binascii.Error as exc:
            raise ValueError(f"导出内容的 Base64 编码无效：{exc}") from exc
        text = _source_text(decoded)
    data = json.loads(text)
    if not isinstance(data, (dict, list)):
        raise ValueError("导出内容必须为 JSON 对象或数组")
    return data


def _is_backup(data: Any) -> bool:
    return isinstance(data, dict) and isinstance(data.get("users"), list)


def _region(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("区服必须为非空字符串")
    return value.strip().upper()


def list_chaldea_backup_users(raw: bytes | str | dict) -> list[dict[str, Any]]:
    data = decode_chaldea_source(raw)
    if not _is_backup(data):
        return []
    current = data.get("curUserKey", 0)
    result = []
    for index, user in enumerate(data["users"]):
        if not isinstance(user, dict):
            raise ValueError(f"备份账号 {index} 必须为对象")
        servants = user.get("servants", {})
        if not isinstance(servants, (dict, list)):
            raise ValueError(f"备份账号 {index} 的从者表格式无效")
        result.append(dict(index=index, name=user.get("name"), region=_region(user.get("region", "JP")),
                           is_current=index == current, servant_count=len(servants)))
    return result


def select_chaldea_backup_user(data: dict, user_index: int | None = None) -> dict:
    if user_index is None or not _is_backup(data):
        return data
    if type(user_index) is not int or not 0 <= user_index < len(data["users"]):
        raise ValueError(f"Chaldea 备份账号索引无效：{user_index!r}")
    return {**data, "curUserKey": user_index}


def _first_game(tables: dict) -> dict:
    games = tables.get("userGame", [])
    if not isinstance(games, list) or (games and not isinstance(games[0], dict)):
        raise ValueError("userGame 必须为账号记录数组")
    return games[0] if games else {}


def _table_region(tables: dict) -> str | None:
    game = _first_game(tables)
    code = str(game.get("friendCode", ""))
    if "globalUser" in tables or str(game.get("rkchannel")) == "1000" or len(code) >= 12:
        return "CN"
    if len(code) == 9 and code.isascii() and code.isdigit():
        return "JP_OR_NA"
    return None


def detect_payload_region(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    if _is_backup(payload):
        return _region(ChaldeaParser._extract_raw_payload(payload)["region"])
    cache = payload.get("cache")
    if isinstance(cache, dict) and isinstance(cache.get("replaced"), dict):
        return _table_region(cache["replaced"])
    if "region" in payload:
        return _region(payload["region"])
    return _table_region(payload)


def prepare_import_payload(raw: bytes | str | dict | list, *, target_region: str = "CN",
                           user_index: int | None = None, require_full_roster: bool = False
                           ) -> tuple[Any, dict[str, Any]]:
    data = decode_chaldea_source(raw)
    document = data if isinstance(data, dict) else {}
    if _is_backup(data):
        data = select_chaldea_backup_user(data, user_index)
        source = "chaldea_backup"
    elif isinstance(document.get("log"), dict) and "entries" in document["log"]:
        source = "har"
    elif isinstance(document.get("cache"), dict):
        source = "toplogin"
    else:
        source = "json"
    try:
        extracted = ChaldeaParser._extract_raw_payload(data)
    except (AttributeError, TypeError, KeyError) as exc:
        raise ValueError(f"{source} 导出结构无效：{exc}") from exc
    if source == "har" and extracted is data:
        raise ValueError("HAR 没有可导入的账号快照")

    fields = extracted if isinstance(extracted, dict) else {}
    detected = detect_payload_region(extracted if source == "har" else data)
    target = _region(target_region)
    compatible = ("JP", "NA") if detected == "JP_OR_NA" else (detected,)
    if detected and target not in compatible:
        raise ValueError(f"导出区服 {detected} 与目标区服 {target} 不一致")

    full = fields.get("_full_roster", source != "toplogin")
    if source in ("har", "toplogin") and require_full_roster and not full:
        raise ValueError("响应缺少完整从者表")
    tables = document["cache"].get("replaced", {}) if source == "toplogin" else fields
    if not isinstance(tables, dict):
        raise ValueError("cache.replaced 必须为对象")
    game = _first_game(tables)
    server_time = document["cache"].get("serverTime") if source == "toplogin" else fields.get("snapshot_time")
    summary = dict(source_type=source, detected_region=detected,
                   master_name=game.get("name", fields.get("name")),
                   friend_code=game.get("friendCode", fields.get("friendCode")),
                   server_time=server_time,
                   quest_records_complete=fields.get("quest_records_complete", False),
                   has_full_roster=full)
    if source == "chaldea_backup":
        summary["backup_users"] = list_chaldea_backup_users(data)
    return data, summary
