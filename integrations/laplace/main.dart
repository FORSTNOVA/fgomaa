import 'dart:convert';
import 'dart:io';
import 'dart:ui';

import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/widgets.dart';
import 'package:chaldea/generated/l10n.dart';
import 'package:chaldea/app/api/atlas.dart';
import 'package:chaldea/models/models.dart';

import 'simulator.dart';
import 'manual_simulator.dart';

final missingData = <String>{};

class MissingDataClient implements HttpClient {
  @override
  Future<HttpClientRequest> openUrl(String method, Uri url) async {
    missingData.add(url.toString());
    throw StateError('Missing public game data: $url');
  }
  @override
  dynamic noSuchMethod(Invocation invocation) => null;
}

class LocalDataOnly extends HttpOverrides {
  @override
  HttpClient createHttpClient(SecurityContext? context) => MissingDataClient();
}

void rejectUnsupportedEffects(Map<String,dynamic> result) {
  final unsupported = (result['debug_messages'] as List).where((message) =>
      RegExp(r'not implemented|unhandled|unsupported|unknown function', caseSensitive: false).hasMatch(message as String)).toList();
  if (unsupported.isNotEmpty) {
    result['success'] = false;
    result['stop_reason'] = '当前战斗包含尚未实现的机制，无法确认';
    (result['battle_errors'] as List).addAll(unsupported);
  }
}

Future<void> proveFieldTargets(Map<String,dynamic> request,Map<String,dynamic> strict,Map<String,dynamic> validation) async {
  final events=(validation['reaction_trace'] as List).where((e)=>e.containsKey('possible_targets')).toList();
  if(events.length>1) throw StateError('本场有多次随机场地选敌，尚未穷举其组合');
  if(events.isEmpty) {
    if((validation['steps'] as List).length>1) throw StateError('未核对到第二回合的场地即死');
    validation['field_target_cases']=0;
    return;
  }
  final event=events.single, count=event['possible_targets'] as int;
  if(count==0) {
    validation['field_target_cases']=0;
    return;
  }
  if(count>3 || event['activated']!=true) throw StateError('场地随机目标或技能触发结果无效');
  final steps=validation['steps'] as List;
  final survivors=[for(final _ in steps) <List<int>>[]];
  for(int index=0;index<count;index++) {
    final trial=index==event['target_index'] ? validation : await simulate(request,{...strict,'field_target_index':index});
    rejectUnsupportedEffects(trial);
    if(trial['success']!=true || (trial['battle_errors'] as List).isNotEmpty) {
      validation['success']=false;
      validation['stop_reason']='场地技能选择第 ${index+1} 个目标时未通过同一回合方案：${trial['stop_reason']}';
      return;
    }
    final trace=(trial['reaction_trace'] as List).where((e)=>e.containsKey('possible_targets')).single;
    if(trace['target_index']!=index || trace['possible_targets']!=count || trace['activated']!=true ||
        trial['steps'].length!=steps.length) throw StateError('场地目标验证的技能或回合表不符');
    for(int i=0;i<steps.length;i++) {
      final state=trial['steps'][i];
      if(state['wave']!=steps[i]['wave'] || state['turn']!=steps[i]['turn']) throw StateError('随机选敌改变了实机回合表');
      final hp=[for(final e in state['enemies']) e['hp'] as int]..sort();
      if(!survivors[i].any((existing)=>listEquals(existing,hp))) survivors[i].add(hp);
    }
  }
  for(int i=0;i<steps.length;i++) {
    if(survivors[i].length>1) steps[i]['enemy_hp_variants']=survivors[i];
  }
  validation['field_target_cases']=count;
}

