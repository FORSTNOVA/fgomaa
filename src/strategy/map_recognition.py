"""地图地名识别：公开坐标只辅助定位，点击位置必须来自实际OCR文字框。"""
from itertools import combinations
from statistics import median

from src.strategy.ordeal_navigation import normalize


def center(box):
    return tuple(sum(p[i] for p in box)/len(box) for i in (0,1))


def map_spots(war, map_id):
    # 同名不同地点不能作为锚点，也不能通过近似文字消除这种歧义。
    groups={}
    for spot in war['spots']:
        if spot['mapId']==map_id and spot['name'].strip('？? '):
            groups.setdefault(normalize(spot['name']),{})[(spot['x'],spot['y'])]=spot
    return {name:next(iter(rows.values())) for name,rows in groups.items() if len(rows)==1}


def landmarks(ocr, spots):
    found={}
    for box,text,score in ocr:
        x,y=center(box);name=normalize(text)
        if float(score)>=.55 and 80<x<1840 and 180<y<850 and name in spots:
            found.setdefault(name,[]).append((spots[name],x,y))
    # 重复OCR框不增加支持数量，屏幕上重复的同名文字也不能用来估算位置。
    return [rows[0] for rows in found.values() if
            max(r[1] for r in rows)-min(r[1] for r in rows)<30 and
            max(r[2] for r in rows)-min(r[2] for r in rows)<30]


def project_target(anchors, target):
    """两轴都要有跨度和一致的正向缩放，不用单地标推测值授权近似文字点击。"""
    if len(anchors)<2:return None
    scales=[]
    for axis,span in [(0,120),(1,70)]:
        samples=[]
        for a,b in combinations(anchors,2):
            distance=b[0][('x','y')[axis]]-a[0][('x','y')[axis]]
            if abs(distance)>=span:
                scale=(b[axis+1]-a[axis+1])/distance
                if .3<scale<6:samples.append(scale)
        if not samples:return None
        scales.append(median(samples))
    sx,sy=scales
    if not .65<sx/sy<1.55:return None
    tx=median(x-sx*s['x'] for s,x,y in anchors)
    ty=median(y-sy*s['y'] for s,x,y in anchors)
    inliers=[a for a in anchors if abs(a[1]-sx*a[0]['x']-tx)<45 and abs(a[2]-sy*a[0]['y']-ty)<45]
    if len(inliers)<2 or len(inliers)<.7*len(anchors):return None
    return sx*target['x']+tx,sy*target['y']+ty,len(inliers)


def one_character_apart(a,b):
    if a==b:return True
    if min(len(a),len(b))<3 or max(len(a),len(b))<4 or abs(len(a)-len(b))>1:return False
    if len(a)==len(b):return sum(x!=y for x,y in zip(a,b))==1
    if len(a)>len(b):a,b=b,a
    return any(b[:i]+b[i+1:]==a for i in range(len(b)))


def unique_near_name(text,war,map_id):
    value=normalize(text)
    # 保留重复地点的歧义，不把它们从候选词典删除后误认成唯一名字。
    names={normalize(s['name']) for s in war['spots'] if s['mapId']==map_id and s['name'].strip('？? ')}
    matches=[n for n in names if one_character_apart(value,n)]
    return matches[0] if len(matches)==1 and matches[0] in map_spots(war,map_id) else None


def read_target_label(image,ocr,war,target,projection):
    """须同时满足多地标几何、唯一近似地名及两种局部OCR一致。"""
    from PIL import Image,ImageOps
    from src.strategy.screen_detector import ScreenDetector
    if not isinstance(image,Image.Image) or projection is None:return None
    px,py,_=projection;name=normalize(target['name'])
    if not (180<px<1740 and 205<py<800):return None
    half=max(150,min(330,len(name)*24+30))
    left,top,right,bottom=round(max(80,px-half)),round(py-42),round(min(1840,px+half)),round(py+42)
    frame=image.convert('RGB').resize((1920,1080))
    crop=frame.crop((left,top,right,bottom))
    contrast=ImageOps.autocontrast(ImageOps.grayscale(crop)).convert('RGB')
    readings=[]
    for sample,scale in [(crop,2),(contrast,2),(crop,3)]:
        candidates=[]
        for box,text,score in ScreenDetector.run_ocr(sample.resize((sample.width*scale,sample.height*scale))):
            x,y=center(box);x,y=left+x/scale,top+y/scale
            if (float(score)>=.6 and abs(x-px)<65 and abs(y-py)<35
                    and unique_near_name(text,war,target['mapId'])==name):
                candidates.append((x,y,text))
        if len(candidates)==1:readings.append(candidates[0])
        if len(readings)>=2:
            if max(r[0] for r in readings)-min(r[0] for r in readings)<30 and max(r[1] for r in readings)-min(r[1] for r in readings)<20:
                return round(median(r[0] for r in readings)),round(median(r[1] for r in readings)),[r[2] for r in readings]
    return None
