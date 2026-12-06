"""Run one bound account in its own interpreter."""
import os
import sys
import time
import traceback
import threading
from pathlib import Path

from src.server.accounts import read_json, write_json


class Stopped(BaseException):
    """Unwind the active workflow without another device command."""


class Control:
    def __init__(self, folder, run):
        self.folder = folder
        self.run = run
        self.status = read_json(run/'status.json')
        self.paused_seconds = 0.0

    def update(self, **changes):
        self.status.update(changes)
        write_json(self.run/'status.json', self.status)

    def battle_cleared(self):
        self.update(cleared=self.status["cleared"]+1)

    def check(self):
        action = read_json(self.folder/'control.json')
        if action == 'pause':
            start = time.monotonic()
            self.update(state='已暂停')
            while action == 'pause':
                time.sleep(.12)
                action = read_json(self.folder/'control.json')
            self.paused_seconds += time.monotonic() - start
            self.update(state='运行中')
        if action == 'stop':
            raise Stopped()
        if action != 'run':
            raise ValueError('账号任务控制状态无效')

    def is_set(self):
        self.check()
        return False

    def wait(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.check()
            time.sleep(min(.1, max(0, deadline-time.monotonic())))
        return False


class WorkflowTime:
    """Keep workflow deadlines stationary while the device is paused."""
    def __init__(self, control):
        self.control = control

    def monotonic(self):
        return time.monotonic() - self.control.paused_seconds

    def __getattr__(self, name):
        return getattr(time, name)


def device_checkpoint(cmd):
    if cmd[1:3] != ['-s', bound_serial]:
        raise RuntimeError('设备指令与账号绑定不符')
    control.check()


def farm(combat, runs, progress=None):
    from src.core.path_helper import get_resource_path
    from PIL import Image, ImageChops, ImageStat
    ctrl_prog = progress or control
    with Image.open(get_resource_path('data/jp_battle_ui/repeat_button.png')) as im:
        repeat = im.convert('RGB')
    previous = ctrl_prog.status['cleared']
    for n in range(runs):
        frame = combat.frame()
        if n == 0:
            if combat.attack_ready(frame) or combat.card_screen(frame):
                print("从当前日服战斗回合接续", flush=True)
            else:
                combat.start_party()
        else:
            box = (1045,815,1475,935)
            if max(ImageStat.Stat(ImageChops.difference(repeat,frame.crop(box).convert('RGB'))).mean) >= 12:
                raise RuntimeError('未确认连续出击按钮')
            combat.ctrl.click(1255,870,delay_after=1)
            for _ in range(35):
                frame = combat.frame()
                if combat.matches(frame,'support_title') and combat.matches(frame,'support_refresh'):
                    time.sleep(1)
                    combat.ctrl.click(1255,440,delay_after=1.5)
                    if not combat.matches(combat.frame(),'support_title'):
                        break
                time.sleep(.5)
            else:
                raise RuntimeError('未能选择助战')
        combat.play()
        ctrl_prog.update(cleared=previous+n+1)
        print(f'已确认通关 {n+1}/{runs}',flush=True)


def execute(profile, parser):
    from src.core.device_manager import DeviceManager
    from src.core.controller import FGOController
    from src.workflows.daily_runner import DailyRunner
    from src.workflows.weekly_runner import WeeklyRunner
    from src.workflows.jp_combat import JapaneseCombat
    from src.workflows.jp_campaign import JapaneseCampaign
    clock = WorkflowTime(control)
    # Controller uses epoch seconds for its internal device deadlines and frame cache.
    class ControllerTime(WorkflowTime):
        def time(self):
            return time.time() - self.control.paused_seconds

    for module_name,module in tuple(sys.modules.items()):
        if module_name.startswith(('src.strategy.','src.workflows.','src.core.controller')) and getattr(module,'time',None) is time:
            module.time = ControllerTime(control) if module_name == 'src.core.controller' else clock
    manager = DeviceManager()
    manager.select_device(profile['serial'],require_explicit=True)
    task = control.status['task']
    runs = control.status['runs']
    if profile['region'] == 'CN':
        if task == 'farm':
            from src.workflows.cn_current_party import run
            run(FGOController(profile['serial'],adb_path=manager.adb_path,cancel_event=control),runs,control.update)
            return
        runner = {'weekly':WeeklyRunner,'daily':DailyRunner}[task](device_manager=manager,chaldea_parser=parser)
        report = runner.run(cancel_event=control, **({'repeat_runs':runs} if task=='daily' else {}))
        control.update(cleared=report.quest_clears if task=='daily' else report.total_battles)
        write_json(control.run/'report.json',report.model_dump(mode='json'))
        if not report.success:
            raise RuntimeError('任务未完成，请查看账号日志')
    else:
        combat = JapaneseCombat(FGOController(profile['serial'],adb_path=manager.adb_path,cancel_event=control))
        if task in ('daily','weekly'):
            from src.workflows.jp_missions import JapaneseMissions
            JapaneseMissions(combat,control,farm).run(task)
        elif task == 'event':
            from src.workflows.jp_event import JapaneseEvent, remaining_stages
            try:
                first = control.status['event_quest']
                if control.status['retreat']:
                    JapaneseEvent(combat, control, parser).retreat()
                    return
                stages = remaining_stages(first) if control.status['follow_event'] else [first] * runs
                for stage in stages:
                    control.update(event_quest=stage)
                    JapaneseEvent(combat, control, parser).run()
            except (RuntimeError, ValueError):
                if hasattr(combat, 'raw_frame'):
                    combat.raw_frame.save(control.run/'failure.png')
                    print(f"最后识别画面已保存至 {control.run/'failure.png'}", flush=True)
                raise
        elif task == 'farm':
            farm(combat,runs)
        else:
            JapaneseCampaign(combat,parser,task,False,ce_id=9406580).run()


def watch_parent(pid):
    """Close the worker if the desktop process disappears, including a forced exit."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        def monitor():
            kernel.WaitForSingleObject(handle, 0xffffffff)
            os._exit(2)
    else:
        def monitor():
            while os.getppid() == pid:
                time.sleep(.5)
            os._exit(2)
    threading.Thread(target=monitor,daemon=True).start()


def main():
    global control, bound_serial
    from src.parser.chaldea_parser import ChaldeaParser
    from src.core import task_scope
    folder = Path(os.environ['FGOMAA_ACCOUNT_ROOT'])
    run = Path(os.environ['FGOMAA_RUN'])
    control = Control(folder,run)
    with (run/'task.log').open('a',encoding='utf8',buffering=1) as log:
        from contextlib import redirect_stdout, redirect_stderr
        with redirect_stdout(log), redirect_stderr(log):
            try:
                watch_parent(int(os.environ['FGOMAA_PARENT']))
                profile = read_json(folder/'profile.json')
                bound_serial = control.status['device_serial']
                profile['serial'] = bound_serial
                task_scope.before_device_command = device_checkpoint
                task_scope.on_battle_clear = control.battle_cleared
                parser = ChaldeaParser(region=profile['region'])
                if (folder/'data/user_account.json').is_file() or control.status['task'] != 'farm':
                    parser.parse_file(folder/'data/user_account.json')
                control.check()
                control.update(state='运行中')
                print(f"{profile['name']} · {bound_serial} · {control.status['task']}",flush=True)
                execute(profile,parser)
                control.check()
                control.update(state='完成')
            except Stopped:
                control.update(state='已停止')
            except Exception:
                traceback.print_exc()
                control.update(state='失败')
                return 1
    return 0


if __name__ == '__main__':
    from src.server.account_worker import main as run_worker
    sys.exit(run_worker())