Future<void> main() async {
  final jobPath = Platform.environment['FGOMAA_LAPLACE_JOB'];
  if (jobPath == null) exit(2);
  final jobFile = File(jobPath);
  final output = File('${jobFile.parent.path}/result.json');
  Map<String, dynamic> job = {};
  try {
    job = jsonDecode(jobFile.readAsStringSync()) as Map<String, dynamic>;
    WidgetsFlutterBinding.ensureInitialized();
    await S.load(const Locale('en'));
    await db.initiateForTest(testAppPath: '${jobFile.parent.path}/runtime');
    HttpOverrides.global = LocalDataOnly();
    inputData = Map<String, dynamic>.from(job['data'] as Map);
    AtlasApi.frozenCommonReleases = Map<String, dynamic>.from(inputData['common_releases'] as Map? ?? {});
    AtlasApi.frozenReleaseQuestRecords = Map<String, dynamic>.from(inputData['release_quest_records'] as Map? ?? {});
    db.gameData = GameData(
      wars: {if (inputData.containsKey('war')) inputData['war']['id'] as int: NiceWar.fromJson(readData('war'))},
      servants: [for (final s in inputData['servants'] as List) Servant.fromJson(Map<String, dynamic>.from(s))],
      craftEssences: [for (final ce in inputData['craft_essences'] as List) CraftEssence.fromJson(Map<String, dynamic>.from(ce))],
      mysticCodes: {for (final mc in inputData['mystic_codes'] as List) mc['id'] as int: MysticCode.fromJson(Map<String, dynamic>.from(mc))},
      baseSkills: {for (final s in inputData['base_skills'] as List) s['id'] as int: BaseSkill.fromJson(Map<String, dynamic>.from(s))},
      baseFunctions: {
        if (inputData.containsKey('base_functions'))
          for (final f in inputData['base_functions'] as List)
            f['funcId'] as int: BaseFunction.fromJson(Map<String, dynamic>.from(f)),
      },
      constData: ConstGameData.fromJson(Map<String, dynamic>.from(inputData['const_data'] as Map)),
    );
    final request = Map<String, dynamic>.from(job['request'] as Map);
    if (request['protocol'] != 4) throw StateError('Account simulation protocol mismatch');
    if (request['mode'] == 'manual') {
      final result = await simulateManual(request);
      output.writeAsStringSync(jsonEncode({
        'job_id':job['job_id'], 'input_digest':job['input_digest'], 'mode':'manual',
        'success':missingData.isEmpty, 'missing_data':missingData.toList(), 'manual':result,
      }));
      exit(0);
    }
    var proposal = await simulate(request, {'name': 'proposal', 'random': 900, 'dynamic': true, 'guards': true});
    final normalProbe = proposal;
    if (proposal['success'] != true && request['allow_facecards'] == true) {
      final npOnly = Map<String, dynamic>.from(request)..['allow_facecards'] = false;
      proposal = await simulate(npOnly, {'name': 'np_fallback', 'random': 900, 'dynamic': false, 'guards': true});
    }
    final fixedRequest = Map<String, dynamic>.from(request);
    fixedRequest['strategy'] = proposal['compiled_strategy'];
    final strict = {'name': 'validation', 'random': 900, 'dynamic': false, 'guards': true, 'strict': true};
    final validation = proposal['success'] == true
        ? await simulate(fixedRequest, strict)
        : proposal;
    rejectUnsupportedEffects(validation);
    if(validation['success']==true && request.containsKey('random_field_skill')) {
      await proveFieldTargets(fixedRequest,strict,validation);
    }
    if(validation['success']==true && request['prove_gauge_followups']==true) {
      final steps=validation['steps'] as List;
      final pairs=steps.first.remove('followup_pairs') as List;
      final hpByColor=<String, Set<int>>{};
      for(final pair in pairs) {
        final sample=await simulate(fixedRequest,{...strict,'followup_cards':pair['cards']});
        rejectUnsupportedEffects(sample);
        if(sample['success']!=true || (sample['battle_errors'] as List).isNotEmpty || sample['steps'].length!=2) {
          validation['success']=false;
          validation['stop_reason']='宝具追击组合 ${pair['cards']} 无法保证两回合通关：${sample['stop_reason']}';
          break;
        }
        final colors=(pair['colors'] as List).join('+');
        final hp=sample['steps'][1]['enemies'].single['hp'] as int;
        hpByColor.putIfAbsent(colors,()=>{}).add(hp);
      }
      if(validation['success']==true) {
        if(hpByColor.isEmpty) throw StateError('缺少可选指令卡的严格追击校验');
        steps[1]['opening_hp_by_card_colors']={for(final e in hpByColor.entries) e.key:e.value.toList()..sort()};
        steps[1]['followup_pairs_proved']=pairs.length;
      }
    }
    output.writeAsStringSync(jsonEncode({
      'job_id': job['job_id'], 'input_digest': job['input_digest'],
      'engine': 'Chaldea Laplace', 'engine_revision': '9970a57a7d150d5d551f583f6b2c4862a9f7e798',
      'success': missingData.isEmpty, 'missing_data': missingData.toList(),
      'proposal': proposal, 'validation': validation, 'compiled_strategy': proposal['compiled_strategy'],
      if (!identical(normalProbe, proposal)) 'facecard_probe': normalProbe,
    }));
    exit(0);
  } catch (error, stack) {
    output.writeAsStringSync(jsonEncode({
      'job_id': job['job_id'], 'input_digest': job['input_digest'],
      'success': false, 'message': error.toString(), 'detail': stack.toString(),
      'missing_data': missingData.toList(),
    }));
    exit(1);
  }
}
