"""Run verified stages from the Japanese rank-up and interlude lists."""
import re
import time
import unicodedata

import cv2
import numpy as np
from PIL import Image
from src.core.ocr import create_ocr

from src.core.task_scope import battle_cleared
from src.core.path_helper import get_resource_path
from src.strategy.laplace import PublicData
from src.strategy.quest_catalog import quest_bindings
from src.workflows.jp_arts_loop import JapaneseArtsLoop


def normalize_title(text):
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\s()\[\]〔〕「」]", "", text).rstrip("。")


def title_matches(observed, title):
    # The recognizer sometimes omits the small Roman numeral. The caller also
    # requires a unique match with the full number of phase arrows.
    without_numeral = re.sub(r"\s+[ⅠⅡⅢⅣⅤ]+$", "", title)
    canonical = normalize_title(title)
    if canonical == "強化クエスト諸葛孔明エルメロイII世":
        # In the compact rank-up label the strokes of II can merge.
        return observed in (canonical, "強化クエスト諸葛孔明エルメロイI世")
    if canonical == "強化クエスト長尾景虎":
        return observed in (canonical, "強化クエスト長尾景尻")
    return observed in (canonical, normalize_title(without_numeral))


def roman_suffix(highlights, columns):
    gaps = np.flatnonzero(np.diff(columns) > 12)
    if not len(gaps):
        return ""
    suffix = highlights[:, columns[gaps[-1] + 1]:columns[-1] + 1]
    components = cv2.connectedComponentsWithStats(suffix.astype("uint8"))[2][1:]
    strokes = [stat for stat in components if stat[4] >= 18]
    if 1 <= len(strokes) <= 3 and all(3 <= w <= 6 and 17 <= h <= 29 for _, _, w, h, _ in strokes):
        return "ⅠⅡⅢ"[len(strokes) - 1]
    return ""


