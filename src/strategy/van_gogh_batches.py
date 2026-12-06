"""梵高第一、三节均为一波，前三名被清除后再补进后三名。"""
from collections import Counter

from src.strategy.auto_team_builder import AutoTeamBuilder
from src.strategy.interlude import reinforcement_batches
from src.strategy.laplace import LaplaceError, LaplaceService


QUEST_ID = 912500602
ENEMIES = {
    1: [('berserker', 43392), ('berserker', 49164), ('berserker', 45316),
        ('berserker', 47241), ('berserker', 51089), ('berserker', 90566)],
    3: [('berserker', 60625), ('assassin', 55783), ('alterEgo', 58670),
        ('berserker', 62808), ('assassin', 57226), ('alterEgo', 108042)],
}


def checked_batches(region_quest, sample):
    phase = sample['phase']
    for quest in (region_quest, sample):
        if ((quest['id'], quest['phase'], quest['warId'], quest['spotId']) != (QUEST_ID, phase, 1003, 99003)
                or quest['flags'] != ['supportSelectAfterScript'] or quest['isNpcOnly'] or quest['restrictions']
                or len(quest['stages']) != 1):
            raise LaplaceError('梵高增援关的阶段、波数或普通助战条件不符')
    enemies = sample['stages'][0]['enemies']
    batches = reinforcement_batches(sample)
    if (len(batches) != 2 or [e['deckId'] for e in enemies] != list(range(1, 7))
            or [(e['svt']['className'], e['hp']) for e in enemies] != ENEMIES[phase]):
        raise LaplaceError('梵高增援关的敌人批次、职阶或血量不符')
    return batches


def preferred_loop(base, parser, quest):
    musashi, castoria, oberon, black_grail = 703600, 504500, 2800100, 9400480
    if (black_grail not in parser.craft_essences
            or any(sid not in parser.servants or parser.servants[sid].in_storage
                   for sid in (musashi, castoria, oberon))):
        return None
    classes = Counter(e['svt']['className'] for e in quest['stages'][0]['enemies'])
    rec = AutoTeamBuilder(parser).recommend_for_quest(
        quest_id=base.target_quest_id, enemy_classes=classes, dps_id=musashi, ce_id=black_grail)
    return LaplaceService._short_burst_variant(rec, 2)
