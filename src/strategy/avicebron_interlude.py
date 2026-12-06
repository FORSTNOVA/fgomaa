"""「吱吱嘎嘎第一届史上最强机器人大赛」剧情客将实机逐回合指引。"""
from collections import Counter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


# CN follower 800191 携带 9200010；红卡群体宝具 503601 为未强化版本。
WAVES = {1: {39572}, 2: {31815, 19139}, 3: {50102}}


class Observation(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Enemy(Observation):
    slot: int = Field(ge=1, le=3)
    hp: int = Field(gt=0)
    max_hp: int = Field(gt=0)
    charge: int = Field(ge=0, le=5)
    # 次数回避/无敌与按回合生效的回避/无敌分别从实机状态详情读取。
    avoid_hits: int = Field(ge=0)
    avoid_turn: bool


class Card(Observation):
    color: Literal['Q', 'A', 'B']
    crit: int = Field(ge=0, le=100)


class Turn(Observation):
    quest_id: Literal[91503601]
    phase: Literal[1, 2, 3]
    wave: Literal[1]
    servant_id: Literal[503600]
    guest_confirmed: Literal[True]
    guest_lv: Literal[50]
    guest_max_hp: Literal[8540]
    hp: int = Field(gt=0, le=8540)
    np: int = Field(ge=0, le=200)
    np_ready: bool
    ready_skills: list[Literal[1, 2, 3]]
    enemies: list[Enemy] = Field(min_length=1, max_length=2)
    hand: list[Card] = Field(min_length=5, max_length=5)

    @model_validator(mode='after')
    def check_observations(self):
        if self.np_ready and self.np < 100:
            raise ValueError('宝具可选状态与 NP 读数不符')
        if Counter(c.color for c in self.hand) != Counter('QAAAB'):
            raise ValueError('单骑实机五张手牌须为三蓝一红一绿')
        bars = {e.max_hp for e in self.enemies}
        if (not bars <= WAVES[self.phase] or len(bars) != len(self.enemies)
                or len({e.slot for e in self.enemies}) != len(self.enemies)
                or any(e.hp > e.max_hp for e in self.enemies)):
            raise ValueError('敌方实名血条或槽位与该阶段不符')
        return self


def advise_turn(observation):
    """根据本回合实读输入给出操作。review 要求手动核对局面，不执行攻击。"""
    state = Turn.model_validate(observation)
    if 1 in state.ready_skills:
        return {'kind':'skill', 'actor':1, 'skill':1}
    # Lv.6 高速咏唱增加 67%，当前未亮但已满 100% 是封印等状态，不能用充能解决。
    if 2 in state.ready_skills and 33 <= state.np < 100:
        return {'kind':'skill', 'actor':1, 'skill':2}
    if any(e.charge == 5 for e in state.enemies):
        return {'kind':'review', 'reason':'敌方充能已满。请核对宝具、防护状态与可用御主技能后手动决定本回合。'}
    if state.hp <= 2000:
        return {'kind':'review', 'reason':'当前 HP 不超过一次场地回复量。回复在回合结算，需先核对实机生存手段。'}

    # P2 宝具对两敌均生效并对童谣特攻；优先以追击清掉加攻的狼王。
    target = min(state.enemies, key=lambda e: (e.avoid_turn, e.avoid_hits, e.max_hp != 19139, e.hp))
    arts = sorted((i for i, c in enumerate(state.hand, 1) if c.color == 'A'),
                  key=lambda i: state.hand[i-1].crit, reverse=True)
    if state.np_ready and any(not e.avoid_turn and e.avoid_hits == 0 for e in state.enemies):
        chain = [{'kind':'np', 'actor':1}, *({'kind':'card', 'index':i} for i in reversed(arts[:2]))]
    elif state.np_ready and not target.avoid_turn and 1 <= target.avoid_hits <= 2:
        # 先用普通卡逐次消耗目标的次数无敌/回避，将宝具放在确认可命中的位置。
        chain = [{'kind':'card', 'index':i} for i in reversed(arts[:2])]
        chain.insert(target.avoid_hits, {'kind':'np', 'actor':1})
    else:
        chain = [{'kind':'card', 'index':i} for i in reversed(arts)]
    return {'kind':'attack', 'enemy':target.slot, 'cards':chain}
