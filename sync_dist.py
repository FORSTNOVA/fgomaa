"""
FGO MAA Fast Distribution Synchronizer - 快速软件发布包同步器
将工作区内的最新源码 (src)、前端资产 (web)、策略配置 (config)、数据字典 (data)
与战斗模拟运行时 (runtime)
毫秒级热同步到 dist/FGO-MAA/ 发布目录，确保软件无需等待耗时编译即可即时生效最新逻辑。
"""

import sys
import shutil
from pathlib import Path

root_dir = Path(__file__).resolve().parent
dist_app_dir = root_dir / "dist" / "FGO-MAA"
release_app_dir = root_dir / "FGO-MAA-Release"


def _sync_target(target_dir: Path, verbose: bool = True, include_exe_from: Path | None = None):
    if not target_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)

    internal_dir = target_dir / "_internal"
    if include_exe_from is not None and include_exe_from.exists():
        exe_src = include_exe_from / "FGO-MAA.exe"
        exe_dst = target_dir / "FGO-MAA.exe"
        if exe_src.exists():
            try:
                if not exe_dst.exists() or exe_src.stat().st_size != exe_dst.stat().st_size or int(exe_src.stat().st_mtime) != int(exe_dst.stat().st_mtime):
                    shutil.copy2(exe_src, exe_dst)
            except PermissionError:
                if verbose:
                    print(f"  ! 跳过占用中的程序文件: {exe_dst}（退出软件后重跑即可更新 EXE）")
        src_internal = include_exe_from / "_internal"
        if src_internal.exists():
            cuda_dll = Path("onnxruntime/capi/onnxruntime_providers_cuda.dll")
            preserve_cuda = (internal_dir / cuda_dll).is_file() and not (src_internal / cuda_dll).is_file()
            ignore_private = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "user_account.json", "user_account.json.*", ".app_profile")

            def ignore_internal(directory, names):
                ignored = ignore_private(directory, names)
                if preserve_cuda:
                    relative = Path(directory).relative_to(src_internal)
                    if relative == Path("."):
                        ignored.update(name for name in names if name == "onnxruntime" or name.startswith("onnxruntime-"))
                    if relative == Path("rapidocr_onnxruntime"):
                        ignored.add("config.yaml")
                return ignored

            try:
                shutil.copytree(
                    src_internal,
                    internal_dir,
                    dirs_exist_ok=True,
                    ignore=ignore_internal,
                )
            except (PermissionError, shutil.Error) as exc:
                if verbose:
                    print(f"  ! 部分内部二进制文件正在被使用中，已跳过占用项 ({exc})")

    synced_folders = ["src", "web", "config", "data", "runtime"]
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "user_account.json", "user_account.json.*", ".app_profile")
    for folder in synced_folders:
        src_path = root_dir / folder
        # 1. 同步到发布根目录 (支持外部挂载优先级)
        dst_path = target_dir / folder
        if src_path.exists():
            shutil.copytree(src_path, dst_path, dirs_exist_ok=True, ignore=ignore)
            if verbose:
                print(f"  √ 已同步目录: {folder} -> {dst_path}")

        # 2. 同步到 PyInstaller _internal 核心目录 (杜绝 EXE 内部读取旧版本缓存)
        if src_path.exists() and internal_dir.exists():
            dst_internal = internal_dir / folder
            shutil.copytree(src_path, dst_internal, dirs_exist_ok=True, ignore=ignore)
            if verbose:
                print(f"  √ 已同步内部目录: {folder} -> {dst_internal}")

    # 同步说明文件
    for name in ("使用说明.txt", "更新说明.txt", "README.md", "CHANGELOG.md", "THIRD_PARTY_NOTICES.md"):
        readme = root_dir / name
        if readme.exists():
            shutil.copy2(readme, target_dir / name)


def sync(verbose: bool = True):
    _sync_target(dist_app_dir, verbose=verbose)
    _sync_target(release_app_dir, verbose=verbose, include_exe_from=dist_app_dir)

    if verbose:
        print(f"√ 软件发布包 ({dist_app_dir} 与 {release_app_dir}) 资产与源码热同步完成！")

if __name__ == "__main__":
    print("=" * 60)
    print("   正在将最新变更热同步至 FGO-MAA 软件发布包...")
    print("=" * 60)
    sync(verbose=True)
    print("=" * 60)
