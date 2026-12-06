"""Scan Japanese Master Missions, solve remaining objectives, farm and verify rewards."""
import re
import time
import unicodedata
from pathlib import Path
import json
import cv2
import numpy as np
from PIL import Image
from src.core.ocr import create_ocr

from src.core.path_helper import get_resource_path
from src.server.accounts import write_json
from src.solver.mission_solver import MasterMissionSolver, MissionRequirement, QuestInfo


def norm(text):
    return re.sub(r'[\s「」『』【】\[\]・－ー\-]', '', unicodedata.normalize('NFKC',text))


TRAITS={'地':'attributeEarth','天':'attributeSky','人':'attributeHuman','超巨大':'superGiant',
        '男性':'genderMale','女性':'genderFemale','人型':'humanoid','猛獣':'wildbeast','魔性':'demonic',
        '神性':'divine','死霊':'undead','竜':'dragon','機械':'mechanical','秩序':'alignmentLawful',
        '混沌':'alignmentChaotic','中立':'alignmentNeutral'}


def objective(title):
    title=norm(title).split('(')[0]
    if 'マスタ' in title or 'すべてのデイリ' in title or 'すベてのデイリ' in title:
        return 'summary',0
    match=re.fullmatch(r'クエストを(\d+)[回ロ口]クリアせよ',title)
    if match:return 'quest_clears',int(match[1])
    match=re.match(r'サ[ヴバ]ァントを(\d+)騎倒せ',title)
    if match:return 'servant',int(match[1])
    match=re.match(r'(.+?)(?:の力|特性|属性)を持つ(敵|サ[ヴバ]ァント)を(\d+)[体騎]倒せ',title)
    if match and match[1] in TRAITS:
        return TRAITS[match[1]]+('&servant' if match[2]!='敵' else ''),int(match[3])
    raise ValueError('未支持的日服任务条件：'+title)


CHAPTERS={'fuyuki':'冬木','orleans':'オルレアン','septem':'セプテム','okeanos':'オケアノス','london':'ロンドン','america':'イプルーリバスウナム','giants':'ゲッテルデメルング'}


def plan(requirements):
    solver=MasterMissionSolver()
    sources=json.loads(get_resource_path('data/laplace/weekly_enemy_sources.json').read_bytes())
    sources['giants_garden']={'quest_id':93030303,'phase':3}
    quests=[]
    for key,source in sources.items():
        path=get_resource_path(f"data/laplace/public/JP/quest/{source['quest_id']}_{source['phase']}.json")
        data=json.loads(path.read_bytes())
        enemies=[{t['name'] for t in enemy['traits']} for stage in data['stages'] for enemy in stage['enemies']]
        yields={req.trait:sum(set(req.trait.split('&'))<=traits for traits in enemies) for req in requirements}
        yields['quest_clears']=1
        quests.append(QuestInfo(id=key,war=CHAPTERS[key.split('_')[0]],spot=data['spotName'],name=data['name'],
                                ap=data['consume'],traits=yields,enemies_count=len(enemies)))
    solver.quests=quests
    result=solver.solve(requirements)
    if not result.success:raise ValueError(result.message)
    return result


