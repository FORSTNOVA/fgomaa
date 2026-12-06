"""
FGO MAA Assistant - 主控制台入口
集设备自发现、Chaldea 档案透视、智能周常 ILP 规划求解、3T 战斗与日常周常闭环于一体。
"""

import sys
import time
from pathlib import Path

# 确保 Windows 终端 UTF-8 输出正常
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

root_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(root_dir))

from src.core.device_manager import DeviceManager
from src.parser.chaldea_parser import ChaldeaParser
from src.solver.mission_solver import MasterMissionSolver
from src.strategy.battle_plans import BattlePlanManager
from src.workflows.daily_runner import DailyRunner
from src.workflows.weekly_runner import WeeklyRunner


def print_banner():
    banner = r"""
========================================================================
       ______ _____  ____     __  __             
      |  ____/ ____|/ __ \   |  \/  |   /\     /\ 
      | |__ | |  __| |  | |  | \  / |  /  \   /  \ 
      |  __|| | |_ | |  | |  | |\/| | / /\ \ / /\ \ 
      | |   | |__| | |__| |  | |  | |/ ____ / ____ \ 
      |_|    \_____|\____/   |_|  |_/_/    /_/    \_\
           FGO 自动化助手 (基于 MaaFramework 架构 & 运筹学 ILP 求解器)
========================================================================
"""
    print(banner)


def show_menu():
    print("""
  [1] 扫描并连接运行中的设备 / 模拟器 (MuMu 12 / 雷电 / 夜神 / 真机)
  [2] 导入并透视 Chaldea (迦勒底) 账户档案与从者练度
  [3] 智能周常最少 AP 关卡规划器 (输入中文任务或使用经典预设)
  [4] 运行日常自动化全流程 (签到 + 免费十连 + 刷本3次 + 领绿方块)
  [5] 运行周常自动化全流程 (智能路线计算 + 自动导航打本 + 领石头)
  [6] 查看当前配置的 3T 战斗队伍预设 (红卡摩根/狂娜/蓝卡C呆)
  [7] 日服实机：继续强化、幕间或读取御主任务进度
  [8] 日服账号：导入 Chaldea 用户备份或已保存的日服登录响应
  [0] 退出程序
""")


