"""周常列表完整扫描及领奖核验；无法确认的状态一律保留为失败。"""

import re
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

from src.solver.mission_solver import MasterMissionSolver, SolverResult
from src.strategy.auto_party_assembler import stage_point, to_stage_image
from src.strategy.screen_detector import GameScreen, ScreenDetector


@dataclass
class WeeklySnapshot:
    success: bool = False
    message: str = "未完成周常扫描"
    requirements: list = field(default_factory=list)
    objectives_complete: bool = False
    all_claimed: bool = False
    completed_missions: list[str] = field(default_factory=list)


class WeeklyMissions:
    def __init__(self, engine):
        self.engine = engine
        self.ctrl = engine.ctrl
        self.log = engine.log

    def read(self):
        img = self.ctrl.wait_for_still(timeout=2.0, min_still_duration=0.2)
        if img.size != (1920, 1080):
            img = to_stage_image(img)
        ocr = ScreenDetector.run_ocr(img)
        if self.summary(ocr) is None and self.weekly_active(img, ocr):
            hud = img.crop((1270, 280, 1410, 360))
            counter = ScreenDetector.run_ocr(hud.resize((420, 240)))
            ocr.extend(([[x / 3 + 1270, y / 3 + 280] for x, y in box], self.restore_counter_separator(hud, text), score)
                       for box, text, score in counter)
        return img, ocr

    @staticmethod
    def restore_counter_separator(hud, text):
        # 7/7 的斜杠会被 OCR 读成 1；必须有独立的细斜线像素证据，不能直接猜数字。
        if not re.fullmatch(r"\d{3,5}", text):
            return text
        count, labels, stats, _ = cv2.connectedComponentsWithStats(
            (np.array(hud.convert("L")) > 205).astype(np.uint8))
        glyphs = sorted((i for i in range(1, count) if stats[i, 3] >= 12 and stats[i, 4] >= 20),
                        key=lambda i: stats[i, 0])
        if len(glyphs) != len(text):
            return text
        for index in range(1, len(glyphs) - 1):
            identity = glyphs[index]
            if text[index] != "1" or stats[identity, 3] < 20 or stats[identity, 2] > stats[identity, 3] * .45:
                continue
            ys, xs = np.where(labels == identity)
            slope, intercept = np.polyfit(ys, xs, 1)
            if -.4 < slope < -.1 and np.mean((xs - slope * ys - intercept) ** 2) < 1.4:
                return text[:index] + "/" + text[index + 1:]
        return text

    @staticmethod
    def weekly_active(img, ocr):
        pos = ScreenDetector.find_text_coordinate(ocr, "周常", region=(950, 130, 1360, 270))
        if pos is None:
            return False
        x, y = pos
        arr = np.array(img.convert("RGB"))[y - 22:y + 22, x - 75:x + 75]
        hsv = cv2.cvtColor(arr, cv2.COLOR_RGB2HSV)
        blue = (hsv[:, :, 0] >= 85) & (hsv[:, :, 0] <= 135) & (hsv[:, :, 1] > 75) & (hsv[:, :, 2] > 160)
        return blue.mean() > 0.35

    @staticmethod
    def extract_cards(ocr):
        items = []
        for box, text, _ in ocr:
            x = sum(p[0] for p in box) / 4
            y = sum(p[1] for p in box) / 4
            is_state = text.replace(" ", "") in ("已领取", "已获得", "已获取", "领取完毕", "已达成", "已完成")
            if 900 <= x <= (1880 if is_state else 1640) and 370 <= y <= 1060:
                items.append((y, x, re.sub(r"\s+", "", text)))
        items.sort()
        cards = []
        card = None
        for y, x, text in items:
            if re.match(r"^(?:完成本周所有|通关\d+次任意关卡|击败|败\d|消灭|战胜|获得|累计|在队伍内编[入人]|在[『「【])", text):
                card = {"description": text, "progress": None, "claimed": False, "complete": False, "y": y}
                cards.append(card)
                continue
            if card is None or y - card["y"] > 215:
                continue
            progress = re.search(r"(\d+)\s*/\s*(\d+)", text)
            if progress:
                card["progress"] = (int(progress[1]), int(progress[2]))
                continue
            if text in ("已领取", "已获得", "已获取", "领取完毕"):
                card["claimed"] = True
                card["complete"] = True
            elif text in ("已达成", "已完成"):
                card["complete"] = True
            elif y - card["y"] <= 70 and not any(t in text for t in ("进行度", "报酬", "剩余", "期间", "Mission", "ission")):
                if not re.fullmatch(r"[xX×]?\d+", text):
                    card["description"] += text
        return cards

    @staticmethod
    def summary(ocr):
        for box, text, _ in ocr:
            x = sum(p[0] for p in box) / 4
            y = sum(p[1] for p in box) / 4
            match = re.search(r"(\d+)\s*/\s*(\d+)", text)
            if match and 850 <= x <= 1450 and 280 <= y <= 360:
                done, total = int(match[1]), int(match[2])
                if (total == 0 or 2 <= total <= 30) and 0 <= done <= total:
                    return done, total
        return None

    @staticmethod
    def signature(ocr):
        return tuple((WeeklyMissions.card_key(c["description"]), c["progress"], c["claimed"])
                     for c in WeeklyMissions.extract_cards(ocr))

    @staticmethod
    def card_key(description):
        if description.startswith("完成本周所有"):
            return "完成本周所有"
        party = re.search(r"在队伍内编[入人]至少1骑以上.{0,2}(弓兵).{0,2}职阶的从者.*?关(\d+)次任意关卡", description)
        if party:
            return f"编入{party[1]}通关{party[2]}次"
        # 左侧语音字幕偶尔遮住“击”字；只修正已知前缀和标点差异，
        # 保留数量及全部条件，避免把两条不同要求的任务合并。
        description = re.sub(r"^败(?=\d)", "击败", description)
        # 游戏固定的召唤敌人排除说明在字幕遮挡时常丢字，不属于目标条件。
        description = re.sub(r"[（(](?:部分首领|战斗中被召唤).*$", "", description)
        key = re.sub(r"[^\w]", "", description)
        return re.sub(r"持有1([天地人星兽])之力", r"持有\1之力", key)

    def enter(self):
        screen, details = self.engine.get_current_screen()
        if screen != GameScreen.MASTER_MISSIONS:
            if not self.engine.navigate_to_main_menu() or self.engine.is_cancelled():
                return False
            self.ctrl.click(*stage_point(self.ctrl, 810, 890), delay_after=1.5)
            for _ in range(5):
                if self.engine.is_cancelled():
                    return False
                screen, details = self.engine.get_current_screen()
                if screen == GameScreen.MASTER_MISSIONS:
                    break
            else:
                return False
        pos = ScreenDetector.find_text_coordinate(details.get("ocr_results", []), "周常", region=(950, 130, 1360, 270))
        # 上次可能停在尚未提交的领取确认；先取消，重新扫描后再领取。
        pending = details.get("ocr_results", [])
        if ScreenDetector.find_text_coordinate(pending, "领取确认", region=(500, 0, 1400, 160)):
            cancel = ScreenDetector.find_text_coordinate(pending, "取消", region=(400, 850, 900, 1030))
            if cancel is None or self.engine.is_cancelled():
                return False
            self.ctrl.click(*stage_point(self.ctrl, *cancel), delay_after=0.6)
            screen, details = self.engine.get_current_screen()
            if screen != GameScreen.MASTER_MISSIONS:
                return False
            pos = ScreenDetector.find_text_coordinate(details.get("ocr_results", []), "周常", region=(950, 130, 1360, 270))
        if pos is None or self.engine.is_cancelled():
            return False
        self.ctrl.click(*stage_point(self.ctrl, *pos), delay_after=0.8)
        img, ocr = self.read()
        return self.weekly_active(img, ocr) and ScreenDetector.find_text_coordinate(ocr, "全部", region=(1220, 280, 1700, 360)) is not None

    def scan(self, leave=True):
        if self.engine.is_cancelled() or not self.enter():
            return WeeklySnapshot(message="无法确认周常标签及全部任务视图，停止扫描。")
        # 先回到列表顶部，避免从上次停留的中间位置开始漏扫。
        previous = None
        same = 0
        for _ in range(20):
            if self.engine.is_cancelled():
                return WeeklySnapshot(message="周常扫描已取消")
            img, ocr = self.read()
            if not self.weekly_active(img, ocr):
                return WeeklySnapshot(message="扫描期间离开周常界面")
            if self.summary(ocr) == (0, 0):
                empty_text = any("没有正在进行中的御主任务" in text.replace(" ", "") for _, text, _ in ocr)
                reason = "，且提示没有正在进行中的御主任务" if empty_text else ""
                self.log(f"[周常停止] 当前周常任务总数为 0（0/0）{reason}；不能确认任务已完成。")
                if leave and not self.engine.navigate_to_main_menu():
                    return WeeklySnapshot(message="当前周常显示 0/0，且未能确认返回大厅，停止执行。")
                return WeeklySnapshot(message=f"当前周常任务总数为 0（0/0）{reason}；未执行刷本和领奖，请待游戏提供周常任务后重试。")
            signature = self.signature(ocr)
            same = same + 1 if signature and signature == previous else 0
            if same >= 2:
                break
            previous = signature
            self.ctrl.swipe(*stage_point(self.ctrl, 1200, 450), *stage_point(self.ctrl, 1200, 900), duration_ms=350)
        else:
            return WeeklySnapshot(message="未能确认周常列表顶部")

        expected = None
        seen = {}
        previous = None
        same = 0
        reward_zero = False
        summary_done = None
        for _ in range(20):
            if self.engine.is_cancelled():
                return WeeklySnapshot(message="周常扫描已取消")
            img, ocr = self.read()
            if not self.weekly_active(img, ocr):
                return WeeklySnapshot(message="扫描期间周常标签失效")
            counts = self.summary(ocr)
            if counts is None or (expected is not None and expected != counts[1]):
                return WeeklySnapshot(message="无法确认任务总数，或扫描期间任务列表发生变化")
            summary_done, expected = counts
            for box, text, _ in ocr:
                if max(p[0] for p in box) < 850 and min(p[1] for p in box) > 850:
                    reward_zero |= bool(re.fullmatch(r"剩余[:：]?0", text.replace(" ", "")))
            cards = self.extract_cards(ocr)
            for card in cards:
                # 边缘卡片的标题可能被裁切；等重叠扫描读到完整进度再登记。
                if card["progress"] is None and not card["complete"]:
                    continue
                if card["complete"] and card["progress"] and card["progress"][0] != card["progress"][1]:
                    # 字幕可能把 20/20 的首位遮成 0/20；等另一位置给出一致证据。
                    continue
                key = self.card_key(card["description"])
                old = seen.get(key)
                if old and old["progress"] and card["progress"] and old["progress"] != card["progress"]:
                    return WeeklySnapshot(message="同一任务的进度在扫描中冲突，需重新扫描")
                if old is None or (old["progress"] is None and card["progress"] is not None):
                    seen[key] = card
                elif old:
                    old["complete"] |= card["complete"]
                    old["claimed"] |= card["claimed"]
            if len(seen) == expected and all(c["progress"] is not None or c["complete"] for c in seen.values()):
                break
            signature = self.signature(ocr)
            same = same + 1 if signature and signature == previous else 0
            if same >= 2:
                break
            previous = signature
            # 保留重叠区域，让底部缺失进度的任务在下一帧完整出现。
            self.ctrl.swipe(*stage_point(self.ctrl, 1200, 800), *stage_point(self.ctrl, 1200, 620), duration_ms=500)
        if expected is None or len(seen) != expected:
            return WeeklySnapshot(message=f"周常识别不完整：检测到 {len(seen)}/{expected or '?'} 条，停止执行。")

        solver = MasterMissionSolver()
        requirements = []
        completed_missions = []
        meta = []
        for card in seen.values():
            description = card["description"]
            is_meta = "完成本周所有" in description
            quota = expected - 1 if is_meta else None
            if not is_meta:
                number = re.search(r"(\d+)(?:个|次|份)", description)
                quota = int(number[1]) if number else None
            progress = card["progress"]
            if progress is None and card["complete"] and quota:
                progress = (quota, quota)
            if progress is None or not 0 <= progress[0] <= progress[1] or progress[1] <= 0 or (quota and progress[1] != quota):
                return WeeklySnapshot(message=f"任务进度不明确或冲突：{description}")
            if card["complete"] and progress[0] != progress[1]:
                return WeeklySnapshot(message=f"完成标记与进度冲突：{description}")
            if is_meta:
                meta.append(progress)
                continue
            if progress[0] == progress[1]:
                completed_missions.append(f"{description} (已达成: {progress[0]}/{progress[1]})")
                continue
            req = solver.parse_chinese_mission(description, progress_cur=progress[0], progress_total=progress[1])
            if req is None:
                return WeeklySnapshot(message=f"无法解析任务，不能忽略：{description}")
            requirements.append(req)
        if len(meta) != 1 or len(requirements) + len(completed_missions) != expected - 1:
            return WeeklySnapshot(message="汇总任务和具体任务数量不一致")
        complete = not requirements
        claimed = complete and meta[0][0] == meta[0][1] and (
            all(c["claimed"] for c in seen.values()) or (summary_done == expected and reward_zero))
        snapshot = WeeklySnapshot(True, "周常任务及进度已完整核验", requirements, complete, claimed, completed_missions)
        if leave and not self.engine.navigate_to_main_menu():
            return WeeklySnapshot(message="任务已扫描，但未能确认返回大厅，停止执行。")
        return snapshot

    def solve(self):
        snapshot = self.scan()
        if not snapshot.success:
            return SolverResult(success=False, message=snapshot.message)
        if snapshot.objectives_complete:
            result = SolverResult(success=True, message="已核验的任务目标均已达成，仍需单独确认奖励领取。")
        else:
            result = MasterMissionSolver().solve(snapshot.requirements)
        result.requirements = snapshot.requirements
        result.completed_missions = snapshot.completed_missions
        result.missions_verified = True
        result.all_completed = snapshot.objectives_complete
        result.rewards_claimed = snapshot.all_claimed
        return result

    @staticmethod
    def _find_label(ocr, labels, region=None):
        for label in labels:
            point = ScreenDetector.find_text_coordinate(ocr, label, region=region)
            if point is not None:
                return point
        return None

    @staticmethod
    def _crop_label(img, region, labels, *, join_line=False):
        left, top, right, bottom = region
        crop = img.crop(region).resize(((right - left) * 2, (bottom - top) * 2))
        words = ScreenDetector.run_ocr(crop)
        point = WeeklyMissions._find_label(words, labels)
        if point is None and join_line:
            # 提示语可能被拆成多个框，只拼接同一行内的片段。
            for box, _, _ in words:
                y = sum(p[1] for p in box) / 4
                row = sorted((min(p[0] for p in bounds), text) for bounds, text, _ in words
                             if min(p[1] for p in bounds) <= y <= max(p[1] for p in bounds))
                line = "".join("".join(text.split()) for _, text in row)
                if any(label in line for label in labels):
                    return left + int(row[0][0] / 2), top + int(y / 2)
        if point is not None:
            return left + point[0] // 2, top + point[1] // 2
        return None

    @classmethod
    def claim_confirmation_button(cls, img, ocr):
        if (cls._find_label(ocr, ("领取确认",), (500, 0, 1400, 200)) is None
                and cls._crop_label(img, (700, 20, 1220, 160), ("领取确认",), join_line=True) is None):
            return None
        notes = ("部分道具被送至礼物盒", "每次最多可以领取")
        if (cls._find_label(ocr, ("是否领取全部报酬", *notes), (450, 740, 1450, 895)) is None
                and cls._crop_label(img, (450, 760, 1450, 895), ("领取全部报酬", *notes), join_line=True) is None):
            return None
        region = (1000, 880, 1500, 1000)
        button = cls._find_label(ocr, ("领取",), region)
        if button is None:
            button = cls._crop_label(img, region, ("领取",))
        if button is not None:
            return button
        line = img.crop((1120, 895, 1400, 980)).convert("RGB")
        rows, _ = ScreenDetector.get_ocr().text_recognizer([np.asarray(line)])
        if len(rows) == 1 and rows[0][1] >= .50 and "".join(rows[0][0].split()) == "领取":
            return (1260, 937)
        return None

    def claim(self):
        for _ in range(3):  # 常规任务领奖、汇总任务解锁后领奖、最终复核。
            snapshot = self.scan(leave=False)
            if not snapshot.success or not snapshot.objectives_complete:
                self.log("[周常领奖失败] " + (snapshot.message if not snapshot.success else "仍有未完成任务"))
                return False
            if snapshot.all_claimed:
                return self.engine.navigate_to_main_menu()
            img, ocr = self.read()
            if not self.weekly_active(img, ocr):
                return False
            button = self._find_label(ocr, ("统一领取", "全部领取"), (1420, 270, 1910, 370))
            if button is None or self.engine.is_cancelled():
                self.log("[周常领奖失败] 未确认领取入口或已取消，不能判定奖励已领取。")
                return False
            self.ctrl.click(*stage_point(self.ctrl, *button), delay_after=0.8)
            interacted = False
            for attempt in range(10):
                if self.engine.is_cancelled():
                    return False
                img, ocr = self.read()
                confirm = self.claim_confirmation_button(img, ocr)
                if confirm is not None:
                    interacted = True
                    self.log("[周常领奖] 已确认领取弹窗，点击【领取】并等待到账核验。")
                    self.ctrl.click(*stage_point(self.ctrl, *confirm), delay_after=0.8)
                    continue
                if ScreenDetector.find_text_coordinate(ocr, "领取结果", region=(500, 0, 1420, 260)):
                    interacted = True
                    labels = ("关闭", "决定", "确定")
                    close = self._find_label(ocr, labels, (450, 620, 1470, 1020))
                    if close is None:
                        close = self._crop_label(img, (500, 680, 1420, 1010), labels)
                    if close is not None:
                        self.ctrl.click(*stage_point(self.ctrl, *close), delay_after=1.0)
                        continue
                elif self.weekly_active(img, ocr):
                    if interacted or attempt >= 2:
                        break
                else:
                    close = self._find_label(ocr, ("关闭", "决定"), (500, 600, 1400, 1000))
                    if close is not None:
                        interacted = True
                        self.ctrl.click(*stage_point(self.ctrl, *close), delay_after=0.6)
                        continue
                time.sleep(0.3)
            else:
                self.log("[周常领奖失败] 等待领取弹窗结束超时。")
                return False
        self.log("[周常领奖失败] 未获得全部奖励已领取的证据，停止流程。")
        return False
