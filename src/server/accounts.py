"""Desktop accounts and their independent task processes."""
import json
import os
import shutil
import subprocess
import sys
import time
import threading
import uuid
from pathlib import Path

from src.core.atomic_io import replace_file
from src.core.device_manager import DeviceManager, is_emulator_serial
from src.core.path_helper import get_root_dir


def write_json(path, value):
    temporary = path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
    replace_file(temporary, path)


def read_json(path):
    # Windows can briefly deny an open while the other process replaces this file.
    for attempt in range(6):
        try:
            return json.loads(path.read_bytes())
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(.02 * (attempt + 1))


TASKS = {'CN': ('daily', 'weekly', 'farm'), 'JP': ('daily','weekly','farm', 'rank', 'interlude', 'event')}


class Accounts:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self.processes = {}
        self.acquiring = set()
        self.targets = {}
        self.devices = DeviceManager(selection_path=self.root.parent / 'device_selection.json')

    def profiles(self):
        return [read_json(path) for path in sorted(self.root.glob('*/profile.json'))]

    def device(self, serial):
        if not isinstance(serial,str) or not serial.strip():
            raise ValueError('请选择设备')
        manager = DeviceManager()
        manager.select_device(serial, require_explicit=True)
        code, identity = manager.run_adb(['-s', serial, 'shell', 'cat', '/proc/sys/kernel/random/boot_id'])
        if code:
            raise ValueError('无法核验设备身份：' + identity)
        return str(uuid.UUID(identity.strip()))

    def display(self, serial):
        from src.core.controller import FGOController
        return FGOController(serial).display_profile()

    def claim_target(self, key):
        serial = self.devices.selected_serial
        if not serial:
            raise ValueError('请先在工作台选择目标设备')
        boot = self.device(serial)
        for owner, (other_serial, other_boot) in self.targets.items():
            if (self.busy(owner) or owner in self.acquiring) and (serial == other_serial or boot == other_boot):
                raise ValueError('目标设备正被另一个任务使用')
        self.targets[key] = (serial, boot)
        return serial

    def create(self, name, region):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or region not in TASKS:
            raise ValueError('请填写账号名并选择区服')
        with self.lock:
            key = uuid.uuid4().hex
            folder = self.root / key
            folder.mkdir(parents=True)
            write_json(folder/'profile.json', dict(id=key, name=name.strip(), region=region))
            return key

    def get_profile(self, key):
        with self.lock:
            return read_json(self.folder(key) / 'profile.json')

    def folder(self, key):
        if not isinstance(key, str) or len(key) != 32 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('无效账号 ID')
        folder = self.root / key
        if not (folder/'profile.json').is_file():
            raise ValueError('账号不存在')
        return folder

    def busy(self, key):
        process = self.processes.get(key)
        return process is not None and process.poll() is None

    def any_busy(self):
        with self.lock:
            return any(self.busy(key) for key in self.processes)

    def task_log(self, key, run_id, offset):
        folder = self.folder(key)
        latest = folder/'latest.json'
        if not latest.is_file():
            return dict(run="", offset=0, text="")
        current = read_json(latest)
        start = offset if current == run_id else 0
        with (folder/'runs'/current/'task.log').open('rb') as log:
            log.seek(start)
            lines = log.readlines(65536)
            return dict(run=current, offset=log.tell(), text=b''.join(lines).decode('utf8'))

    def running_tasks(self):
        with self.lock:
            tasks = []
            for key in self.processes:
                if self.busy(key):
                    folder = self.folder(key)
                    run = folder / 'runs' / read_json(folder/'latest.json')
                    status = read_json(run/'status.json')
                    profile = read_json(folder/'profile.json')
                    tasks.append(dict(status, id=key, region=profile['region'], name=profile['name']))
            return tasks

    @staticmethod
    def save_account(folder, region, raw):
        from src.parser.account_store import commit_account, read_account, revision
        from src.parser.chaldea_parser import ChaldeaParser
        from src.parser.chaldea_acquisition import prepare_import_payload
        prepared, _ = prepare_import_payload(raw, target_region=region, require_full_roster=True)
        parser = ChaldeaParser(region=region)
        parser.parse_data(prepared)
        if not parser.servants:
            raise ValueError('账号 JSON 没有已持有从者记录，未写入档案')
        commit_account(folder, json.dumps(parser.export_data(), ensure_ascii=False).encode(),
                       revision(read_account(folder/'data/user_account.json')))
        return dict(servants=len(parser.servants), craft_essences=len(parser.craft_essences),
                    mystic_codes=len(parser.mystic_codes))

    def acquire(self, key):
        from src.workflows.account_acquisition import sync_from_device_chaldea
        with self.lock:
            folder = self.folder(key)
            if self.busy(key) or key in self.acquiring:
                raise ValueError('当前账号正在运行')
            profile = read_json(folder/'profile.json')
            serial = self.claim_target(key)
            self.acquiring.add(key)
        try:
            result = sync_from_device_chaldea(self.devices.adb_path, serial,
                lambda data: self.save_account(folder, profile['region'], data), region=profile['region'])
            write_json(folder/'acquisition.json', dict(source=result['source'], **result['profile']))
            return result['profile']
        finally:
            with self.lock:
                self.acquiring.remove(key)

    def action(self, body):
        if body['action'] == 'acquire':
            return self.acquire(body['id'])
        with self.lock:
            op = body['action']
            if op == 'create':
                return self.create(body['name'], body['region'])
            key = body['id']
            folder = self.folder(key)
            profile = read_json(folder/'profile.json')
            if key in self.acquiring:
                raise ValueError('该账号正在读取设备 JSON')
            if op in ('pause', 'resume', 'stop'):
                if not self.busy(key):
                    raise ValueError('该账号没有运行中的任务')
                current = read_json(folder/'control.json')
                allowed = {'pause': ('run',), 'resume': ('pause',), 'stop': ('run','pause')}
                if current not in allowed[op]:
                    raise ValueError('任务状态已改变，请刷新')
                write_json(folder/'control.json', {'pause':'pause','resume':'run','stop':'stop'}[op])
                return
            if self.busy(key):
                raise ValueError('请先停止当前账号任务')
            if op == 'delete':
                shutil.rmtree(folder)
                self.processes.pop(key, None)
                return key
            if op == 'rename':
                name = body.get('name')
                if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
                    raise ValueError('账号名称长度须为 1 至 60 个字符')
                profile['name'] = name.strip()
                write_json(folder/'profile.json', profile)
                return key
            if op == 'import':
                counts = self.save_account(folder, profile['region'], body['account'])
                write_json(folder/'acquisition.json', dict(source='file', **counts))
                return counts
            if op != 'start' or body['task'] not in TASKS[profile['region']]:
                raise ValueError('任务不适用于该区服')
            runs = body['runs']
            if type(runs) is not int or not 1 <= runs <= 999:
                raise ValueError('场数必须为 1 至 999')
            event_quest = ""
            use_fruit = body.get('use_fruit', False)
            if type(use_fruit) is not bool or (use_fruit and body['task'] != 'event'):
                raise ValueError('活动果实设置无效')
            if body["task"] == "event" and body.get("quest"):
                from src.strategy.quest_catalog import quest_binding
                event_quest = body["quest"]
                if not isinstance(event_quest, str) or not event_quest.startswith("atlas_jp_") or "@phase=" not in event_quest:
                    raise ValueError("活动作战需要明确的日服关卡阶段")
                entry = quest_binding(event_quest)
                if entry is None or entry["event_id"] != 80639:
                    raise ValueError("关卡阶段不属于当前日服活动")
            follow_event = body.get('follow_event', False)
            if type(follow_event) is not bool or (follow_event and (not event_quest or runs != 1)):
                raise ValueError("连续首通需要选择活动起始阶段且场数为 1")
            retreat = body.get('retreat', False)
            if type(retreat) is not bool or (retreat and (not event_quest or follow_event or runs != 1)):
                raise ValueError("单次撤退需要指定当前活动战斗")
            serial = self.claim_target(key)
            display = self.display(serial)
            if display['mode'] == '竖屏':
                raise ValueError('设备当前为竖屏，请打开目标区服的游戏')
            if body['task'] != 'farm' and not (folder/'data/user_account.json').is_file():
                raise ValueError('请先为这个账号导入账号资料')
            run = folder/'runs'/uuid.uuid4().hex
            run.mkdir(parents=True)
            write_json(folder/'control.json', 'run')
            write_json(run/'status.json', dict(state='启动中', task=body['task'], runs=runs, cleared=0, device_serial=serial,
                                               event_quest=event_quest, use_fruit=use_fruit, follow_event=follow_event, retreat=retreat))
            env = dict(os.environ, FGOMAA_ACCOUNT_ROOT=str(folder), FGOMAA_RUN=str(run), FGOMAA_PARENT=str(os.getpid()), PYTHONIOENCODING='utf-8')
            args = [sys.executable, '--account-worker'] if getattr(sys,'frozen',False) else [sys.executable,'-m','src.server.account_worker']
            write_json(folder/'latest.json', run.name)
            (run/'task.log').touch()
            # Windows native libraries write to an inherited handle with its own
            # file position. Keep those bytes away from the worker's UTF-8 log.
            with (run/'runtime.log').open('ab') as log:
                self.processes[key] = subprocess.Popen(args, env=env, cwd=Path(__file__).resolve().parents[2],
                    stdout=log, stderr=log, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))

    def snapshot(self):
        with self.lock:
            rows = []
            for profile in self.profiles():
                folder = self.root/profile['id']
                key = profile['id']
                active = self.busy(key) or key in self.acquiring
                serial = self.targets[key][0] if active else self.devices.selected_serial
                row = dict(profile, serial=serial, display=None,
                           device_kind=('模拟器' if is_emulator_serial(serial) else '手机') if serial else '未选择',
                           imported=(folder/'data/user_account.json').is_file(), state='待机', log='')
                if (folder/'acquisition.json').is_file():
                    row['acquisition'] = read_json(folder/'acquisition.json')
                if (folder/'latest.json').is_file():
                    run = folder/'runs'/read_json(folder/'latest.json')
                    row.update(read_json(run/'status.json'))
                    row['busy'] = self.busy(profile['id'])
                    if not row['busy'] and row['state'] not in ('完成','已停止','失败'):
                        row['state'] = '进程已退出，请检查日志'
                    elif row['busy'] and read_json(folder/'control.json') == 'stop':
                        row['state'] = '停止中'
                    elif row['busy'] and read_json(folder/'control.json') == 'pause' and row['state'] != '已暂停':
                        row['state'] = '暂停中'
                    with (run/'task.log').open('rb') as log:
                        log.seek(max(0,log.seek(0,2)-12000))
                        row['log'] = log.read().decode('utf8',errors='replace')
                rows.append(row)
            return rows


accounts = Accounts(get_root_dir()/'.app_profile/accounts')