class JapaneseMissions:
    def __init__(self, combat, control, farm):
        self.combat=combat
        self.ctrl=combat.ctrl
        self.control=control
        self.farm=farm
        self.ocr=create_ocr(rec_model_path=str(get_resource_path('data/jp_battle_ui/japan_rec.onnx')))

    def rows(self,frame):
        rows,_=self.ocr(np.asarray(frame.convert('RGB'))[:,:,::-1].copy())
        return [(sum(x for x,y in b)/4,sum(y for x,y in b)/4,norm(t)) for b,t,s in rows or [] if float(s)>=.55]

    def template(self,frame,name,box):
        with Image.open(get_resource_path(f'data/jp_battle_ui/mission_{name}.png')) as ref:
            a=np.asarray(frame.crop(box).convert('L'));b=np.asarray(ref.convert('L'))
        return cv2.matchTemplate(a,b,cv2.TM_CCOEFF_NORMED)[0,0]>.94 and cv2.absdiff(a,b).mean()<16

    def locate(self,rows,word,box):
        x1,y1,x2,y2=box
        return next(((int(x),int(y)) for x,y,t in rows if x1<=x<=x2 and y1<=y<=y2 and norm(word) in t),None)

    def click_word(self,word,box,scroll=False):
        for _ in range(20 if scroll else 5):
            rows=self.rows(self.combat.frame());p=self.locate(rows,word,box)
            if p:
                self.ctrl.click(*p,delay_after=1.2);return
            if scroll:self.ctrl.swipe(1360,900,1360,480,350)
            time.sleep(.4)
        raise RuntimeError('日服页面未找到 '+word)

    def missions(self,tab):
        frame=self.combat.frame()
        if not any(self.combat.matches(frame,k) for k in ('daily','weekly')):
            if self.template(frame,'terminal',(35,17,243,102)):
                self.ctrl.click(802,1000,delay_after=1)
            elif not self.locate(self.rows(frame),'マスタ',(880,0,1900,145)):
                raise ValueError('请从日服终端大厅或御主任务页启动')
        self.ctrl.click(965 if tab=='daily' else 1167,211,delay_after=.8)
        frame=self.combat.frame()
        if not self.combat.matches(frame,tab):raise RuntimeError('未确认目标任务标签')
        goal=4 if tab=='daily' else 7
        box=(1509,296,1590,340) if tab=='daily' else (1293,296,1380,340)
        if self.template(frame,tab+'_complete',box):
            return goal,goal,[]
        # Scan from the top. Associate each progress row with its own title above.
        for _ in range(4):self.ctrl.swipe(1350,440,1350,930,300)
        cards={}; claimed=None
        for _ in range(18):
            rows=self.rows(self.combat.frame())
            counter=next((re.fullmatch(r'(\d+)/'+str(goal),t) for x,y,t in rows if box[0]-15<x<box[2]+15 and 284<y<348 and re.fullmatch(r'(\d+)/'+str(goal),t)),None)
            if counter:claimed=int(counter[1])
            for x,y,title in rows:
                if not (900<=x<=1640 and 393<y<1008):continue
                if not any(k in title for k in ('倒せ','クリアせよ','マスタミッション','のデイリミッション')):continue
                trait,total=objective(title)
                if trait=='summary':cards[('summary',0)]=0;continue
                nearby=[t for px,py,t in rows if 890<px<1050 and 78<py-y<162]
                for p in nearby:
                    m=re.fullmatch(r'([0-9O]+)/(\d+)',p)
                    if m and int(m[2])==total and int(m[1].replace('O','0'))<=total:
                        cards[trait,total]=int(m[1].replace('O','0'))
            if len(cards)==goal and claimed is not None:break
            self.ctrl.swipe(1310,825,1310,615,420)
        if len(cards)!=goal or claimed is None:raise ValueError(f'日服任务未完整识别：{len(cards)}/{goal}')
        req=[MissionRequirement(trait=t,count=n-cur,progress_cur=cur,progress_total=n,description=t) for (t,n),cur in cards.items() if t!='summary' and cur<n]
        return claimed,goal,req

    def terminal(self):
        for _ in range(5):
            frame=self.combat.frame()
            if self.template(frame,'terminal',(35,17,243,102)):return
            rows=self.rows(frame)
            p=self.locate(rows,'閉じる',(0,0,255,125)) or self.locate(rows,'タミナル',(0,0,255,125))
            if not p:raise RuntimeError('无法确认返回终端的入口')
            self.ctrl.click(*p,delay_after=1.5)
        raise RuntimeError('未返回终端大厅')

    def visual_position(self,frame,name,box):
        x1,y1,x2,y2=box
        with Image.open(get_resource_path(f'data/jp_battle_ui/mission_{name}.png')) as source:
            ref=np.asarray(source.convert('RGB'))
        view=np.asarray(frame.convert('RGB'))[y1:y2,x1:x2]
        scores=cv2.matchTemplate(view,ref,cv2.TM_CCOEFF_NORMED)
        _,score,_,(x,y)=cv2.minMaxLoc(scores)
        if score>.9:
            return x1+x+ref.shape[1]//2,y1+y+ref.shape[0]//2

    def first_record(self):
        for step in range(23):
            point=self.visual_position(self.combat.frame(),'record1',(975,140,1825,982))
            if point:
                self.ctrl.click(*point,delay_after=1)
                return
            top,bottom=(870,465) if step<18 else (400,700)
            self.ctrl.swipe(1360,top,1360,bottom,400)
        raise RuntimeError('日服终端未找到主线第一部')

    def enter_quest(self,q):
        self.terminal()
        right=(970,145,1830,990)
        if q.war!=CHAPTERS['giants']:
            self.first_record()
        self.click_word(q.war,right,True)
        # Search the map in overlapping moves. Only the verified node may be opened.
        moves=[(1050,840,1050,350),(1450,650,550,650),(1450,650,550,650),(1000,840,1000,340),
               (550,650,1450,650),(550,650,1450,650),(1000,340,1000,840),(1000,340,1000,840)]
        for move in [None,*moves]:
            if move:self.ctrl.swipe(*move,420)
            frame=self.combat.frame()
            if q.quest_id=='fuyuki_x_a':
                p=self.visual_position(frame,'fuyuki_x_a',(15,65,1910,970))
            else:
                p=self.locate(self.rows(frame),q.spot,(15,65,1910,970))
            if p:
                self.ctrl.click(*p,delay_after=.9);break
        else:raise RuntimeError('地图节点未识别：'+q.spot)
        if q.quest_id=='fuyuki_x_a':
            title=self.visual_position(self.combat.frame(),'x_a_title',(930,125,1810,970))
            if not title:raise ValueError('未确认冬木屋敷跡自由关卡')
            self.ctrl.click(*title,delay_after=1.2)
        else:
            self.click_word(q.name,(930,125,1810,970))
        for _ in range(24):
            f=self.combat.frame()
            if self.combat.matches(f,'support_title') and self.combat.matches(f,'support_refresh'):
                self.ctrl.click(1255,440,delay_after=1.2)
            if self.combat.matches(f,'party_title'):return
            time.sleep(.6)
        raise RuntimeError('未能进入编队确认')

    def run(self,tab):
        for cycle in range(10):
            done,total,req=self.missions(tab)
            print(f'{tab} 实机 {done}/{total}',flush=True)
            if done==total:
                self.combat.frame().save(self.control.run/(tab+'_verified.png'))
                self.control.update(missions=f'{done}/{total}');return
            if not req:
                self.click_word('まとめて受け取る',(1620,269,1900,367))
                self.click_word('受け取る',(1000,830,1500,1010))
                self.click_word('閉じる',(620,690,1320,1000));continue
            result=plan(req)
            write_json(self.control.run/f'{tab}_plan_{cycle}.json',result.model_dump(mode='json'))
            q=result.plans[0]
            self.enter_quest(q)
            self.farm(self.combat,q.runs)
            self.click_word('閉じる',(400,755,900,970))
            self.terminal()
        raise RuntimeError('未能核验全部任务完成')

