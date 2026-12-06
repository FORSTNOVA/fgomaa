import 'package:tuple/tuple.dart';
import 'package:chaldea/app/battle/models/battle.dart';
import 'package:chaldea/app/battle/interactions/_delegate.dart';
import 'package:chaldea/app/battle/utils/battle_logger.dart';
import 'package:chaldea/models/models.dart';
import 'facecard_proof.dart';
import 'enemy_ai.dart';

Map<String, dynamic> inputData = {};
Map<String, dynamic> readData(String name) => Map<String, dynamic>.from(inputData[name] as Map);

List<Map<String,dynamic>> distinctFollowupPairs(BattleData battle) {
  final cards = [for (final svt in battle.nonnullPlayers)
    for (final card in svt.getCards()) (slot:svt.startingPosition, card:card)];
  final seen = <String>{};
  final pairs = <Map<String,dynamic>>[];
  for (final first in cards) {
    for (final second in cards) {
      if (first == second) continue;
      // A servant's card type determines its hits and NP gain. Keep per-card equipment and enhancement distinct.
      final code = [for (final pick in [first,second])
        [pick.slot,pick.card.cardType,pick.card.commandCode?.id,pick.card.cardStrengthen].join('/')].join('+');
      if (seen.add(code)) pairs.add({
        'cards':[for (final pick in [first,second]) [pick.slot,pick.card.cardIndex]],
        'colors':[first.card.cardType,second.card.cardType],
      });
    }
  }
  return pairs;
}

Future<BattleData> initializeBattle(Map<String, dynamic> request, Map<String, dynamic> scenario) async {
  final quest = QuestPhase.fromJson(readData(request['quest_data'] as String));
  final team = <PlayerSvtData>[];
  for (final item in request['team'] as List) {
    final p = PlayerSvtData.id(item['svt_id'] as int)
      ..lv = item['lv'] as int
      ..tdLv = item['np_lv'] as int
      ..atkFou = item['atk_fou'] as int
      ..hpFou = item['hp_fou'] as int
      ..limitCount = (item['battle_chara_id'] ?? item['ascension']) as int
      ..skillLvs = [item['skill_lv1'], item['skill_lv2'], item['skill_lv3']].cast<int>()
      ..appendLvs = (item['append_levels'] as List).cast<int>();
    if (p.appendLvs.length != 5) throw StateError('Expected five append skill levels');
    final skillIds = (item['skill_ids'] as List).cast<int>();
    if (skillIds.length != 3) throw StateError('Expected three resolved skill IDs');
    p.skills = kActiveSkillNums.map((n) => skillIds[n - 1] == 0 ? null :
        p.svt!.groupedActiveSkills[n]!.firstWhere((s) => s.id == skillIds[n - 1])).toList();
    p.td = p.svt!.groupedNoblePhantasms[1]!.firstWhere((td) => td.id == item['np_id']);
    if (item['is_npc'] == true) {
      p.supportType = SupportSvtType.npc;
      if (quest.id == 91603602) {
        final guest = quest.supportServants.single;
        final combatTraits = guest.detail?.traits;
        if (guest.svt.id != p.svt!.id || guest.npcSvtFollowerId != 800173 || combatTraits == null || !combatTraits.contains(6010)) {
          throw StateError('被继承之物客将的战斗快照缺少指定角色或剧情特性6010');
        }
        p.questGuestTraits = combatTraits.where((id) => id == 6010).toList();
      }
      for (final skill in item['guest_passives'] as List) {
        p.customPassives.add(BaseSkill.fromJson(Map<String, dynamic>.from(skill)));
        p.customPassiveLvs.add(1);
      }
    } else if (item['is_friend'] == true) {
      p.supportType = SupportSvtType.friend;
    }
    if (item['ce'] != null) {
      final ce = item['ce'] as Map;
      final model = db.gameData.craftEssencesById[ce['ce_id']];
      if (model == null) throw StateError('Missing CE ${ce['ce_id']}');
      p.equip1 = SvtEquipData(ce: model, lv: ce['lv'] as int, limitBreak: ce['is_mlb'] as bool);
    }
    team.add(p);
  }
  final battle = BattleData();
  battle.options.random = scenario['random'] as int;
  battle.options.simulateEnemy = scenario['simulateEnemy'] == true;
  final setup=scenario['setup'];
  if(setup!=null)(setup as void Function(BattleData))(battle);
  final mc = MysticCodeData()
    ..mysticCode = db.gameData.mysticCodes[request['mystic_code_id']]
    ..level = request['mystic_code_lv'] as int;
  if (quest.id != request['quest_id'] || quest.phase != request['phase'] ||
      quest.stages.isEmpty || quest.stages.length > 3 || quest.stages.any((s) => s.enemies.isEmpty)) {
    throw StateError('Quest identity or enemy data incomplete');
  }
  await battle.init(quest, team, mc);
  return battle;
}

