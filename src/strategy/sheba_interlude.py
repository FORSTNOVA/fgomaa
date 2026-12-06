"""「三只镇尼的报告」实机单回合建议。输入须来自同一指令回合的敌我 HUD 和手牌。"""
from collections import Counter
from itertools import permutations
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


SHEBA = 503400
DAVID = 200600
WAVES = ((13435, 14135, 16522), (20255, 52658, 23683), (99390,))
DECKS = {SHEBA: ('Q', 'A', 'A', 'B', 'B'), DAVID: ('Q', 'A', 'A', 'A', 'B')}


class Reading(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Ally(Reading):
    slot: int = Field(ge=1, le=2)
    id: Literal[503400, 200600]
    hp: int = Field(gt=0)
    np: int = Field(ge=0, le=300)
    np_ready: bool
    ready_skills: list[Literal[1, 2, 3]]
    evade_active: bool | None = None


class Enemy(Reading):
    slot: int = Field(ge=1, le=3)
    hp: int = Field(gt=0)
    max_hp: int = Field(gt=0)
    charge: int = Field(ge=0)
    can_act: bool | None = None


class Card(Reading):
    owner: Literal[503400, 200600]
    color: Literal['A', 'B', 'Q']
    crit: int = Field(ge=0, le=100)


class Turn(Reading):
    quest_id: Literal[91503402]
    phase: Literal[1]
    wave: int = Field(ge=1, le=3)
    allies: list[Ally] = Field(min_length=1, max_length=2)
    enemies: list[Enemy] = Field(min_length=1, max_length=3)
    hand: list[Card] = Field(min_length=5, max_length=5)

    @model_validator(mode='after')
    def check_observations(self):
        ids = {a.id for a in self.allies}
        if len(ids) != len(self.allies) or len({a.slot for a in self.allies}) != len(self.allies):
            raise ValueError('请核对示巴与大卫的实际出场槽位')
        if any(a.np_ready and a.np < 100 for a in self.allies):
            raise ValueError('宝具亮起状态与 NP 读数冲突')
        bars = {e.max_hp for e in self.enemies}
        if (len(bars) != len(self.enemies) or len({e.slot for e in self.enemies}) != len(self.enemies)
                or not bars.issubset(WAVES[self.wave-1])):
            raise ValueError('敌槽或最大 HP 与当前波次不符')
        for enemy in self.enemies:
            if enemy.hp > enemy.max_hp or enemy.charge > (5 if enemy.max_hp in (52658, 99390) else 3):
                raise ValueError('敌方 HP 或充能格数超出该敌人范围')
        observed = Counter((c.owner, c.color) for c in self.hand)
        available = Counter((sid, color) for sid in ids for color in DECKS[sid])
        if not observed <= available:
            raise ValueError('手牌与实际在场角色的配卡不符')
        return self


def advise_turn(observation):
    """每次只返回一个技能或一次攻击；施放技能后重新读取界面再调用。"""
    state = Turn.model_validate(observation)
    allies = {a.id: a for a in state.allies}
    boss = state.wave == 3
    # 二面优先让单体宝具打 52658 恶魔，普通卡先减少行动中的小怪。
    nps = [sid for sid in (SHEBA, DAVID) if sid in allies and allies[sid].np_ready]
    demon = next((e for e in state.enemies if e.max_hp == 52658), None)
    target = demon if demon and nps else min(state.enemies, key=lambda e: e.hp)
    # 第一面双宝具已满且杀阶临近满充能，用示巴打高血目标，留下大卫宝具处理第二面的恶魔。
    charged_assassins = [e for e in state.enemies if state.wave == 1 and e.charge >= 2]
    first_wave_np = len(nps) == 2 and bool(charged_assassins)
    # 实战第二次：示巴宝具击破C，大卫蓝卡收B的2260尾血。三蓝链让两人各回20%。
    single_np_finish = (
        state.wave == 1 and nps == [SHEBA] and DAVID in allies and 80 <= allies[DAVID].np < 100
        and len(state.enemies) == 2 and target.hp <= 2260
        and any(e.max_hp == 16522 and e.hp > 2260 for e in state.enemies)
        and any(c.owner == DAVID and c.color == 'A' and c.crit >= 60 for c in state.hand)
        and any(c.owner == SHEBA and c.color == 'A' and c.crit >= 20 for c in state.hand)
    )
    if first_wave_np:
        target = max(charged_assassins, key=lambda e: (e.charge, e.hp))
    elif single_np_finish:
        target = max(state.enemies, key=lambda e: e.hp)

    def skill(sid, number):
        return {'kind':'skill', 'actor':allies[sid].slot, 'skill':number}

    if DAVID in allies:
        david = allies[DAVID]
        if 2 in david.ready_skills and any(
                e.can_act is not False and e.charge == (5 if e.max_hp in (52658, 99390) else 3)
                for e in state.enemies):
            return skill(DAVID, 2)
        # 首次实战 W1/T2 尚有两只满血、可行动的蛇。此时用一技能能吃满1700回复与本回合50%防御。
        # 单体敌人的具体目标未知，仅在确认有两只可动、没有回避、没有可用宝具时提前防护。
        first_wave_exposed = (
            state.wave == 1 and not nps and david.evade_active is False
            and david.hp <= 7345 - 1700
            and sum(e.can_act is True and e.hp == e.max_hp for e in state.enemies) >= 2
        )
        if 1 in david.ready_skills and (david.hp <= 3700 or first_wave_exposed):
            return skill(DAVID, 1)
    for sid, number in ((SHEBA, 1), (DAVID, 3), (SHEBA, 3)):
        if sid in allies and number in allies[sid].ready_skills:
            return skill(sid, number)
    if (SHEBA in allies and 2 in allies[SHEBA].ready_skills
            and any(c.owner == SHEBA and c.crit >= 50 for c in state.hand)):
        return skill(SHEBA, 2)

    used = nps if boss else []
    if first_wave_np or single_np_finish:
        used = [SHEBA]
    elif demon and nps:
        used = [DAVID if DAVID in nps else SHEBA]
    cards = [(0, sid, 'A' if sid == SHEBA else 'B', 0) for sid in used]
    hand = [(i, c.owner, c.color, c.crit) for i, c in enumerate(state.hand, 1)]

    def rank(follow):
        chain = [*cards, *follow]
        colors = [c[2] for c in chain]
        arts_chain = all(c == 'A' for c in colors)
        brave_chain = len({c[1] for c in chain}) == 1
        advantage = sum(c[1] == SHEBA for c in follow) if target.max_hp not in (52658, 99390) else 0
        # 平 A 攒宝具；第三面在已放宝具的前提下优先同人链追击与暴击。
        crit = sum(c[3] for c in follow)
        if single_np_finish:
            return (arts_chain, follow[0][1] == DAVID, follow[1][1] == SHEBA, crit)
        if first_wave_np:
            return (arts_chain, follow[0][1] == DAVID, colors.count('A'),
                    sum(c[1] == DAVID and c[2] == 'A' for c in follow), crit)
        if boss and cards:
            return (brave_chain, crit, colors[-1] == 'B', colors.count('B'), colors[0] == 'A')
        return (arts_chain, advantage, brave_chain, crit, colors[0] == 'A', colors.count('A'),
                colors[-1] == 'B')

    chosen = max(permutations(hand, 3-len(cards)), key=rank)
    return {'kind':'attack', 'enemy':target.slot,
            'cards':[{'kind':'np', 'actor':allies[sid].slot} for sid in used]
                    + [{'kind':'card', 'index':c[0]} for c in chosen]}
