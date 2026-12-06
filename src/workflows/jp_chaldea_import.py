"""Import the current JP profile in a Chaldea user-data backup."""
import argparse
import base64
import binascii
import json
import subprocess
import tempfile
import zlib
from pathlib import Path

from src.server.web_server import GlobalState


CHALDEA_BACKUPS = (
    "/sdcard/Android/data/cc.narumi.chaldea/files/user/userdata.json",
    "/sdcard/Download/userdata.json",
)


def import_backup(path, state):
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        text = ""
    if not text.startswith("{"):
        for framing in (47, -15):  # gzip/zlib, then raw DEFLATE
            try:
                text = zlib.decompress(data, framing).decode("utf-8-sig").strip()
                break
            except (zlib.error, UnicodeDecodeError):
                continue
    if not text.startswith("{"):
        try:
            text = base64.b64decode("".join(text.split()), validate=True).decode("utf-8-sig")
        except (binascii.Error, ValueError) as exc:
            raise ValueError("无法解码 Chaldea 备份或登录响应文件") from exc
    return import_response_text(text, state, allow_backup=True)


def import_response_text(text, state, *, allow_backup=False):
    if not isinstance(text, str):
        raise ValueError("登录响应正文必须是文本")
    backup = json.loads(text)
    if not isinstance(backup, dict):
        raise ValueError("文件缺少 Chaldea 用户数据或登录响应")
    if not (allow_backup and isinstance(backup.get("users"), list)):
        responses = backup.get("response")
        if not isinstance(responses, list) or not any(
            isinstance(row, dict) and row.get("nid") == "login" and str(row.get("resCode")) in ("0", "00")
            for row in responses
        ):
            raise ValueError("缺少成功的登录响应，未导入")
        cache = backup.get("cache")
        replaced = cache.get("replaced") if isinstance(cache, dict) else None
        if not isinstance(replaced, dict) or not any(isinstance(replaced.get(k), list) and replaced[k]
                                                    for k in ("userServant", "userSvt")):
            raise ValueError("登录响应缺少完整从者表，未导入")
        games = replaced.get("userGame") or []
        game = games[0] if isinstance(games, list) and games and isinstance(games[0], dict) else {}
        if ("globalUser" in replaced or str(game.get("rkchannel")) == "1000"
                or len(str(game.get("friendCode") or "")) >= 12):
            raise ValueError("响应的区服标记与日服不一致，未导入")
    profile = state.import_account(backup)
    if profile is None:
        raise ValueError("当前 Chaldea 用户没有可导入的从者或概念礼装")
    return profile


def import_from_device(adb, serial, state, remote_file=None):
    if not serial.strip():
        raise ValueError("需要明确指定 Android 设备序列号")
    if remote_file and (not remote_file.startswith(("/sdcard/Download/", "/sdcard/Documents/"))
                        or ".." in remote_file.split("/")):
        raise ValueError("请选择设备 Download 或 Documents 目录中已导出的文件")
    device = [str(adb), "-s", serial]
    check = subprocess.run([*device, "shell", "echo", "fgomaa"], capture_output=True, timeout=10)
    if check.stdout.strip() != b"fgomaa" or check.returncode:
        raise RuntimeError("指定 Android 设备的 ADB shell 不可用")
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "userdata.json"
        errors = []
        for remote in ((remote_file,) if remote_file else CHALDEA_BACKUPS):
            result = subprocess.run([*device, "pull", remote, str(local)], capture_output=True, timeout=45)
            if result.returncode == 0:
                return import_backup(local, state)
            if b"does not exist" not in result.stderr + result.stdout and b"No such file" not in result.stderr + result.stdout:
                errors.append(remote)
        if errors:
            raise RuntimeError("设备上无法读取：" + "、".join(errors))
    raise FileNotFoundError("指定 Android 设备没有找到可导入的导出文件")


import_from_mumu = import_from_device


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path)
    source.add_argument("--serial")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--remote-file", help="设备 Download 或 Documents 中已导出的响应或备份")
    args = parser.parse_args()
    if args.remote_file and not args.serial:
        parser.error("--remote-file 需要 --serial")
    state = GlobalState("JP")
    try:
        profile = import_backup(args.file, state) if args.file else import_from_device(args.adb, args.serial, state, args.remote_file)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"日服档案已导入：从者 {len(profile.servants)}，概念礼装 {len(profile.craft_essences)}，御主礼装 {len(profile.mystic_codes)}")


if __name__ == "__main__":
    main()
