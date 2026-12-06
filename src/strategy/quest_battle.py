"""共享单关执行器：配队模拟、导航、编队与礼装、战斗、结算。"""
from typing import Any, Optional
import time

from PIL import Image
from src.strategy.auto_party_assembler import deployment_slots, to_stage_image

from src.core.task_scope import battle_cleared
from src.strategy.screen_detector import GameScreen, ScreenDetector
from src.strategy.auto_team_builder import SERVANT_TACTICAL_DB
from src.strategy.quest_repeat import repeat_ap, repeat_buttons
from src.strategy.first_clear_replay import active_replay


class QuestBattleExecutor:
    """依赖感知引擎提供视觉/动作能力，不依赖日常、周常工作流。"""
    def __init__(self, engine):
        self.engine = engine
        self._pending_repeat = None

    def stage(self, value):
        callback = getattr(self.engine, "quest_progress_callback", None)
        if callback is not None:
            callback(value)

    def navigate(self, plan, war, spot, name):
        resource_check = getattr(self.engine, 'quest_resource_check', None)
        if resource_check is not None and not resource_check(plan):
            return False
        if getattr(plan, "kind", "free") == "daily":
            from src.strategy.quest_navigation import navigate_daily_quest
            return navigate_daily_quest(self.engine, plan.quest_id)
        if getattr(plan, 'kind', None) == 'friendship':
            from src.strategy.quest_catalog import quest_binding
            from src.strategy import rank_up
            rank_up.inspect(self.engine, quest_binding(plan.quest_id), enter_phase=plan.phase, expected_cost=plan.ap_per_run)
            return True
        if getattr(plan,'kind','free')=='event':
            from src.strategy.event_navigation import resolve_spot
            from src.strategy.quest_catalog import quest_binding
            entry=quest_binding(plan.quest_id)
            from src.strategy import rank_up
            if entry is not None and rank_up.is_rank(entry):
                rec = self.engine.current_recommendation
                expected = plan.ap_per_run if getattr(plan,'first_clear',False) or rec is None else rec.laplace['quest_ap']
                rank_up.inspect(self.engine,entry,enter_phase=plan.phase,expected_cost=expected)
                return True
            if entry is not None:
                spot=resolve_spot(entry)['spot']
        if getattr(plan,'first_clear',False):
            from src.strategy.first_clear_progress import inspect_free_quest
            from src.strategy.quest_catalog import quest_binding
            try:
                observation=inspect_free_quest(self.engine,plan.quest_id,quest_binding(plan.quest_id))
                if observation['completed'] or observation['next_phase']!=plan.phase:
                    raise ValueError('出击前实机阶段发生变化')
                nominal=self.engine.current_recommendation.laplace['quest_ap']
                if not 0<=observation['card_ap']<=nominal or observation['card_ap']!=plan.ap_per_run:
                    raise ValueError('出击前AP消耗与首通计划不一致')
                if observation['available_ap'] is None or observation['available_ap']<observation['card_ap']:
                    raise ValueError('出击前体力不足或无法确认')
                # 实机已核对的活动AP折扣不影响战斗模拟，只用于卡片身份核对。
                self.engine.current_recommendation.laplace['quest_ap']=observation['card_ap']
            except (ValueError,RuntimeError) as exc:
                self.engine.log(f'[首通出击停止] {exc}')
                return False
        elif resource_check is None and isinstance(getattr(plan, 'game_id', None), int):
            from src.strategy.quest_resources import inspect_battle_quest
            try:
                inspect_battle_quest(self.engine, plan)
            except (ValueError, RuntimeError) as exc:
                self.engine.log(f'[关卡出击停止] {exc}')
                return False
        return self.engine.navigate_to_free_quest(war, spot, name)

    def prepare(self, plan):
        from src.strategy.quest_simulation import prepare_quest
        return prepare_quest(self.engine, plan)

    def _close_continue(self, position):
        engine = self.engine
        engine.ctrl.click(*position, delay_after=2.0)
        for _ in range(6):
            if engine.is_cancelled():
                return False
            screen, _ = engine.get_current_screen()
            if screen in (GameScreen.REGIONAL_MAP, GameScreen.MAIN_MENU, GameScreen.MAIN_RECORD, GameScreen.CHALDEA_GATE):
                return True
            time.sleep(1.0)
        engine.log('[关卡停止] 未确认离开连续出击弹窗。')
        return False

    def run(
        self,
        plan: Any,
        cancel_event: Optional[Any] = None,
        *, prepared: bool = False, repeat_next: bool = False, repeat_resources=None,
    ) -> bool:
        """
        响应式关卡单站执行器:
        每一步先感知当前界面，若是 SUPPORT_SELECT / PARTY_CONFIRM / BATTLE_COMBAT 则闭环执行 3T 战斗与连续出击；
        若在主大厅/地图且未进入关卡，则智能提示用户或寻找关卡卡片，杜绝任何屏幕盲点！
        """
        engine = self.engine
        runs_needed = getattr(plan, "runs", 1)
        replay = active_replay(engine.ctrl)
        spot_name = getattr(plan, "spot", "")
        war_name = getattr(plan, "war", "")
        quest_name = getattr(plan, "name", "")

        cleared_runs = 0
        max_steps = 300
        step_count = 0
        guidance_logged = False
        engine.last_weekly_clears = 0
        engine.last_quest_clears = 0
        engine.last_quest_started = False
        engine.battle_result_counted = False
        battle_authorized = False
        battle_started = False
        expired_support_retries = 0
        first_clear_submitted = False
        pending_repeat = self._pending_repeat
        self._pending_repeat = None

        def cancelled():
            return engine.is_cancelled() or (cancel_event is not None and cancel_event.is_set())

        if runs_needed <= 0 or cancelled():
            return False

        engine.log(f">>> [响应式关卡站点] 启动执行: [{war_name}] {spot_name} - {quest_name} (需完成 {runs_needed} 场)")

        party_assembled_for_station = False
        quest_id = getattr(plan, "quest_id", "")
        if prepared:
            rec = engine.current_recommendation
            if rec is None or rec.target_quest_id != quest_id or not engine._ensure_laplace():
                engine.log('[关卡停止] 预览方案与目标关卡不一致或校验失效。')
                return False
        elif not self.prepare(plan):
            return False
        validated_quest = engine.current_recommendation.laplace
        constantine_phase = validated_quest['phase'] if validated_quest.get('quest_id') == 91404701 else None
        quest_name = validated_quest.get("quest_name", quest_name)
        spot_name = validated_quest.get("spot", spot_name)

        repeat_key = (quest_id, getattr(plan, 'phase', None))
        continuing = False
        next_screen = None
        if pending_repeat is not None:
            previous_key, previous_strategy = pending_repeat
            if previous_key != repeat_key or repeat_resources is None:
                engine.log('[关卡停止] 待连续出击的关卡与本轮目标不一致。')
                return False
            image = engine.ctrl.screencap(force_fresh=True)
            if image.size != (1920, 1080):
                image = image.resize((1920, 1080))
            buttons = repeat_buttons(ScreenDetector.run_ocr(image))
            if buttons is None:
                engine.log('[关卡停止] 上一场的连续出击确认框已变化。')
                return False
            close_pos, repeat_pos = buttons
            ap = repeat_ap(image)
            if previous_strategy is engine.current_recommendation.strategy and ap is not None and repeat_resources(plan, *ap):
                if cancelled():
                    return False
                engine.quest_start_callback(plan)
                first_clear_submitted = continuing = True
                engine.log('[连续出击] 已核对 AP，沿用上一场编队并重新选择助战。')
                engine.ctrl.click(*repeat_pos, delay_after=2.2)
                for _ in range(6):
                    if cancelled():
                        return False
                    screen, details = engine.get_current_screen()
                    if screen == GameScreen.SUPPORT_SELECT:
                        next_screen = (screen, details)
                        break
                    if screen not in (GameScreen.CONTINUE_QUEST, GameScreen.LOADING, GameScreen.UNKNOWN):
                        break
                    time.sleep(1.0)
                if next_screen is None:
                    engine.log('[关卡停止] 点击连续出击后未确认助战页。')
                    return False
            else:
                engine.log('[连续出击] 回关卡卡片重新核对出击条件。')
                if cancelled() or not self._close_continue(close_pos):
                    return False

        if not continuing:
            self.stage("navigating")
            if not self.navigate(plan, war_name, spot_name, quest_name):
                engine.log("[关卡停止] 未确认目标关卡导航成功。")
                return False

        while step_count < max_steps:
            step_count += 1
            if cancelled():
                engine.log("[任务中断] 接收到用户停止指令，退出关卡执行！")
                return False

            screen, details = next_screen or engine.get_current_screen()
            next_screen = None
            all_text_str = " ".join(details.get("all_texts", []))

            if screen == GameScreen.BATTLE_DEFEAT:
                engine.log("[关卡停止] 当前战斗失败，保留续关界面。")
                return False

            if screen == GameScreen.SUPPORT_UNAVAILABLE:
                if (not battle_started and not cleared_runs and expired_support_retries < 2
                        and getattr(plan,'first_clear',False)
                        and (war_name == '强化关卡' or
                             (plan.kind == 'friendship' and validated_quest['account_region'] == 'CN'))):
                    dismiss = ScreenDetector.find_text_coordinate(details.get('ocr_results', []),'退出',(650,680,1270,980))
                    if dismiss and not cancelled():
                        expired_support_retries += 1
                        engine.log(f'[首通助战] 所选助战已失效，重新登录并复核【{quest_name}】'
                                   f'原阶段和 AP，第 {expired_support_retries}/2 次重选。')
                        engine.ctrl.click(*dismiss,delay_after=3)
                        if not self.navigate(plan,war_name,spot_name,quest_name):
                            return False
                        battle_authorized = first_clear_submitted = party_assembled_for_station = False
                        engine.last_quest_started = False
                        continue
                engine.log("[出击停止] 所选助战已失效，请退出提示并重新选择助战。")
                return False
            if getattr(plan, 'kind', None) == 'friendship':
                from src.strategy.interlude import handle_narrative
                if handle_narrative(engine, details, plan, allow_reward=cleared_runs >= runs_needed):
                    continue
            if screen == GameScreen.UNKNOWN and "跳过" in all_text_str and any(t in all_text_str for t in ("记录", "自动")):
                engine.log("[关卡停止] 检测到非预期剧情界面，保留现场，不自动跳过或继续刷本。")
                return False

            # 小贴士会介绍“全灭状态的复活”和AP恢复，不能作为失败证据。
            if screen != GameScreen.LOADING and any(t in all_text_str for t in ["补充AP", "行动力恢复", "恢复行动力", "AP不足", "战斗失败", "全军覆没", "全灭", "败北"]):
                engine.log("[关卡停止] AP不足或战斗失败；保留已确认场次，不补记通关。")
                return False

            if cleared_runs >= runs_needed:
                # 严格闭环要求：必须等战斗结算彻底完成，且画面已脱离结算/连续出击（处于地图或大厅）时才允许退出！
                if getattr(plan, 'kind', None) == 'friendship':
                    from src.strategy.rank_up import rank_list, words, interlude_return
                    items = words(details['ocr_results'])
                    if rank_list(items, '幕间物语') or interlude_return(items):
                        return True
                elif war_name == '强化关卡':
                    from src.strategy.rank_up import rank_list, words
                    reward_text = ''.join(all_text_str.split())
                    if any(s in reward_text for s in ('技能获得强化','宝具获得强化','SKILLPOWERUP','NPPOWERUP')):
                        folder = getattr(engine, 'first_clear_observation_dir', None)
                        if folder and screen == GameScreen.BATTLE_RESULT:
                            folder.mkdir(parents=True, exist_ok=True)
                            engine._last_screen_image.save(folder / f'{plan.game_id}_phase{plan.phase}_reward.png')
                            engine.log(f'[强化结算] {all_text_str}')
                    if rank_list(words(details.get('ocr_results', []))):
                        engine.log('[强化战斗结算] 已确认战斗胜利并返回强化任务列表。')
                        return True
                elif screen in [GameScreen.REGIONAL_MAP, GameScreen.MAIN_MENU, GameScreen.MAIN_RECORD, GameScreen.CHALDEA_GATE]:
                    engine.log(f"√ [站点达成] [{war_name}] {spot_name} 全部 {runs_needed} 场战斗已圆满完成并返回地图！")
                    return True
                # 若仍在结算界面或连续出击弹窗中，继续向下交由 BATTLE_RESULT / CONTINUE_QUEST 处理推进

            # 1. 背包满拦截
            if screen == GameScreen.INVENTORY_FULL:
                close_pos = details.get("close_coord") or (960, 845)
                engine.log("【出击阻断】检测到背包已满，关闭弹窗并终止本站...")
                engine.ctrl.click(close_pos[0], close_pos[1], delay_after=1.5)
                return False

            if '好友申请' in all_text_str and (battle_started or engine.battle_result_counted):
                ocr_res = details.get('ocr_results', [])
                reject = (ScreenDetector.find_text_coordinate(ocr_res, '不申请', (240, 800, 850, 1030))
                          or ScreenDetector.find_text_coordinate(ocr_res, '结束', (240, 800, 850, 1030)))
                if reject is None:
                    engine.log('[关卡停止] 未确认好友申请页的结束按钮。')
                    return False
                engine.ctrl.click(*reject, delay_after=1.5)
                continue

            # 2. 弹窗/子界面遮罩关闭
            # 弹窗/编制恢复弹窗快速关闭
            if screen in [GameScreen.POPUP_DIALOG, GameScreen.ANNOUNCEMENT, GameScreen.DAVINCI_WORKSHOP, GameScreen.CRAFT_ESSENCE_SELECT] or any(k in all_text_str for k in ["取消队伍编制", "恢复成变更前的状态", "请选择想要执行的项目"]):
                if "恢复成变更前的状态" in all_text_str or "取消队伍编制" in all_text_str:
                    confirm_btn = ScreenDetector.find_text_coordinate(details.get("ocr_results", []), "决定", region=(920, 800, 1550, 1080)) or (1256, 954)
                    engine.log(f"  [编制弹窗] 检测到取消编制确认框，点击【决定】({confirm_btn})...")
                    engine.ctrl.click(confirm_btn[0], confirm_btn[1], delay_after=1.8)
                    continue
                if "请选择想要执行的项目" in all_text_str:
                    cancel_btn = ScreenDetector.find_text_coordinate(details.get("ocr_results", []), "取消", region=(800, 750, 1200, 950)) or (960, 850)
                    engine.log(f"  [编成弹窗] 检测到编成菜单，点击【取消】({cancel_btn})...")
                    engine.ctrl.click(cancel_btn[0], cancel_btn[1], delay_after=1.5)
                    continue
                close_pos = (
                    details.get("close_coord")
                    or ScreenDetector.find_text_coordinate(details.get("ocr_results", []), "关闭", region=(0, 0, 420, 160))
                    or ScreenDetector.find_text_coordinate(details.get("ocr_results", []), "关闭")
                    or (960, 835)
                )
                engine.log(f"检测到弹窗或详情遮罩，点击【关闭】({close_pos})...")
                engine.ctrl.click(close_pos[0], close_pos[1], delay_after=1.5)
                continue

            # 3. 助战选择界面 (SUPPORT_SELECT)
            if screen == GameScreen.SUPPORT_SELECT:
                if continuing and battle_authorized:
                    engine.log('[关卡停止] 连续出击的助战选择已提交。')
                    return False
                guidance_logged = False
                ocr_res = details.get("ocr_results", [])
                expected_level = engine.current_recommendation.laplace.get("recommended_level") if engine.current_recommendation else None
                if expected_level is not None and not engine._support_quest_level_matches(ocr_res, expected_level):
                    # 限制关卡在同一表头轮播推荐等级和编制限制。
                    for _ in range(7):
                        if engine._support_quest_levels(ocr_res):
                            engine.log('[出击停止] 助战页显示了其他推荐等级，保留现场。')
                            return False
                        time.sleep(.6)
                        current, view = engine.get_current_screen()
                        if current != GameScreen.SUPPORT_SELECT or cancelled():
                            return False
                        ocr_res = view['ocr_results']
                        if engine._support_quest_level_matches(ocr_res, expected_level):
                            break
                    else:
                        engine.log("[出击停止] 助战页的推荐等级与目标关卡不符或无法确认，禁止进入编队。")
                        return False
                engine.log(f"当前处于【助战选择界面】，正在智能选择助战从者...")
                npc = engine.current_recommendation.laplace.get('npc_support') if engine.current_recommendation else None
                if npc and not engine.current_recommendation.laplace.get('npc_support_only'):
                    if not engine.party_assembler.select_event_guests(
                            engine.ctrl, engine.current_recommendation, engine.chaldea_parser,
                            engine.first_clear_observation_dir):
                        return False
                    continue
                sup_pos = engine.party_assembler.select_support_on_support_screen(
                    engine.ctrl,
                    engine.current_recommendation,
                    initial_ocr=ocr_res,
                )
                if sup_pos is None:
                    if not continuing and engine._replace_unavailable_rotation_support():
                        continue
                    engine.log("[出击停止] 未确认方案指定的助战。")
                    return False
                if cancelled():
                    return False
                if continuing:
                    battle_authorized = True
                    engine.current_combat_turn = 1
                    engine.party_slot_to_screen_slot = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}
                    engine.executed_waves.clear()
                    engine.failed_combat_skills.clear()
                    engine._last_combat_slot1_name = ""
                engine.ctrl.click(sup_pos[0], sup_pos[1], delay_after=2.5)
                # 严格闭环验证：确认助战选择生效，成功进入出击编队确认界面
                for _ in range(5):
                    post_sc, post_details = engine.get_current_screen()
                    if post_sc in [GameScreen.PARTY_CONFIRM, GameScreen.BATTLE_COMBAT] or (
                            continuing and post_sc in (GameScreen.LOADING, GameScreen.BATTLE_CARD_SELECT)):
                        engine.log(f"√ [闭环核验] 助战选择生效，已成功进入【{post_sc.value}】！")
                        next_screen = (post_sc, post_details)
                        break
                    time.sleep(1.0)
                continue

            # 4. 出击确认编队界面 (PARTY_CONFIRM)
            if screen == GameScreen.PARTY_CONFIRM:
                if continuing:
                    engine.log('[关卡停止] 连续出击后出现非预期编队确认，停止再次提交。')
                    return False
                self.stage("assembling")
                if not engine._ensure_laplace():
                    return False
                guidance_logged = False
                engine.log(">>> [编队确认] 当前处于【出击编队确认界面】...")

                # 若本站尚未完成换人组队，立即在实机界面自动将1号位换为对策打手、2/4号位换为核心辅助
                if engine.current_recommendation:
                    rec = engine.current_recommendation
                    engine.log(
                        f">>> [实机自动组队] 正在根据关卡敌方职阶调整出击阵容: "
                        f"1号位【{rec.slot1_dps}】({rec.slot1_class} {rec.slot1_affinity}x克制), "
                        f"2号位【{rec.slot2_support}】, 4号位【{rec.slot4_backline_support}】..."
                    )
                    assembled = engine.party_assembler.assemble_party_on_confirm_screen(
                        engine.ctrl,
                        rec=rec,
                        chaldea_parser=engine.chaldea_parser,
                    )
                    if not assembled:
                        engine.active_strategy = None
                        engine.log("[关卡停止] 编队未通过核验，不点击出击。")
                        return False
                    party_assembled_for_station = True

                self.stage("equipping")
                if not engine._ensure_craft_essences():
                    return False
                fresh_img = engine.ctrl.screencap(force_fresh=True)
                fresh_norm = fresh_img
                if isinstance(fresh_img, Image.Image) and fresh_img.size != (1920, 1080):
                    fresh_norm = fresh_img.resize((1920, 1080))
                fresh_ocr = ScreenDetector.run_ocr(fresh_norm)
                stage = to_stage_image(fresh_img) if isinstance(fresh_img, Image.Image) else fresh_img
                stage_ocr = fresh_ocr if stage is fresh_norm else ScreenDetector.run_ocr(stage)
                rec = engine.current_recommendation
                if rec and 'excluded_servant_id' in rec.laplace:
                    engine.party_assembler.verify_excluded_servant(stage, stage_ocr, rec)
                npc = rec.laplace.get('npc_support') if rec else None
                if npc and 'transformed_np' in npc:
                    engine.party_assembler.verify_transformed_party_guest(stage, stage_ocr, deployment_slots(rec)[3], npc)
                # 真实实机阵容识别与策略自适应匹配
                detected_party, detected_strat, team_logs = engine.detector.identify_party_from_screen(stage_ocr)
                for tl in team_logs:
                    engine.log(f"  [实机阵容感知] {tl}")

                slot1_is_recommended = False
                if rec and rec.slot1_dps:
                    # 检查 1 号位识别名称是否与推荐打手一致
                    if not rec.laplace.get("npc_support") and (rec.slot1_dps in detected_party.slot1_servant or detected_party.slot1_servant in rec.slot1_dps):
                        slot1_is_recommended = True
                    else:
                        dps_id = rec.slot1_svt_id or next(
                            (sid for sid, meta in SERVANT_TACTICAL_DB.items()
                             if meta.name == rec.slot1_dps or rec.slot1_dps in meta.name), None)
                        if dps_id:
                            m_ok, _ = engine.party_assembler.verify_slot_has_servant(fresh_img, deployment_slots(rec)[1], dps_id)
                            if m_ok:
                                slot1_is_recommended = True

                if rec and slot1_is_recommended:
                    engine.active_strategy = rec.strategy
                    engine.log(f"√ 实机打手与对策方案一致，锁定策略: 「{engine.active_strategy.name}」")
                else:
                    engine.active_strategy = None
                    engine.log("[Laplace 停止] 实机主核与计算阵容不一致，不切换为未经校验的策略。")
                    return False

                engine.current_combat_turn = 1
                engine.party_slot_to_screen_slot = deployment_slots(rec)
                engine.executed_waves.clear()
                engine.battle_result_counted = False
                engine.result_stall_count = 0

                start_pos = ScreenDetector.find_text_coordinate(fresh_ocr, "开始任务", region=(1250, 800, 1920, 1080)) or \
                            ScreenDetector.find_text_coordinate(fresh_ocr, "开始", region=(1250, 800, 1920, 1080)) or \
                            (1750, 940)
                engine.log(f"出击确认就绪，点击右下角金色【开始任务】大按钮: {start_pos}...")
                if (getattr(plan,'first_clear',False) or getattr(plan,'single_submission',False)) and first_clear_submitted:
                    engine.log('[出击停止] 本场已经提交过出击，未确认结果前不重复消耗AP。')
                    return False
                first_clear_submitted = True
                before_start = getattr(engine, 'quest_start_callback', None)
                if before_start is not None:
                    before_start(plan)
                engine.ctrl.click(start_pos[0], start_pos[1], delay_after=2.5)
                battle_authorized = True
                battle_started = False
                # 严格闭环验证：确认出击指令生效，画面进入过图加载或局内战斗
                for _ in range(6):
                    post_sc, post_details = engine.get_current_screen()
                    if post_sc in [GameScreen.LOADING, GameScreen.BATTLE_COMBAT, GameScreen.BATTLE_CARD_SELECT]:
                        engine.last_quest_started = True
                        if post_sc in [GameScreen.BATTLE_COMBAT, GameScreen.BATTLE_CARD_SELECT]:
                            battle_started = True
                        engine.log(f"√ [闭环核验] 出击指令生效，画面已成功进入【{post_sc.value}】！")
                        next_screen = (post_sc, post_details)
                        break
                    time.sleep(1.0)
                continue

            # 5. 加载中
            if screen == GameScreen.LOADING:
                time.sleep(2.0)
                continue

            # 6. 局内战斗中 (BATTLE_COMBAT)
            if screen == GameScreen.BATTLE_COMBAT:
                self.stage("fighting")
                if not battle_authorized:
                    engine.log("[关卡停止] 未确认本站出击操作，不能接管或计入其他战斗。")
                    return False
                battle_started = True
                guidance_logged = False
                engine.last_quest_started = True
                engine.result_stall_count = 0
                detected_wave = details.get("wave")
                if type(detected_wave) is not int or not 1 <= detected_wave <= 3:
                    engine.log("[战斗等待] 未确认当前波次，不默认第一波或执行技能。")
                    time.sleep(0.5)
                    continue
                if (engine.current_recommendation and engine.current_recommendation.laplace.get("passed")
                        and type(details.get("turn")) is not int):
                    engine.log("[战斗等待] 已验证方案需读清当前回合后再执行。")
                    time.sleep(.5)
                    continue
                detected_turn = details.get("turn") or engine.current_combat_turn
                np_map = details.get("np_percentages") or {}
                wave = detected_wave if (1 <= detected_wave <= 3) else min(3, engine.current_combat_turn)
                if constantine_phase == 2 and not engine.executed_waves:
                    from src.strategy.interlude import verify_constantine_hud
                    verify_constantine_hud(engine, validated_quest['steps'], 2, 1, detected_wave, detected_turn)
                if validated_quest.get('quest_id') == 912500602 and 'reinforcement_batches' in validated_quest:
                    counter = ScreenDetector.read_battle_counter(engine._last_screen_image)
                    if counter != (1, 1):
                        raise ValueError(f'梵高增援战需实机确认 1/1 波，实读 {counter}')
                gauges = validated_quest.get('gauge_hp')
                if 'enemy_forms' in validated_quest:
                    from src.strategy.interlude import verify_enemy_form, verify_mixed_gauge_front
                    evidence = verify_enemy_form(engine,validated_quest['enemy_forms'],detected_wave,detected_turn,
                                                 plan.game_id,plan.phase)
                    if detected_turn in (2,3):
                        verify_mixed_gauge_front(engine, engine.active_strategy.turns[detected_turn], validated_quest['party_hud_labels'],
                                                details['ocr_results'], evidence)
                    wave = detected_turn
                elif 'mixed_gauge_turns' in validated_quest:
                    from src.strategy.interlude import verify_mixed_gauge_turn, verify_mixed_gauge_front
                    evidence = verify_mixed_gauge_turn(engine, validated_quest['mixed_gauge_turns'], engine.current_combat_turn,
                                                       detected_wave, detected_turn, plan.game_id, plan.phase)
                    if detected_turn > 1 and validated_quest['mixed_gauge_turns'][detected_turn-2]['wave'] == detected_wave:
                        if 'party_hud_labels' not in validated_quest:
                            raise ValueError(f'已保存方案缺少第{detected_turn}回合从者身份依据，请人工接管；截图 {evidence}')
                        verify_mixed_gauge_front(engine, engine.active_strategy.turns[detected_turn], validated_quest['party_hud_labels'],
                                                details['ocr_results'], evidence)
                    wave = detected_turn
                elif 'turn_limit' in validated_quest:
                    steps = validated_quest['steps']
                    if (detected_turn != engine.current_combat_turn or not 1 <= detected_turn <= len(steps)
                            or detected_wave != steps[detected_turn-1]['wave']):
                        raise ValueError('实机波次或回合与延长回合模拟不符，保留战斗现场')
                    exact_batch = 'reinforcement_batches' in validated_quest
                    if exact_batch or 'mixed_boss_hp' in validated_quest or 'defeat_npc_id' in validated_quest or validated_quest['turn_limit'] > 9:
                        from src.strategy.interlude import verify_reinforcements
                        verify_reinforcements(steps, detected_turn, detected_wave, detected_turn, details['ocr_results'], engine=engine,
                                              first_hp_is_upper_bound='mixed_boss_hp' in validated_quest and detected_turn == 2,
                                              exact_batch=exact_batch)
                        if validated_quest['quest_id'] == 91201102 and steps[detected_turn-1].get('defeated_npc_id') == validated_quest['defeat_npc_id']:
                            from src.strategy.interlude import target_edison
                            target_edison(engine)
                    wave = detected_turn
                elif gauges:
                    from src.strategy.interlude import verify_gauge_turn
                    opening_hp = [step['enemies'][0]['hp'] for step in validated_quest['steps']]
                    followup_hp = (validated_quest['steps'][detected_turn-1].get('opening_hp_by_card_colors')
                                   if 1 <= detected_turn <= len(opening_hp) else None)
                    verify_gauge_turn(opening_hp, engine.current_combat_turn, wave, detected_turn, details['ocr_results'],
                                      image=engine._last_screen_image, followup_hp=followup_hp,
                                      card_colors=engine.ctrl.last_np_followup_colors if followup_hp is not None else ())
                    # 已验证的方案按回合索引。同一波破血条后执行下一回合的指令。
                    wave = detected_turn
                elif validated_quest.get('gauge_schedule'):
                    schedule = validated_quest['gauge_schedule']
                    if detected_turn != engine.current_combat_turn or not 1 <= detected_turn <= len(schedule):
                        raise ValueError('多波换血条回合与已验证方案不符')
                    expected = schedule[detected_turn-1]
                    if detected_wave != expected['wave']:
                        raise ValueError('多波换血条的实机波次与已验证方案不符')
                    if expected['hp'] is not None:
                        from src.strategy.interlude import verify_reinforcements
                        verify_reinforcements(validated_quest['steps'],detected_turn,detected_wave,detected_turn,details['ocr_results'],engine=engine)
                    wave = detected_turn
                if validated_quest.get('reinforcement') and 'turn_limit' not in validated_quest:
                    from src.strategy.interlude import verify_reinforcements
                    exact_batch = 'reinforcement_batches' in validated_quest
                    verify_reinforcements(validated_quest['steps'], engine.current_combat_turn, wave, detected_turn,
                                          details['ocr_results'], engine=engine, constantine_phase=constantine_phase,
                                          exact_batch=exact_batch)
                    wave = detected_turn
                is_extra_turn_in_wave = (wave in engine.executed_waves)
                if replay:
                    directive = engine.active_strategy.turns.get(wave) if engine.active_strategy else None
                    proof = engine.current_recommendation.laplace if engine.current_recommendation else {}
                    reused = proof.get("passed") and proof.get("reused_from_phase") == plan.phase - 1
                    if reused and replay.previous:
                        previous = replay.previous.get(wave)
                        if type(details.get("turn")) is not int:
                            engine.log("[首胜回放] 回合数未读清，重新取帧。")
                            continue
                        if (wave != len(engine.executed_waves) + 1 or
                                (previous and previous.turn != detected_turn)):
                            engine.log("[首胜回放停止] 实机波次或回合与首胜进度不符。")
                            return False
                    replay.begin_wave(wave, details.get("turn"), directive, reused, engine.party_slot_to_screen_slot)
                    if replay.reference:
                        engine.log(f"[首胜回放] 第{wave}波、第{detected_turn}回合与已通关记录一致，执行已验证动作。")

                combat_ocr = details.get("ocr_results", [])
                slot1_txt = " ".join([t for b, t, _ in combat_ocr if any(80 <= p[0] <= 480 and 920 <= p[1] <= 1080 for p in b)])
                if slot1_txt:
                    engine._last_combat_slot1_name = slot1_txt

                preferred_color = "Arts"
                if engine.current_recommendation and engine.current_recommendation.direction in ["Arts", "Buster", "Quick"]:
                    preferred_color = engine.current_recommendation.direction

                wave_total = len(validated_quest.get("waves") or []) or 3
                engine.log(
                    f"★ [局内战斗] Wave {detected_wave}/{wave_total} | 第 {detected_turn} 回合 | 实时 NP: 1号位={np_map.get(1, '?')}%, 2号位={np_map.get(2, '?')}%, 3号位={np_map.get(3, '?')}%"
                )

                # 释放技能前进行局内核验
                if engine.active_strategy and (wave not in engine.executed_waves) and (wave in engine.active_strategy.turns):
                    if wave == 1 and detected_turn == 1:
                        strat_name = engine.active_strategy.name
                        if "村正" in strat_name and ("赵云" in slot1_txt or "托内莉可" in slot1_txt or "梣" in slot1_txt or "阿尔托莉雅" in slot1_txt):
                            engine.log(f"★ [安全防护] 局内核验发现 1号位为【{slot1_txt.strip()}】，与原定策略「{strat_name}」不符，安全转入自适应通用模式，避免错放技能！")
                            engine.active_strategy = None
                        elif "摩根" in strat_name and ("赵云" in slot1_txt or "村正" in slot1_txt):
                            engine.log(f"★ [安全防护] 局内核验发现 1号位为【{slot1_txt.strip()}】，与原定策略「{strat_name}」不符，安全转入自适应通用模式！")
                            engine.active_strategy = None
                    engine.executed_waves.add(wave)
                    if engine.active_strategy is not None:
                        turn_data = engine.active_strategy.turns[wave]
                        engine.log(f"★ 执行「{engine.active_strategy.name}」第 {detected_turn} 回合技能时序（第 {detected_wave}/{wave_total} 波）...")
                        if engine._execute_turn_actions(turn_data, wave) is False:
                            engine.log("[Laplace 停止] 技能或换人未执行成功，不继续释放宝具。")
                            return False
                else:
                    engine.executed_waves.add(wave)

                # 动态冲浪与冷却恢复技能释放
                final_np1 = engine._combat_np_after_actions(
                    wave=wave,
                    is_extra_turn_in_wave=is_extra_turn_in_wave,
                    real_turn_num=detected_turn,
                    initial_np_map=np_map
                )
                if final_np1 is None:
                    return False

                # 宝具与选卡
                np_idx = 1
                if engine.active_strategy and wave in engine.active_strategy.turns:
                    turn = engine.active_strategy.turns[wave]
                    raw_np = turn.np_servant
                    np_idx = None if turn.attack_mode in ("facecards","charge_wait") else engine.party_slot_to_screen_slot.get(raw_np, raw_np)

                # 若当前主核 NP 未满 100%，检查场上是否有其他从者 NP >= 100% 可以开宝具直接清场
                if final_np1 < 100 and not (engine.current_recommendation and engine.current_recommendation.laplace.get("passed")):
                    alt_np = next((s for s in [3, 2] if np_map.get(s, 0) >= 100), None)
                    if alt_np:
                        engine.log(f"  [智能选核] 1号位 NP 未满 ({final_np1}%)，改由满充能的 {alt_np} 号位从者 (NP={np_map.get(alt_np)}%) 释放宝具！")
                        np_idx = alt_np

                engine.log("  [指令出击] 普通攻击（不点宝具）" if np_idx is None else f"  [指令出击] 释放 {np_idx} 号位宝具。")
                any_cards = (replay and replay.reference and np_idx is None and any(
                    step.get("wave") == wave and step.get("attack_mode") == "facecards"
                    and step.get("facecard_proof", {}).get("all_triples") is True
                    for step in proof.get("steps", [])))
                first_np = ({'first_np_region': validated_quest['account_region']}
                            if 'enemy_forms' in validated_quest and detected_turn in (2,3) else {})
                if engine.ctrl.select_attack_and_np(np_servant_idx=np_idx, preferred_color=None if any_cards else preferred_color,
                                                    allow_support_np=False, **first_np) is False:
                    return False

                if replay and replay.current:
                    replay.attack_started = time.monotonic()
                    if replay.reference:
                        replay.replayed_waves.append(wave)
                engine.current_combat_turn = detected_turn + 1
                if engine._wait_after_attack(max_wait=85.0, previous=(detected_wave, detected_turn)) is False:
                    return False
                continue

            # 7. 战斗选卡误入 (BATTLE_CARD_SELECT)
            if screen == GameScreen.BATTLE_CARD_SELECT:
                engine.log("[选卡停止] 未确认本回合的出牌进度，保留现场。")
                return False

            # 8. 连续出击弹窗 (CONTINUE_QUEST) - 提升到结算前处理，避免连续出击被战利品结算误判或误关
            has_continue_panel = (
                screen == GameScreen.CONTINUE_QUEST
                or any(kw in all_text_str for kw in ["连续出击", "再次挑战", "是否连续进行同一关卡"])
            )
            if has_continue_panel:
                ocr_res = details.get("ocr_results", [])
                if not engine.battle_result_counted:
                    if not battle_started or not battle_authorized or not any(kw in all_text_str for kw in ["连续出击", "再次挑战", "是否连续进行同一关卡"]):
                        engine.log("[关卡停止] 未观察到本站战斗完成，不能从弹窗补记通关。")
                        return False
                    engine.battle_result_counted = True
                    cleared_runs += 1
                    step_count = 0
                    battle_cleared()
                    engine.last_weekly_clears = cleared_runs
                    engine.last_quest_clears = cleared_runs
                    self.stage("settling")
                    battle_authorized = False
                    engine.log(f"√ 已通关第 {cleared_runs}/{runs_needed} 场 [{spot_name}]！")

                if cleared_runs < runs_needed:
                    cont_pos = (
                        ScreenDetector.find_text_coordinate(ocr_res, "连续出击", region=(960, 650, 1650, 980))
                        or ScreenDetector.find_text_coordinate(ocr_res, "再次挑战", region=(960, 650, 1650, 980))
                    )
                    if cont_pos is None:
                        return False
                    engine.log(f"点击【连续出击】继续完成第 {cleared_runs+1}/{runs_needed} 场 ({cont_pos})...")
                    engine.ctrl.click(cont_pos[0], cont_pos[1], delay_after=2.2)
                    engine.battle_result_counted = False
                    battle_authorized = True
                    battle_started = False
                    engine.result_stall_count = 0
                    engine.current_combat_turn = 1
                    engine.party_slot_to_screen_slot = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}
                    engine.executed_waves.clear()
                else:
                    if (repeat_next and repeat_resources is not None and (party_assembled_for_station or continuing)
                            and engine.active_strategy is engine.current_recommendation.strategy
                            and repeat_buttons(ocr_res) is not None):
                        self._pending_repeat = (repeat_key, engine.active_strategy)
                        return True
                    close_cont = (
                        ScreenDetector.find_text_coordinate(ocr_res, "关闭", region=(300, 650, 960, 980))
                    )
                    if close_cont is None:
                        return False
                    engine.log(f"本站目标场次已打满 ({cleared_runs}/{runs_needed})，点击【关闭】退出连续出击...")
                    return self._close_continue(close_cont)
                continue

            # 9. 战利品结算 (BATTLE_RESULT)
            if screen == GameScreen.BATTLE_RESULT:
                if replay:
                    replay.finish_attack()
                self.stage("settling")
                ocr_res = details.get("ocr_results", [])
                if not engine.battle_result_counted:
                    if not battle_started or not battle_authorized:
                        engine.log("[关卡停止] 结算页没有本站战斗依据，不补记通关。")
                        return False
                    engine.battle_result_counted = True
                    cleared_runs += 1
                    # 战斗已确认获胜，结算有独立的有界步骤预算。
                    step_count = 0
                    battle_cleared()
                    engine.last_weekly_clears = cleared_runs
                    engine.last_quest_clears = cleared_runs
                    self.stage("settling")
                    battle_authorized = False
                    engine.log(f"√ 战斗胜利！完成 [{spot_name}] 第 {cleared_runs}/{runs_needed} 场。")
                    engine.current_combat_turn = 1
                    engine.party_slot_to_screen_slot = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6}
                    engine.executed_waves.clear()
                    if cleared_runs >= runs_needed:
                        engine.log(f"√ 本站 [{spot_name}] 目标场次已全部打完 ({cleared_runs}/{runs_needed})！")

                # 严禁在存在连续出击意图时误触关闭
                if not any(kw in all_text_str for kw in ["连续出击", "再次挑战", "是否连续进行同一关卡"]):
                    popup_close = ScreenDetector.find_text_coordinate(ocr_res, "关闭", region=(600, 620, 1320, 980))
                    if popup_close:
                        engine.log(f"结算界面检测到【关闭】按钮 ({popup_close})，点击关闭...")
                        engine.ctrl.click(popup_close[0], popup_close[1], delay_after=1.2)
                        continue

                reject_friend = ScreenDetector.find_text_coordinate(ocr_res, "不申请", region=(300, 750, 800, 1000))
                if reject_friend:
                    engine.log(f"检测到好友申请界面，点击【不申请】({reject_friend})...")
                    engine.ctrl.click(reject_friend[0], reject_friend[1], delay_after=1.5)
                    continue

                next_pos = ScreenDetector.find_text_coordinate(ocr_res, "下一步", region=(1250, 900, 1920, 1080))
                if next_pos:
                    engine.log(f"当前处于战利品结算界面，点击右下角金色【下一步】: {next_pos}...")
                    engine.ctrl.click(next_pos[0], next_pos[1], delay_after=1.2)
                else:
                    engine.log("结算阶段 (经验/羁绊/点击屏幕)，点击中央推进屏幕 (960, 750)...")
                    engine.ctrl.click(960, 750, delay_after=1.2)
                continue

            # 若在主大厅、主线记录列表或区域地图中且未进入关卡，调用全自动实机地图导航
            if screen in [GameScreen.MAIN_MENU, GameScreen.MAIN_RECORD, GameScreen.REGIONAL_MAP]:
                if (getattr(plan,'first_clear',False) or getattr(plan,'single_submission',False)) and first_clear_submitted:
                    engine.log('[首通停止] 出击后意外返回地图且没有结算依据，保留现场。')
                    return False
                engine.log(f"当前处于【{screen.value}】，调用全自动地图寻路进入【{war_name} -> {spot_name}】...")
                nav_ok = self.navigate(plan, war_name, spot_name, quest_name)
                if nav_ok:
                    continue
                engine.log("[关卡停止] 目标关卡导航失败，不继续其他站点。")
                return False

            # 若仍未进入，输出智能导航引导
            if not guidance_logged:
                guidance_logged = True
                if battle_authorized:
                    engine.log('[战斗过渡等待] 动画画面暂未识别，等待指令阶段或结算，不执行额外点击。')
                elif getattr(plan,'first_clear',False):
                    engine.log('[首通等待] 等待实机界面稳定，不能确认身份时不会出击。')
                else:
                    engine.log(f"★ [关卡智能引导] 当前站点: 【{war_name} -> {spot_name} ({quest_name})】(已完成 {cleared_runs}/{runs_needed} 场)")
                    engine.log("    请在模拟器中点击进入该关卡至【助战选择】或【队伍确认】界面，MAA 将实时感知并全自动接管！")

            time.sleep(2.0)

        engine.log("[关卡停止] 超过步骤上限，未确认本站安全结束。")
        return False