Future<Map<String, dynamic>> simulate(Map<String, dynamic> request, Map<String, dynamic> scenario) async {
  final expectedSkills = (request['reaction_skills'] as List?)?.cast<int>();
  final ai = expectedSkills == null ? null : EnemyAI(readData('ai_data'), 0,
      randomFieldSkill:request['random_field_skill'] as int?,fieldTargetIndex:scenario['field_target_index'] as int?);
  final loboStun = request['lobo_break_gandr'] == true;
  if (loboStun && (request['quest_id'] != 911100501 || request['phase'] != 3 ||
      request['turn_limit'] != 2 || request['mystic_code_id'] != 20 ||
      request['strategy']['id'] != 'lobo_p3_galatea' || ai == null)) {
    throw StateError('黑狼破条眩晕仅适用指定关卡、战斗服与双回合队伍');
  }
  final battle = await initializeBattle(request, {...scenario, if(loboStun) 'simulateEnemy':true,
    if(ai!=null) 'setup':ai.bindReactions});
  int? gandrOrder;
  final steps = <Map<String, dynamic>>[];
  final actions = <Map<String, dynamic>>[];
  final failedChargers = <String>{};
  final compiledTurns = <String, dynamic>{};
  List<Map<String, dynamic>> compiledSkills = [];
  final turnLimit = request['turn_limit'] as int? ?? 3;
  final extended = turnLimit > 3;
  if (turnLimit < 1 || turnLimit > 99) throw ArgumentError('回合数超出实机可核对范围');
  final objective = request['defeat_npc_id'] as int?;
  bool objectiveDefeated = false;
  bool finalGroup() => objective != null ? battle.nonnullEnemies.any((e) => e.niceEnemy!.npcId == objective) :
      battle.nonnullBackupEnemies.isEmpty && battle.waveCount == battle.niceQuest!.stages.length &&
      !battle.nonnullEnemies.any((enemy) => enemy.hasNextShift(battle));
  String reason = '$turnLimit 回合内未通关';

  int physical(int logical) => battle.onFieldAllyServants.indexWhere((s) => s?.startingPosition == logical);
  bool forbidden(int slot, int skill, int wave) => scenario['guards'] == true &&
      (request['runtime_forbidden']['$wave'] as List).any((pair) => pair[0] == slot && pair[1] == skill);

  Future<void> cast(int slot, int skill, int? target, int wave, {bool dynamic = false}) async {
    final index = physical(slot);
    if (index < 0) throw StateError('Servant $slot not on field');
    final logical = battle.onFieldAllyServants[index]!.startingPosition;
    if (extended && scenario['strict'] != true && skill == 3 &&
        battle.onFieldAllyServants[index]!.svtId == 2800100 &&
        !finalGroup()) return;
    // 九回合搜索把术呆、光狐、奥伯龙的充能留到打手确实需要的回合。
    if (extended && scenario['strict'] != true && !dynamic && target == 1 &&
        battle.onFieldAllyServants[physical(1)]!.np >= 10000 &&
        const {504500: {1,2}, 604200: {1}, 2800100: {1,2}}[battle.onFieldAllyServants[index]!.svtId]?.contains(skill) == true) return;
    if (forbidden(logical, skill, wave)) {
      if (scenario['strict'] == true) throw StateError('Validated strategy contains a forbidden skill');
      actions.add({'wave': wave, 'slot': index + 1, 'skill': skill, 'status': 'runtime_guard_skipped'});
      return;
    }
    final actor = battle.onFieldAllyServants[index]!;
    if (ai != null && !actor.canUseSkillIgnoreCoolDown(battle, skill - 1)) {
      throw StateError('第 ${battle.totalTurnCount} 回合 $slot 号位无法使用技能 $skill');
    }
    final info = actor.skillInfoList[skill - 1];
    if (info.chargeTurn > 0) {
      if (scenario['strict'] == true) throw StateError('Validated strategy attempts a skill on cooldown');
      actions.add({'wave': wave, 'slot': index + 1, 'skill': skill, 'status': 'cooldown', 'remaining': info.chargeTurn});
      return;
    }
    final targetIndex = target == null ? physical(1) : physical(target);
    if (targetIndex < 0) throw StateError('Target $target not on field');
    battle.playerTargetIndex = targetIndex;
    await battle.activateSvtSkill(index, skill - 1);
    compiledSkills.add({'servant': logical, 'skill': skill, 'target': target});
    actions.add({'wave': wave, 'slot': index + 1, 'skill': skill, 'status': dynamic ? 'dynamic' : 'script'});
  }

  bool onGauge(List gauges, int turn) {
    if (battle.waveCount != 1 || turn > gauges.length || battle.nonnullEnemies.length != 1) return false;
    final enemy = battle.nonnullEnemies.single;
    // A curse or burn may already have damaged the incoming bar at end of turn.
    // Match the actual shift and its maximum HP, then record its current HP for the live check.
    return enemy.shiftDeckIndex == turn - 2 && enemy.maxHp == gauges[turn - 1] &&
        enemy.hp > 0 && enemy.hp <= enemy.maxHp;
  }

  for (int turn = 1; turn <= turnLimit; turn++) {
    final wave = battle.waveCount;
    final schedule = request['gauge_schedule'] as List?;
    if (!extended && schedule != null && (turn > schedule.length || wave != schedule[turn-1]['wave'] ||
        (schedule[turn-1]['hp'] != null && (battle.nonnullEnemies.length != 1 ||
            battle.nonnullEnemies.single.hp != schedule[turn-1]['hp'])))) {
      reason = '当前波次或血条与关卡数据不符';
      break;
    }
    final gauges = request['gauge_hp'] as List?;
    if (!extended && gauges != null && !onGauge(gauges, turn)) {
      reason = '模拟血条、敌人数或当前波次与关卡数据不符';
      break;
    }
    Map? directive = request['strategy']['turns']['$turn'] as Map?;
    if (extended && scenario['strict'] != true && directive == null) {
      final opener = request['strategy']['turns']['1'] as Map;
      final turns = request['strategy']['turns'] as Map;
      final lastNpTurn = turns.keys.map((k) => int.parse(k as String))
          .where((t) => t < turn && turns['$t']['np_servant'] != null)
          .fold<int>(0, (last, t) => t > last ? t : last);
      if (lastNpTurn == 0) { reason = '缺少可用于延长回合的宝具指令'; break; }
      final slot = turns['$lastNpTurn']['np_servant'] as int;
      directive = {'np_servant': slot, 'master_skills': [],
        'skills': (opener['skills'] as List).where((s) => physical(s['servant']) >= 0 &&
            (s['target'] == null || physical(s['target']) >= 0)).toList()};
    }
    if (directive == null) {
      reason = '缺少第 $turn 回合技能方案';
      break;
    }
    compiledSkills = [];
    final skills = List.of(directive['skills'] as List);
    final master = List.of(directive['master_skills'] as List);
    if (extended && scenario['strict'] != true) {
      if (!finalGroup()) {
        master.removeWhere((s) => s['skill'] == 1);
      } else {
        if (request['mystic_code_id'] == 20 && !master.any((s) => s['skill'] == 1) &&
            !compiledTurns.values.any((t) => (t['master_skills'] as List).any((s) => s['skill'] == 1))) {
          master.add({'skill':1});
        }
      }
    }
    master.removeWhere((action) {
      final index = (action['skill'] as int)-1;
      if (battle.masterSkillInfo[index].chargeTurn <= 0) return false;
      if (scenario['strict'] == true) throw StateError('Validated strategy attempts a Mystic Code skill on cooldown');
      actions.add({'wave':wave, 'master_skill':index+1, 'status':'cooldown'});
      return true;
    });
    final compiledTurn = <String, dynamic>{'skills': compiledSkills, 'master_skills': master,
      'np_servant': directive['np_servant'], 'attack_mode': 'np'};
    compiledTurns['$turn'] = compiledTurn;
    final swaps = master.where((s) => s['swap'] != null).toList();
    if (swaps.isNotEmpty) {
      final swap = swaps.single;
      final outgoing = swap['swap'][0] as int, incoming = swap['swap'][1] as int;
      for (final s in skills.where((s) => s['servant'] == outgoing)) {
        await cast(s['servant'], s['skill'], s['target'], wave);
      }
      battle.delegate = BattleDelegate()..replaceMember = (front, back) async =>
          Tuple2(front.firstWhere((s) => s?.startingPosition == outgoing)!,
                 back.firstWhere((s) => s?.startingPosition == incoming)!);
      await battle.activateMysticCodeSkill((swap['skill'] as int) - 1);
      if (physical(incoming) < 0) throw StateError('Order change failed');
      for (final s in skills.where((s) => s['servant'] != outgoing)) {
        await cast(s['servant'], s['skill'], s['target'], wave);
      }
    } else {
      for (final s in skills) {
        await cast(s['servant'], s['skill'], s['target'], wave);
      }
    }
    for (final m in master.where((s) => s['swap'] == null)) {
      battle.playerTargetIndex = physical((m['target'] as int?) ?? 1);
      final watchGandr = loboStun && turn == 1 && m['skill'] == 2;
      final previous = watchGandr ? battle.nonnullEnemies.single.battleBuff.validBuffs.toSet() : null;
      await battle.activateMysticCodeSkill((m['skill'] as int) - 1);
      if (watchGandr) {
        final enemy = battle.nonnullEnemies.single;
        final applied = enemy.battleBuff.validBuffs.where((b) =>
            b.buff.id == 178 && b.buff.type == BuffType.donotAct && !previous!.contains(b)).toList();
        if (enemy.niceEnemy?.npcId != 800726 || battle.masterSkillInfo[1].skill?.id != 980005 ||
            applied.length != 1) throw StateError('黑狼第一条未确认战斗服Gandr实际施加眩晕');
        gandrOrder = applied.single.addOrder;
      }
    }
    final enemies = battle.nonnullEnemies.map((e) => {'name': e.lBattleName, 'hp': e.hp}).toList();
    // 充能等待按零伤害、零指令卡回收计算，只依赖冷却和回合固定效果。
    Future<void> waitForCharge() async {
      compiledTurn['attack_mode'] = 'charge_wait';
      compiledTurn['np_servant'] = null;
      await battle.playerTurn([], allowSkip: true);
      steps.add({'turn':turn, 'wave':wave, 'attack_mode':'charge_wait', 'enemies':enemies,
        'wave_after':battle.waveCount, 'damage':[], 'cleared':battle.isBattleWin});
    }
    if (extended && directive['attack_mode'] == 'charge_wait') {
      await waitForCharge();
      continue;
    }
    final normalRecord = battle.recorder.records.length;
    final wantsNormal = directive['attack_mode'] == 'facecards';
    Map<String, dynamic>? normalAttempt;
    if (wantsNormal || (request['allow_facecards'] == true && scenario['strict'] != true)) {
      final proof = await proveAnyFacecards(battle);
      normalAttempt = proof;
      if (proof['all_triples'] == true) {
        compiledTurn['attack_mode'] = 'facecards';
        compiledTurn['np_servant'] = null;
        final attacks = battle.recorder.records.skip(normalRecord).whereType<BattleAttackRecord>();
        steps.add({'turn': turn, 'wave': wave, 'attack_mode': 'facecards', 'np_servant': null,
          'cleared': true,
          'np_before_attack': 0, 'np_after_turn': 0, 'wave_after': battle.waveCount, 'enemies': enemies,
          'facecard_proof': proof, 'damage': [for (final a in attacks) for (final t in a.targets)
            {'target': t.targetBefore.lBattleName, 'hp': t.targetBefore.hp,
             'damage': t.result.totalDamage, 'np_gain': 0, 'overkill_hits': t.result.overkillCount}]});
        if (battle.isBattleWin) { reason = '$turn 回合模拟通关'; break; }
        continue;
      } else if (wantsNormal) {
        reason = '第 $turn 回合普攻不能保证任意发牌清场';
        break;
      }
    }
    final attackerIndex = physical(directive['np_servant'] as int);
    if (attackerIndex < 0) { reason = '第 $turn 回合指定宝具从者已离开前排'; break; }
    final dps = battle.onFieldAllyServants[attackerIndex]!;
    final plannedNp = dps.np;
    if (scenario['dynamic'] == true && request['battle_mode'] != 'rotation' && dps.np < 10000) {
      for (final pair in [[3, 2], [2, 2], [3, 1], [2, 1], [1, 2], [3, 3], [2, 3],
          if (extended) ...[[1,1],[1,3]]]) {
        if (dps.np >= 10000) break;
        final actor = battle.onFieldAllyServants[pair[0] - 1];
        if (actor == null) continue;
        final slot = actor.startingPosition;
        if (slot == 3 && (request['team'] as List).any((p) => p['is_npc'] == true)) continue;
        final key = '$slot-${pair[1]}';
        if (failedChargers.contains(key) || forbidden(slot, pair[1], wave)) continue;
        if (actor.skillInfoList[pair[1] - 1].chargeTurn > 0) continue;
        final before = dps.np;
        await cast(slot, pair[1], 1, wave, dynamic: true);
        if (dps.np == before) failedChargers.add(key);
      }
    }
    final step = <String, dynamic>{'turn': turn, 'wave': wave, 'np_after_script': plannedNp / 100,
      'attack_mode': 'np', 'np_servant': directive['np_servant'],
      'np_before_attack': dps.np / 100,
      'enemies': battle.nonnullEnemies.map((e) => {'name': e.lBattleName, 'hp': e.hp}).toList()};
    if (request['enemy_forms'] != null) {
      final enemy = battle.nonnullEnemies.single;
      step['enemy_form'] = {
        'npc_id':enemy.niceEnemy!.npcId,'svt_id':enemy.svtId,'model_id':enemy.niceSvt!.id,
        'class_id':enemy.logicalClassId,'hp':enemy.hp,'ai_id':enemy.niceEnemy!.ai!.aiId,
        'np_id':enemy.getCurrentNP()?.id,'active_skills':[for(final s in enemy.skillInfoList)s.skill?.id??0],
        'passives':[for(final b in enemy.battleBuff.originalPassiveList) if(b.activatorUniqueId==enemy.uniqueId)
          [b.buff.id,b.param,b.vals.Turn,b.count,b.buff.ckOpIndv]],
      };
    }
    if (request['mixed_gauge_turns'] != null) {
      step['enemy_slots'] = battle.onFieldEnemies.map((e) => e?.hp).toList();
      if (turn == 3) step['pierces_invincible'] = dps.hasBuffNoProbabilityCheck(BuffAction.pierceInvincible);
    }
    if (normalAttempt != null) step['facecard_attempt'] = normalAttempt;
    steps.add(step);
    if (dps.np < 10000) {
      if (extended && scenario['strict'] != true) {
        steps.removeLast();
        await waitForCharge();
        continue;
      }
      reason = '第 $turn 回合 NP 不足：${dps.np / 100}%';
      break;
    }
    if (extended && scenario['strict'] != true && finalGroup()) {
      final oberon = battle.nonnullPlayers.where((s) => s.svtId == 2800100).firstOrNull;
      if (oberon != null && oberon.skillInfoList[2].chargeTurn == 0) {
        await cast(oberon.startingPosition, 3, dps.startingPosition, wave);
      }
    }
    if (ai != null && !dps.canSelectNP(battle)) {
      reason = '第 $turn 回合指定从者受行动或宝具限制';
      break;
    }
    final recordIndex = battle.recorder.records.length;
    final opponents = battle.nonnullEnemies.map((e) => e.uniqueId).toSet();
    final boss = objective == null ? null : battle.nonnullEnemies.where((e) => e.niceEnemy!.npcId == objective).singleOrNull;
    final chain = [CombatAction(dps, dps.getNPCard()!)];
    if (turn == 1 && scenario['strict'] == true && request['prove_gauge_followups'] == true) {
      final picks = scenario['followup_cards'] as List?;
      if (picks == null) {
        step['followup_pairs'] = distinctFollowupPairs(battle);
      } else {
        for (final pick in picks) {
          final actor = battle.nonnullPlayers.singleWhere((who) => who.startingPosition == pick[0]);
          chain.add(CombatAction(actor,actor.getCards()[pick[1] as int]));
        }
      }
    }
    await battle.playerTurn(chain);
    if (loboStun && turn == 1) {
      final enemy = battle.nonnullEnemies.single;
      final retained = enemy.battleBuff.validBuffs.where((b) =>
          b.buff.id == 178 && b.buff.type == BuffType.donotAct && b.addOrder == gandrOrder);
      if (battle.isPlayerTurn || enemy.fieldIndex != 1 || enemy.niceEnemy?.npcId != 800727 ||
          enemy.hp != 203840 || retained.length != 1 || enemy.canAttack()) {
        throw StateError('黑狼第二条未确认原Gandr眩晕、203840 HP及不能行动');
      }
      step['break_gandr'] = {'npc_id':enemy.niceEnemy!.npcId,'slot':enemy.fieldIndex+1,'hp':enemy.hp,
        'skill_id':battle.masterSkillInfo[1].skill!.id,'buff_id':retained.single.buff.id,'can_attack':false};
      await battle.endEnemyActions();
    }
    final attacks = battle.recorder.records.skip(recordIndex).whereType<BattleAttackRecord>();
    step['damage'] = [for (final a in attacks) for (final t in a.targets)
      {'target': t.targetBefore.lBattleName, 'hp': t.targetBefore.hp,
       'damage': t.result.totalDamage, 'np_gain': t.result.totalNpGains / 100,
       'overkill_hits': t.result.overkillCount}];
    step['np_after_turn'] = dps.np / 100;
    step['wave_after'] = battle.waveCount;
    step['cleared'] = battle.isBattleWin || battle.waveCount > wave;
    step['instant_death_clear'] = step['cleared'] == true && (step['damage'] as List).isEmpty;
    if (boss != null && attacks.any((a) => a.targets.any((t) => t.targetBefore.uniqueId == boss.uniqueId &&
        t.result.totalDamage >= t.targetBefore.hp)) &&
        ![...battle.nonnullEnemies, ...battle.nonnullBackupEnemies].any((e) => e.niceEnemy!.npcId == objective)) {
      objectiveDefeated = true;
      step['defeated_npc_id'] = objective;
      step['cleared'] = true;
      reason = '第 $turn 回合击破指定首领';
      break;
    }
    if (battle.isBattleWin) {
      reason = '$turn 回合模拟通关';
      break;
    }
    if (battle.waveCount == wave) {
      if (request['reinforcement'] == true && battle.nonnullEnemies.isNotEmpty &&
          battle.nonnullEnemies.every((enemy) => !opponents.contains(enemy.uniqueId))) {
        step['reinforcements_arrived'] = true;
        continue;
      }
      if (extended) continue;
      if (schedule != null && turn < schedule.length && schedule[turn]['wave'] == wave &&
          battle.nonnullEnemies.length == 1 && battle.nonnullEnemies.single.hp == schedule[turn]['hp']) {
        step['gauge_broken'] = true;
        continue;
      }
      if (gauges != null && onGauge(gauges, turn + 1)) {
        step['gauge_broken'] = true;
        continue;
      }
      reason = '第 $turn 回合伤害不足，仍有敌人存活';
      break;
    }
  }
  bool won = objective == null ? battle.isBattleWin : objectiveDefeated;
  if (won && ai != null) {
    final activated = ai.trace.where((a) => a['type']=='skill' && a['activated']==true)
        .map((a) => a['skill_id']).toSet();
    final noFieldTarget=ai.trace.any((e)=>e['skill_id']==request['random_field_skill'] && e['possible_targets']==0);
    final required=expectedSkills!.where((id)=>id!=request['random_field_skill'] || (steps.length>=2 && !noFieldTarget));
    if (!activated.containsAll(required)) {
      won = false;
      reason = '关卡反应技能未全部生效：${required.where((id)=>!activated.contains(id)).toList()}';
    }
  }
  final result = <String, dynamic>{...scenario, 'success': won, 'stop_reason': reason,
    if (ai != null) 'reaction_trace': ai.trace,
    'steps': steps, 'actions': actions,
    'compiled_strategy': {...Map<String, dynamic>.from(request['strategy'] as Map), 'turns': compiledTurns},
    'battle_errors': battle.battleLogger.logs.where((l) => l.type == BattleLogType.error).map((l) => l.log).toList(),
    'debug_messages': battle.battleLogger.logs.where((l) => l.type == BattleLogType.debug).map((l) => l.log).toSet().toList()};
  print('SCENARIO_RESULT ${scenario['name']} ${result['success']} $reason');
  return result;
}
