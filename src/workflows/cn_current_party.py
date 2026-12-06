"""Chinese free quest farming with the party visible on the bound device."""
import re
import time
from src.strategy.screen_detector import ScreenDetector


def run(ctrl, runs, progress):
    done = 0
    deadline = time.monotonic()+90
    while time.monotonic()<deadline:
        focus=ctrl._run_cmd([ctrl.adb_path,'-s',ctrl.device_serial,'shell','dumpsys','window','displays'],text=True,timeout=8)
        if not re.search(r'mCurrentFocus=Window\{[^\n}]*\scom\.bilibili\.fatego/',focus.stdout):
            raise RuntimeError('手机前台不是国服游戏')
        img=ctrl.screencap(force_fresh=True,require_capture=True).resize((1920,1080))
        rows=ScreenDetector.run_ocr(img)
        def pos(word):
            return ScreenDetector.find_text_coordinate(rows,word)
        def tap(point):
            ctrl.click(*point,delay_after=.5)
        words=' '.join(t for _,t,_ in rows)
        if '队伍确认' in words and pos('开始任务'):
            tap(pos('开始任务'))
        elif ('继续' in words or '连续' in words) and ('出击' in words or '挑战' in words):
            choices=[(b,t,s) for b,t,s in rows if min(x for x,y in b)>960 and min(y for x,y in b)>730]
            confirm=next((ScreenDetector.find_text_coordinate(choices,t) for _,t,_ in choices if any(w in t for w in ('出击','挑战','继续'))),None)
            if not confirm:raise RuntimeError('未读到连续出击确认按钮')
            tap(confirm)
        elif pos('助战选择') and pos('列表更新'):
            tap((1150,425))
        elif ('战利品' in words or '获得物品' in words) and pos('下一步'):
            tap(pos('下一步'));done+=1;progress(cleared=done)
            print(f'确认战利品结算 {done}/{runs}',flush=True)
            if done==runs:return
            # Wait until the loot page has actually closed before counting another clear.
            for _ in range(20):
                time.sleep(.4)
                if not pos_on_frame(ctrl,'下一步'):break
            else:raise RuntimeError('战利品结算未关闭')
        elif any(w in words for w in ('获得EXP','获得经验','羁绊点数','羁绊等级','战斗结果','获得的经验','获得的羁绊','与从者的牵绊')):
            tap((960,790))
        elif ('BATTLE' in words.upper() or '战斗场次' in words or '回合数' in words) and (pos('Back') or pos('返回') or 'BATTLE SPEED' in words.upper() or pos('SPEED') or pos('战斗速度')):
            for fraction in (.1,.3,.5,.7,.9):tap((ctrl.centered_x(fraction),730))
        elif ('BATTLE' in words.upper() or '战斗场次' in words or '回合数' in words) and (pos('Attack') or pos('攻击')):
            tap(pos('Attack') or pos('攻击'))
        else:
            time.sleep(.5);continue
        deadline=time.monotonic()+90
    raise RuntimeError('国服当前编队刷本未确认下一画面：'+words)


def pos_on_frame(ctrl,word):
    img=ctrl.screencap(force_fresh=True,require_capture=True).resize((1920,1080))
    return ScreenDetector.find_text_coordinate(ScreenDetector.run_ocr(img),word)

