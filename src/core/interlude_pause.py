"""Request a pause at the next pre-deployment simulation of one desktop run."""
import re
import uuid

from src.core.atomic_io import replace_file
from src.core.path_helper import get_install_dir


def request_file(profile, run_id):
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("幕间任务 ID 必须为 32 位小写十六进制")
    return profile / "quest_runs" / run_id / "pause-at-simulation.request"


def request_pause(profile, run_id):
    marker = request_file(profile, run_id)
    temporary = marker.with_name(uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(run_id.encode("ascii"))
        replace_file(temporary, marker)
    finally:
        temporary.unlink(missing_ok=True)
    return marker


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("run_id")
    args = cli.parse_args()
    print(request_pause(get_install_dir() / ".app_profile", args.run_id))