def main():
    print_banner()

    device_mgr = DeviceManager()
    chaldea_parser = ChaldeaParser()
    sample_file = root_dir / "tests" / "sample_chaldea.json"
    if sample_file.exists():
        chaldea_parser.parse_file(sample_file)

    while True:
        show_menu()
        choice = input("请选择功能编号 [0-8]: ").strip()

        if choice == "1":
            print("\n正在快速扫描在线设备与端口...")
            devs = device_mgr.get_available_devices()
            if not devs:
                print("× 未检测到任何在线设备，请先启动模拟器（如 MuMu 12）！")
            else:
                print(f"√ 成功识别到 {len(devs)} 个设备连接:")
                for i, d in enumerate(devs, 1):
                    print(f"   [{i}] 地址: {d.serial} | 型号: {d.model} | 分辨率: {d.resolution} | 状态: {d.state}")

        elif choice == "2":
            print("\n" + chaldea_parser.summary())

        elif choice == "3":
            solver = MasterMissionSolver()
            print("\n【智能周常求解器】")
            print("请选择:")
            print("  A. 使用本周经典 6 项御主任务预设 (地/魔性/从者/死灵/战利品/关卡数)")
            print("  B. 手动输入当前任务文字")
            sub_choice = input("选择 [A/B, 默认A]: ").strip().upper() or "A"

            texts = []
            if sub_choice == "B":
                print("请输入任务文本(每行一条，输入空行结束):")
                while True:
                    line = input("> ").strip()
                    if not line:
                        break
                    texts.append(line)
            else:
                texts = [
                    "击败15个具有【地】属性的敌人",
                    "击败8个具有【魔性】特性的敌人",
                    "击败3个【从者】",
                    "击败6个具有【死灵】特性的敌人",
                    "获得15个战利品",
                    "完成任意关卡3次"
                ]

            try:
                reqs = solver.parse_missions(texts)
            except ValueError as exc:
                print(f"× 规划失败: {exc}")
                continue
            res = solver.solve(reqs)
            if res.success:
                print(f"\n√ 规划完成！总耗费 AP: {res.total_ap}，总战斗场次: {res.total_runs} 场")
                print("最优执行路线:")
                for idx, plan in enumerate(res.plans, 1):
                    print(f"  {idx}. [{plan.war}] {plan.spot} - {plan.name} (单次 {plan.ap_per_run} AP) × {plan.runs} 次 -> 小计 {plan.total_ap} AP")
            else:
                print(f"× 规划失败: {res.message}")

        elif choice == "4":
            print("\n>>> 开始执行日常自动化流程...")
            runner = DailyRunner(device_manager=device_mgr, chaldea_parser=chaldea_parser, dry_run=False)
            report = runner.run(target_quest="daily_qp_extreme", repeat_runs=3)
            print(f"\n日常任务执行结果: {'成功' if report.success else '失败'}")

        elif choice == "5":
            print("\n>>> 开始执行智能周常自动化流程...")
            runner = WeeklyRunner(device_manager=device_mgr, chaldea_parser=chaldea_parser, dry_run=False)
            report = runner.run()
            print(f"\n周常任务执行结果: {'成功' if report.success else '失败'}；"
                  f"计划 {report.planned_battles} 场 / {report.planned_ap} AP，"
                  f"确认通关 {report.total_battles} 场，标称 AP 估算 {report.estimated_ap_spent}（实际消耗未测量）")

        elif choice == "6":
            plan_mgr = BattlePlanManager()
            print(f"\n当前已加载 {len(plan_mgr.teams)} 个 3T 战斗方案预设:")
            for t_id, team in plan_mgr.teams.items():
                print(f"\n  * 【{team.name}】(ID: {team.id})")
                print(f"    - 匹配从者: {', '.join(team.match_servants)}")
                print(f"    - 最低被动充能要求: {team.required_min_np_charge}%")
                for turn in [1, 2, 3]:
                    steps = plan_mgr.format_turn_instructions(team, turn)
                    print(f"    - 回合 {turn}: {steps[0] if steps else '普通攻击'}")

        elif choice == "7":
            from src.core.controller import FGOController
            from src.workflows.jp_combat import JapaneseCombat

            serial = input("MuMu 设备序列号：").strip()
            mode = input("当前打开的页面 [1 强化 / 2 幕间 / 3 御主任务]：").strip()
            try:
                device = device_mgr.select_device(serial, require_explicit=True)
                combat = JapaneseCombat(FGOController(device.serial, adb_path=device_mgr.adb_path))
                if mode == "3":
                    tab, done, total = combat.mission_progress(combat.frame())
                    print(f"{'日常' if tab == 'daily' else '周常'} {done}/{total}")
                elif mode in ("1", "2"):
                    combat.play(rank_up=mode == "1", interlude=mode == "2")
                else:
                    print("请选择 1、2 或 3。")
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"日服任务停止：{exc}")

        elif choice == "8":
            import subprocess
            from src.server.web_server import GlobalState
            from src.workflows.jp_chaldea_import import import_backup, import_from_device

            filename = input("电脑上的日服响应或备份路径（回车从 Android 设备读取）：").strip().strip('"')
            try:
                jp = GlobalState("JP")
                if filename:
                    profile = import_backup(filename, jp)
                else:
                    serial = input("模拟器或手机的 ADB 序列号：").strip()
                    remote = input("设备上已导出的文件路径（回车查找默认备份）：").strip()
                    profile = import_from_device(device_mgr.adb_path, serial, jp, remote)
                print(profile.summary())
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                print(f"日服备份导入失败：{exc}")

        elif choice == "0":
            print("\n感谢使用 FGO MAA 自动化助手，再见！")
            break
        else:
            print("无效输入，请重新选择。")

        input("\n按回车键返回主菜单...")


if __name__ == "__main__":
    main()
