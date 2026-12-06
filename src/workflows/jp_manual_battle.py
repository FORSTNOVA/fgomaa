"""Execute a simulated Japanese battle with a verified in-game formation."""
import re

import cv2
import numpy as np
from PIL import Image, ImageOps
from src.core.ocr import create_ocr

from src.core.path_helper import get_resource_path
from src.strategy.anchor_verifier import AnchorVerifier
from src.strategy.auto_party_assembler import to_stage_image
from src.strategy.manual_simulation import ManualSimulation
from src.strategy.screen_detector import ScreenDetector
from src.workflows.jp_arts_loop import JapaneseArtsLoop
from src.workflows.jp_combat import StageInput


class JapaneseManualBattle(StageInput):
    def __init__(self, combat, *, wide_hud=False):
        self.wide_hud = wide_hud
        self.combat = combat
        self.ctrl = combat.ctrl
        self.wait = JapaneseArtsLoop(combat).wait

    @staticmethod
    def difference(before, after, box):
        a = np.asarray(before.crop(box).convert("RGB"))
        b = np.asarray(after.crop(box).convert("RGB"))
        return cv2.absdiff(a, b).mean()

    def battle_support(self, frame, position):
        shift = 478 * (position - 3)
        area = frame.crop((1223+shift, 573, 1414+shift, 638))
        patch = np.asarray(area.convert("L"))
        return cv2.matchTemplate(patch, self.combat.templates["battle_support"], cv2.TM_CCOEFF_NORMED).max() > .83

    def swap(self, outgoing, incoming, *, support_out=False, support_in=False):
        c = self.combat
        front = c.frame()
        if not AnchorVerifier.is_master_skill_panel_open(front):
            self.click_stage(1790, 470, delay_after=.4)
        self.wait(lambda f: AnchorVerifier.is_master_skill_panel_open(f)
                  and AnchorVerifier.is_master_skill_ready(f, 3), "换人技能未就绪", 6)
        self.click_stage(1624, 467, delay_after=.4)
        dialog = self.wait(lambda f: c.matches(f, "order_title") and c.matches(f, "order_button"),
                           "未确认换人窗口", 8)
        for position in (outgoing, incoming):
            self.click_stage(210 + 300 * (position - 1), 530, delay_after=.35)
        selected = c.frame()
        if not c.matches(selected, "order_title"):
            raise RuntimeError("换人窗口已关闭")
        for position in (outgoing, incoming):
            x = 210 + 300 * (position - 1)
            if self.difference(dialog, selected, (x-52, 267, x+52, 360)) < 10:
                raise RuntimeError(f"未确认换人栏位 {position} 已选中")
        self.click_stage(960, 940, delay_after=.5)
        x = 480 * (outgoing - 1)

        def replaced(frame):
            if not c.command_ready(frame):
                return False
            if support_out or support_in:
                return self.battle_support(front, outgoing) == support_out and self.battle_support(frame, outgoing) == support_in
            return self.difference(front, frame, (x+75, 658, x+358, 733)) > 21

        self.wait(replaced, "换人后未确认前排成员变化", 23)
        print(f"实机确认换人：{outgoing} 号位换入 {incoming} 号位", flush=True)

    def wait_for_charges(self, *positions):
        c = self.combat
        charges = {}

        def charge_readable(frame):
            if not c.command_ready(frame):
                return False
            charges.clear()
            charges.update(c.read_charges(frame,positions) if self.wide_hud else ScreenDetector.read_servant_np_percentages(frame, slots=positions))
            return all(position in charges for position in positions)

        self.wait(charge_readable, f"未能读取 {positions} 号位的 NP", 10)
        if any(percent < 100 for percent in charges.values()):
            raise RuntimeError(f"宝具未就绪：{charges}")
        return charges

    def attack(self, *positions):
        if not 1 <= len(positions) <= 3 or len(set(positions)) != len(positions) or any(
            position not in (1, 2, 3) for position in positions
        ):
            raise ValueError(f"宝具卡序需要 1 至 3 个不同的前排槽位：{positions}")
        c = self.combat
        charges = self.wait_for_charges(*positions)
        if self.wide_hud:
            c.click_combat_button("attack",1690,906,.8)
        else:
            self.click_stage(1690, 906, delay_after=.8)
        cards = self.wait(c.card_screen, "未确认指令卡页面", 8)
        position = positions[0]
        x = (610, 960, 1310)[position - 1]
        self.click_stage(x, 314, delay_after=.35)
        self.wait(lambda f: self.first_np_marked(f, position), f"{position} 号位宝具未确认放在首卡", 6)
        self.finish_np_chain(cards,positions)
        print(f"宝具卡序已确认：{positions}，NP：{charges}", flush=True)

    def finish_np_chain(self,cards,positions,*,second_selected=False):
        c = self.combat
        position = positions[0]
        if len(positions) >= 2:
            second_position = positions[1]
            if not second_selected:
                self.click_stage((610, 960, 1310)[second_position - 1], 314, delay_after=.35)
            self.wait(lambda f: self.first_np_marked(f, position) and self.second_np_marked(f, second_position),
                      f"宝具连锁卡序未确认：{positions}", 6)
        if len(positions) == 3:
            self.click_stage((610, 960, 1310)[positions[2] - 1], 314, delay_after=.35)
            self.wait(lambda f: not c.card_screen(f), "第三张宝具选卡后未进入攻击", 12)
        else:
            colors = AnchorVerifier.detect_command_card_colors(cards)
            by_color = sorted(zip(colors, (196, 578, 960, 1345, 1725)), key=lambda pair: pair[0] != "Arts")
            for _, card_x in by_color[:3 - len(positions)]:
                self.click_stage(card_x, 742, delay_after=.35)

    def first_np_marked(self, frame, position):
        x = (610, 960, 1310)[position - 1]
        if self.wide_hud:
            area = np.asarray(frame.crop((x-120,150,x+120,430)).convert("L"))
            return cv2.matchTemplate(area,self.combat.templates["first_np_selected"],cv2.TM_CCOEFF_NORMED).max() >= .87
        return AnchorVerifier.first_np_marked(frame,position,self.combat.templates["first_np_selected"])

    def second_np_marked(self, frame, position):
        x = (610, 960, 1310)[position - 1]
        if self.wide_hud:
            area = np.asarray(frame.crop((x-120,150,x+120,430)).convert("L"))
            return cv2.matchTemplate(area,self.combat.templates["second_np_selected"],cv2.TM_CCOEFF_NORMED).max() >= .87
        ink = (self.combat.templates["second_np_selected"] > 218).astype("uint8")
        area = np.asarray(frame.crop((x-76, 228, x+52, 355)).convert("L"))
        return cv2.matchTemplate((area > 204).astype("uint8"), ink, cv2.TM_CCOEFF_NORMED).max() > .78

    def attack_facecards(self):
        self.click_stage(1690, 906, delay_after=.8)
        cards = self.wait(self.combat.card_screen, "未确认指令卡页面", 8)
        colors = AnchorVerifier.detect_command_card_colors(cards)
        priority = ("Arts", "Buster", "Quick")
        positions = zip(colors, (196, 578, 960, 1345, 1725), strict=True)
        for _, x in sorted(positions, key=lambda card: priority.index(card[0]))[:3]:
            self.click_stage(x, 742, delay_after=.35)
        self.wait(lambda f: not self.combat.card_screen(f), "选卡后未进入攻击", 12)

    def cast_master_skill(self, skill, target=None):
        c = self.combat
        frame = self.wait(c.command_ready, "御主技能需要战斗指令界面", 8)
        if not AnchorVerifier.is_master_skill_panel_open(frame):
            self.click_stage(1790, 470, delay_after=.4)
        self.wait(lambda f: AnchorVerifier.is_master_skill_ready(f, skill), f"御主技能 {skill} 未就绪", 6)
        self.click_stage((1360, 1490, 1610)[skill - 1], 470, delay_after=.4)
        selected = reopened = False

        def cooled(frame):
            nonlocal selected, reopened
            if c.matches(frame, "skill_target"):
                if target not in (1, 2, 3):
                    raise RuntimeError(f"御主技能 {skill} 需要明确目标")
                if not selected:
                    self.click_stage((492, 960, 1428)[target - 1], 555, delay_after=.4)
                    selected = True
            elif AnchorVerifier.is_master_skill_panel_open(frame):
                return not AnchorVerifier.is_master_skill_ready(frame, skill)
            elif not reopened and c.command_ready(frame):
                self.click_stage(1790, 470, delay_after=.4)
                reopened = True
            return False

        self.wait(cooled, f"未确认御主技能 {skill} 进入冷却", 16)

    def execute(self, plan, account, formation, *, strict_simulation: bool = True):
        # ManualTurn enforces a skill prefix and a single valid attack chain.
        steps = self.prepare(plan, account, formation, strict_simulation=strict_simulation)
        c = self.combat
        order = list(range(1, len(plan.party) + 1))
        waves = steps[-1]["wave"]
        repeated_wave = len(steps) != waves
        turn_ocr = create_ocr(rec_model_path=str(get_resource_path("data/jp_battle_ui/japan_rec.onnx"))) if repeated_wave else None
        for step, turn in zip(steps, plan.turns, strict=True):
            self.wait_for_wave(step["wave"], waves, turn=step["turn"], turn_ocr=turn_ocr)
            positions = []
            for action in turn.actions:
                if action.kind == "np":
                    positions.append(order.index(action.actor) + 1)
                elif action.kind == "facecards":
                    self.attack_facecards()
                else:
                    self.apply_action(plan, order, action)
            if positions:
                self.attack(*positions)
        self.wait(lambda f: c.matches(f, "bond") or c.matches(f, "exp")
                  or (c.matches(f, "loot") and c.matches(f, "next")), "未确认通关结算", 110)
        print(f"实机通关 {plan.quest_id}", flush=True)

    def prepare(self, plan, account, formation, *, strict_simulation: bool = True):
        if account.region != "JP" or not plan.quest_id.startswith("atlas_jp_") or "@phase=" not in plan.quest_id:
            raise ValueError("需要日服账号和明确的关卡阶段")
        simulation = ManualSimulation().run(plan, account)
        if simulation["battle_errors"] or simulation["failure"] or (strict_simulation and not simulation["passed"]):
            raise RuntimeError(f"{plan.quest_id}：{simulation['message']} {simulation['battle_errors']}")
        steps = simulation["steps"]
        if len(steps) != len(plan.turns):
            raise ValueError("模拟的实际回合数与实机方案不一致")
        if not simulation["passed"]:
            wave = 1
            for turn_number, step in enumerate(steps, 1):
                if (step["turn"] != turn_number or step["wave"] != wave
                        or step["wave_after"] not in (wave, wave + 1)):
                    raise RuntimeError("模拟回合或波次不连续")
                wave = step["wave_after"]
            if steps[-1]["wave"] != simulation["wave_count"] or not simulation["remaining_enemies"]:
                raise RuntimeError("未确认已执行最后一波且仅剩伤害不足")
            print(f"{plan.quest_id} 模拟已执行所有回合，末波仍有敌人存活，按冠位战方案继续", flush=True)
        formation = to_stage_image(formation)
        c = self.combat
        # Reference is an inspected formation screen for this exact plan.
        boxes = [(x, top, x + 245, bottom)
                 for x in (63, 366, 669, 994, 1292, 1594)[:len(plan.party)]
                 for top, bottom in ((326, 598), (660, 773))]
        boxes.append((30, 972, 100, 1042))
        if not c.matches(formation, "party_title"):
            raise ValueError("编队参考图必须来自游戏的出击确认页")
        self.wait(lambda f: c.matches(f, "party_title")
                  and all(self.difference(formation, f, box) < 18 for box in boxes),
                  "实机编队与已核对的出击确认图不一致", 10)
        print(f"{plan.quest_id} 已核对模拟步骤及出击编队", flush=True)
        self.click_stage(1750, 1005, delay_after=1)
        return steps

    def wait_for_wave(self, wave, total, *, turn=None, turn_ocr=None):
        c = self.combat

        def wave_ready(frame):
            if c.command_ready(frame):
                return (ScreenDetector.read_battle_counter(frame) == (wave, total)
                        and (turn_ocr is None or self.read_turn(frame, turn_ocr) == turn))
            route = c.navigation(frame, "interlude")
            if route and route[0] in ("story", "story_confirm"):
                self.click_stage(*route[1:], delay_after=1)
            return False

        expected = f"第 {wave} 波" if turn_ocr is None else f"第 {wave} 波、第 {turn} 回合"
        return self.wait(wave_ready, f"未确认{expected}指令界面", 100)

    @staticmethod
    def read_turn(frame, ocr):
        white = np.asarray(frame.crop((1315, 120, 1479, 162)).convert("RGB")).min(axis=2)
        masks = [ImageOps.expand(Image.fromarray((white > limit).astype("uint8") * 255), (10, 5)).convert("RGB")
                 for limit in (160, 190)]
        readings, _ = ocr.text_recognizer([np.asarray(mask) for mask in masks])
        digits = [re.fullmatch(r"([1-9]\d?)\s*[タ夕][ー一-]?ン", value.strip())
                  for value, score in readings if score >= .45]
        if len(digits) == 2 and all(digits) and digits[0][1] == digits[1][1]:
            return int(digits[0][1])
        return None

    def apply_action(self, plan, order, action):
        target = order.index(action.target) + 1 if action.target is not None else None
        if action.kind == "skill":
            self.combat.use_servant_skill(order.index(action.actor) + 1, action.skill, target)
        elif action.swap:
            out, inc = (order.index(logical) for logical in action.swap)
            self.swap(out + 1, inc + 1, support_out=plan.party[order[out]-1].source == "support",
                      support_in=plan.party[order[inc]-1].source == "support")
            order[out], order[inc] = order[inc], order[out]
        elif action.kind == "master":
            self.cast_master_skill(action.skill, target)
        else:
            raise ValueError(f"不支持的日服实机行动：{action.kind}")

    def settle(self):
        c = self.combat

        def returned(frame):
            if any(c.matches(frame, name) for name in ("rank_title", "interlude", "quest_list_close")):
                return True
            if c.matches(frame, "loot") and c.matches(frame, "next"):
                self.click_stage(1650, 960, delay_after=2)
                return True
            route = c.navigation(frame, "interlude")
            if route and route[0] in ("results", "finish_guest", "story", "story_confirm", "profile_updated",
                                      "quest_unlocked", "follow_unlocked_interlude", "ce_reward"):
                self.click_stage(*route[1:], delay_after=1.3)
            return False

        self.wait(returned, "通关后未确认返回任务列表", 105)