class JapaneseCampaign:
    def __init__(self, combat, account, mode, gold_apples, *, ce_id=9406580):
        self.combat = combat
        self.ctrl = combat.ctrl
        self.account = account
        self.mode = mode
        self.gold_apples = gold_apples
        self.loop = JapaneseArtsLoop(combat, ce_id=ce_id)
        self.data = PublicData()
        self.entries = {
            key: entry for key, entry in quest_bindings("JP").items()
            if (entry["name"].startswith("強化クエスト") if mode == "rank" else entry["kind"] == "friendship")
        }
        model = get_resource_path("data/jp_battle_ui/japan_rec.onnx")
        self.ocr = create_ocr(rec_model_path=str(model))
        with Image.open(get_resource_path("data/jp_battle_ui/quest_progress.png")) as image:
            self.progress_label = np.array(image.convert("L"))
        self.rank_title_templates = []
        if mode == "rank":
            for name, asset in (("強化クエスト 哪吒", "nezha_rank_title.png"),
                                ("強化クエスト 哪吒 2", "nezha_rank_2_title.png")):
                with Image.open(get_resource_path(f"data/jp_battle_ui/{asset}")) as image:
                    template = np.array(image.convert("L"))
                right_edge = np.flatnonzero((template > 0).sum(axis=0) > 2)[-1]
                self.rank_title_templates.append((name, right_edge, template))

    def recommended_level(self, pixels, y):
        crop = pixels[y-64:y-34, 1682:1766]
        readings, _ = self.ocr.text_recognizer([cv2.resize(crop, None, fx=scale, fy=scale) for scale in (2, 3)])
        levels = [re.fullmatch(r"[L1][vV]?\.{1,2}(\d{1,3})", value.strip())
                  for value, score in readings if score >= .60]
        if len(levels) != 2 or not all(levels) or levels[0][1] != levels[1][1]:
            raise RuntimeError("同名关卡的推荐等级未能确认")
        return levels[0][1]

    def read_title(self, title, highlights, columns, y):
        for name, right_edge, template in self.rank_title_templates:
            if abs(columns[-1] - right_edge) <= 3:
                ink = highlights[:, :template.shape[1]].astype("uint8") * 255
                if cv2.matchTemplate(ink, template, cv2.TM_CCOEFF_NORMED)[0, 0] >= .90:
                    return name
        crop = title[:, :columns[-1] + 20]
        gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        ink = cv2.cvtColor((gray > 200).astype("uint8") * 255, cv2.COLOR_GRAY2RGB)
        ink = cv2.copyMakeBorder(ink, 8, 8, 12, 12, cv2.BORDER_CONSTANT)
        readings, _ = self.ocr.text_recognizer([crop, ink])
        recognized, score = readings[0]
        contrast_title, contrast_score = readings[1]
        agrees = (score >= .62 and contrast_score >= .62
                  and normalize_title(recognized) == normalize_title(contrast_title))
        if score < .80 and not agrees:
            raise RuntimeError(f"日服关卡标题识别置信度不足，列表位置 y={y}")
        return recognized

    def read_row(self, frame):
        pixels = np.asarray(frame.convert("RGB"))
        strip = cv2.cvtColor(pixels[235:951, 1362:1535], cv2.COLOR_RGB2GRAY)
        scores = cv2.matchTemplate(strip, self.progress_label, cv2.TM_CCOEFF_NORMED)
        for offset in np.flatnonzero(np.max(scores, axis=1) >= .94):
            y = 235 + int(offset)
            r, g, b = np.moveaxis(pixels[y+18:y+93, 1351:1572].astype(int), 2, 0)
            blue = (b > 150) & (b - r > 45)
            grey = (r < 151) & (g < 151) & (b < 151)
            # Stage arrows have fixed horizontal spacing. Reject other shapes such as ∞.
            arrows = []
            for mask, cleared in ((blue, True), (grey, False)):
                components = cv2.connectedComponentsWithStats(mask.astype("uint8"))[2]
                for x, _, w, h, area in components:
                    if 42 <= w <= 54 and 56 <= h <= 75 and 1200 <= area <= 2400:
                        arrows.append((x + w, cleared))
            arrows.sort()
            if not arrows or all(cleared for _, cleared in arrows):
                continue
            if not 42 <= arrows[0][0] <= 61 or any(
                not 35 <= right[0] - left[0] <= 45 for left, right in zip(arrows, arrows[1:])
            ):
                raise RuntimeError("关卡阶段箭头位置异常")
            completed = sum(cleared for _, cleared in arrows)
            if [cleared for _, cleared in arrows] != [True]*completed + [False]*(len(arrows)-completed):
                raise RuntimeError("关卡进度箭头顺序异常")
            title = pixels[y-78:y-43, 1164:1660]
            highlights = (title[:, :, 0] > 220) & (title[:, :, 1] > 180) & (title[:, :, 2] > 158)
            columns = np.flatnonzero(highlights.sum(axis=0) > 2)
            if not len(columns):
                raise RuntimeError("没有读到进度箭头对应的关卡标题")
            recognized_title = self.read_title(title, highlights, columns, y)
            observed = normalize_title(recognized_title)
            matches = [(key, entry) for key, entry in self.entries.items()
                       if len(entry["phases"]) == len(arrows)
                       and title_matches(observed, entry["name"])]
            if len(matches) > 1 and all(re.search(r"\s+[ⅠⅡⅢ]$", entry["name"]) for _, entry in matches):
                ordinal = roman_suffix(highlights, columns)
                matches = [(key, entry) for key, entry in matches if entry["name"][-1] == ordinal]
            if len(matches) > 1 and len({entry["recommend_lv"] for _, entry in matches}) > 1:
                level = self.recommended_level(pixels, y)
                matches = [(key, entry) for key, entry in matches if entry["recommend_lv"] == level]
            if len(matches) != 1:
                raise RuntimeError(f"关卡标题「{recognized_title}」和 {len(arrows)} 个阶段未唯一匹配目录")
            key, entry = matches[0]
            return f"{key}@phase={entry['phases'][completed]}", entry, y + 42
        return None

    def run(self):
        c = self.combat
        stage = None
        plan = None
        settled_stage = None
        apple_selected = False
        story_only = False
        last_input = time.monotonic()
        last_route = None
        route_since = last_input
        while time.monotonic() - last_input < 65:
            frame = c.frame()
            route = c.navigation(frame, self.mode)
            page = route[0] if route else None
            on_list = (c.matches(frame, "rank_title") if self.mode == "rank"
                       else c.matches(frame, "interlude") or page == "interlude_spot")
            if c.matches(frame, "loot") and c.matches(frame, "next"):
                self.ctrl.click(1650, 960, delay_after=2)
                print("日服战利品结算已确认", flush=True)
                if stage is not None:
                    battle_cleared()
                settled_stage = stage
                stage = plan = None
                story_only = False
            elif c.matches(frame, "support_title"):
                if plan is None:
                    raise RuntimeError("助战页缺少已模拟的关卡阶段，请从任务列表进入")
                self.loop.execute(plan, self.account)
                plan = None
            elif c.command_ready(frame) or c.card_screen(frame):
                raise RuntimeError("当前战斗缺少已模拟的连续任务方案")
            elif c.matches(frame, "ap_menu"):
                if not stage or not self.gold_apples or not c.matches(frame, "gold_item"):
                    raise RuntimeError("体力不足，当前无法确认已授权的黄金果实")
                self.ctrl.click(890, 489, delay_after=1)
                apple_selected = True
            elif apple_selected and c.matches(frame, "gold_confirm") and c.matches(frame, "gold_ok"):
                self.ctrl.click(1255, 845, delay_after=2)
                apple_selected = False
                print("已提交使用 1 个黄金果实", flush=True)
            elif on_list and (stage is None or story_only):
                # Wait for the return-to-list scroll and fade to settle before
                # interpreting progress labels or titles.
                list_box = (1164, 155, 1640, 929)
                time.sleep(.45)
                settled_frame = c.frame()
                delta = cv2.absdiff(np.asarray(frame.crop(list_box)), np.asarray(settled_frame.crop(list_box)))
                if delta.mean() > 1.5:
                    continue
                row = self.read_row(frame)
                if row:
                    next_stage, entry, _ = row
                    if next_stage == settled_stage:
                        raise RuntimeError(f"结算后关卡阶段没有推进：{settled_stage}")
                    if story_only and next_stage == stage:
                        if time.monotonic() - last_input > 12:
                            raise RuntimeError(f"剧情结束后未读取到阶段进度变化：{stage}")
                        time.sleep(.5)
                        continue
                    stage = next_stage
                    print(f"识别关卡 {stage} {entry['name']}", flush=True)
                    phase = int(stage.rsplit("=", 1)[1])
                    story_only = not self.data.get("JP", "quest", entry["id"], phase)["stages"]
                    if not story_only:
                        plan = self.loop.plan(stage, self.account)
                    confirmed_row = self.read_row(c.frame())
                    if confirmed_row is None or confirmed_row[0] != stage:
                        raise RuntimeError(f"模拟后关卡列表发生变化：{stage}")
                    self.ctrl.click(1390, confirmed_row[2], delay_after=1.5)
                elif page == "interlude_quick_link":
                    self.ctrl.click(*route[1:], delay_after=1.5)
                else:
                    raise RuntimeError("当前列表没有识别到可执行的关卡阶段")
            elif page in ("results", "finish_guest", "profile_updated", "follow_unlocked_interlude", "quest_unlocked",
                          "story", "story_confirm", "story_only"):
                if page == "story_only" and not story_only:
                    raise RuntimeError(f"资料与实机的剧情阶段不一致：{stage}")
                now = time.monotonic()
                if page != last_route:
                    route_since = now
                elif now - route_since > 60:
                    raise RuntimeError(f"日服页面未完成跳转：{page}")
                self.ctrl.click(*route[1:], delay_after=1.5)
                if page in ("profile_updated", "follow_unlocked_interlude"):
                    stage = plan = None
                    story_only = False
            elif page in ("required_party", "special_party_auto", "special_party_decide", "story_defeat_progress"):
                raise RuntimeError(f"关卡 {stage} 有特殊编队或剧情战机制，需要对应的模拟方案")
            else:
                time.sleep(.5)
                continue
            last_route = page
            last_input = time.monotonic()
        raise RuntimeError(f"日服连续任务未确认下一页面，最后阶段：{stage}")
