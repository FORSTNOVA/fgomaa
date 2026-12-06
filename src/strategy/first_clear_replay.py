"""同一次普通自由关卡首通期间的逐波实机记录，不跨任务或设备复用。"""
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.strategy.recorded_battle import RecordedAction
from time import monotonic


def active_replay(controller):
    replay = getattr(controller, "first_clear_replay", None)
    return replay if isinstance(replay, FirstClearReplay) else None


@dataclass
class WaveRecord:
    turn: int
    directive: dict
    starting_slots: tuple = ()
    actions: list["RecordedAction"] = field(default_factory=list)
    target_title: bytes | None = None
    animation_seconds: float = 0


class FirstClearReplay:
    def __init__(self, previous=None):
        self.previous = previous or {}
        self.waves = {}
        self.current = None
        self.reference = None
        self.attack_started = None
        self.replayed_waves = []

    def finish_attack(self):
        if self.attack_started is not None:
            self.current.animation_seconds = monotonic() - self.attack_started
            self.attack_started = None

    def begin_wave(self, wave, turn, directive, reused, slots=None):
        self.finish_attack()
        self.current = self.reference = None
        if directive is None or type(turn) is not int or wave in self.waves:
            return
        self.current = WaveRecord(turn, directive.model_dump(), tuple(sorted((slots or {}).items())))
        self.waves[wave] = self.current
        previous = self.previous.get(wave)
        if (reused and previous and previous.turn == turn and previous.directive == self.current.directive
                and previous.starting_slots == self.current.starting_slots
                and len(previous.actions) == len(directive.skills) + len(directive.master_skills)):
            self.reference = previous

    @staticmethod
    def target_title(frame):
        # 只保存经 OCR 证实的中文字形，忽略透明标题栏后的场景颜色。
        mask = frame.crop((844, 263, 1080, 316)).convert("L").point(lambda v: 255 if v >= 185 else 0)
        if mask.histogram()[255] < 150:
            return None
        # 标题可透过叠加弹窗仍然可见；把中央人物面板及底部按钮区也纳入核对。
        panel = frame.crop((560, 350, 1360, 930)).convert("L").resize((40, 29))
        return mask.tobytes() + panel.point(lambda v: v // 32).tobytes()
