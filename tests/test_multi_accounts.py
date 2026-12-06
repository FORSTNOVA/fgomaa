"""Account isolation using two real subprocesses and deterministic device commands."""
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from src.server.accounts import Accounts, read_json


def simulated_task(profile, parser):
    from src.server import account_worker as worker
    from src.core.path_helper import get_root_dir
    assert parser.servants and get_root_dir() == worker.control.folder
    for n in range(500):
        worker.device_checkpoint(['adb','-s',profile['serial'],'shell'])
        worker.control.update(cleared=n+1)
        print(profile['serial'], n+1, flush=True)
        time.sleep(.02)


class AccountIsolation(unittest.TestCase):
    def test_parallel_pause_resume_stop_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = Accounts(tmp)
            with patch.object(mgr,'device',side_effect=lambda serial:serial), patch.object(mgr,'display',return_value=dict(width=1920,height=1080,mode='标准 16:9')):
                a,b = [mgr.create(label,'JP') for label in ('A','B')]
                for key,sid in [(a,204800),(b,100100)]:
                    mgr.action(dict(action='import',id=key,account={'region':'JP','servants':{str(sid):{'svt_id':sid,'lv':90}}}))
                spawn = subprocess.Popen
                def start(args, **kwargs):
                    return spawn([sys.executable,'-c',
                        'from src.server import account_worker as w; from tests.test_multi_accounts import simulated_task; w.execute=simulated_task; raise SystemExit(w.main())'], **kwargs)
                def row(key):
                    return next(x for x in mgr.snapshot() if x['id']==key)
                def wait(predicate):
                    end=time.monotonic()+20
                    while time.monotonic()<end:
                        if predicate(): return
                        time.sleep(.05)
                    self.fail(str(mgr.snapshot()))
                try:
                    with patch('src.server.accounts.subprocess.Popen',side_effect=start):
                        mgr.devices.selected_serial = 'device-A'
                        mgr.action(dict(action='start',id=a,task='farm',runs=3))
                        with self.assertRaisesRegex(ValueError,'正被另一个任务使用'):
                            mgr.action(dict(action='start',id=b,task='farm',runs=3))
                        mgr.devices.selected_serial = 'device-B'
                        mgr.action(dict(action='start',id=b,task='farm',runs=3))
                    wait(lambda: all(row(k)['cleared']>=2 for k in (a,b)))
                    mgr.action(dict(action='pause',id=a))
                    wait(lambda:row(a)['state']=='已暂停')
                    count=row(a)['cleared']
                    before=row(b)['cleared']
                    wait(lambda:row(b)['cleared']>=before+3)
                    self.assertEqual(row(a)['cleared'],count)
                    mgr.action(dict(action='resume',id=a))
                    wait(lambda:row(a)['cleared']>count)
                    mgr.action(dict(action='pause',id=a))
                    wait(lambda:row(a)['state']=='已暂停')
                    mgr.action(dict(action='stop',id=a))
                    wait(lambda:not mgr.busy(a))
                    self.assertEqual(row(a)['state'],'已停止')
                    before=row(b)['cleared']
                    wait(lambda:row(b)['cleared']>=before+3)
                    mgr.action(dict(action='stop',id=b))
                    wait(lambda:not mgr.busy(b))
                    for key,other in [(a,'device-B'),(b,'device-A')]:
                        self.assertNotIn(other,row(key)['log'])
                    self.assertNotEqual(read_json(mgr.folder(a)/'data/user_account.json'),read_json(mgr.folder(b)/'data/user_account.json'))
                    mgr.devices.selected_serial = 'device-A'
                    with patch('src.server.accounts.subprocess.Popen',side_effect=start):
                        mgr.action(dict(action='start',id=b,task='farm',runs=1))
                    wait(lambda: row(b)['cleared'] >= 1)
                    self.assertEqual(row(b)['device_serial'], 'device-A')
                    mgr.action(dict(action='stop',id=b))
                    wait(lambda:not mgr.busy(b))
                finally:
                    for process in mgr.processes.values():
                        if process.poll() is None: process.terminate()
                        process.wait(5)

    def test_unbound_create_rename_and_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = Accounts(tmp)
            key = mgr.create('日服小号', 'JP')
            snap = mgr.snapshot()
            self.assertEqual(len(snap), 1)
            self.assertEqual(snap[0]['device_kind'], '未选择')
            self.assertEqual(snap[0]['serial'], '')
            with self.assertRaisesRegex(ValueError, '选择目标设备'):
                mgr.action(dict(action='start', id=key, task='daily', runs=1))
            mgr.action(dict(action='rename', id=key, name='日服主力'))
            self.assertEqual(mgr.get_profile(key)['name'], '日服主力')
            mgr.action(dict(action='delete', id=key))
            self.assertEqual(mgr.snapshot(), [])

    def test_merged_jp_cn_account_selection_and_routes(self):
        import io
        import json
        from pathlib import Path
        from src.server import web_server as web

        with tempfile.TemporaryDirectory() as tmp:
            mgr = Accounts(tmp)
            jp_key = mgr.create('JP账号', 'JP')
            mgr.action(dict(action='import', id=jp_key, account={'region': 'JP', 'servants': {'404200': {'svt_id': 404200, 'lv': 80}}}))

            def call(method, path, body=None, cookie=''):
                raw = json.dumps(body).encode('utf-8') if body is not None else b''
                headers = {'Host': '127.0.0.1:18888', 'Origin': 'http://127.0.0.1:18888',
                           'Content-Type': 'application/json', 'Content-Length': str(len(raw))}
                if cookie:
                    headers['Cookie'] = cookie
                handler = web.MAARequestHandler.__new__(web.MAARequestHandler)
                handler.path = path
                handler.headers = headers
                handler.rfile = io.BytesIO(raw)
                handler.wfile = io.BytesIO()
                handler.request_version = 'HTTP/1.1'
                handler._headers_buffer = []
                handler.sent_headers = []
                handler.send_response = lambda code: setattr(handler, 'status_code', code)
                handler.send_header = lambda k, v: handler.sent_headers.append((k, v))
                handler.end_headers = lambda: web.MAARequestHandler.end_headers(handler)
                if method == 'GET':
                    handler.do_GET()
                else:
                    handler.do_POST()
                return handler.status_code, json.loads(handler.wfile.getvalue().decode('utf-8')), handler.sent_headers

            with patch.object(web, 'accounts', mgr), patch.dict(web._account_states, {}, clear=True):
                code, resp, hdrs = call('POST', '/api/accounts/select', {'id': jp_key})
                self.assertEqual(code, 200)
                self.assertEqual(resp['region'], 'JP')
                self.assertEqual(resp['account_id'], jp_key)
                cookie_header = f'fgomaa_account={jp_key}; fgomaa_region=JP'

                code, reg, _ = call('GET', '/api/region', cookie=cookie_header)
                self.assertEqual(code, 200)
                self.assertEqual(reg['region'], 'JP')
                self.assertEqual(reg['account_id'], jp_key)

                code, cat, _ = call('GET', '/api/quests/catalog', cookie=cookie_header)
                self.assertEqual(code, 200)
                self.assertTrue(cat['success'])

                code, team, _ = call('GET', '/api/auto_team?quest_id=daily_qp_extreme', cookie=cookie_header)
                self.assertEqual(code, 200)
                self.assertTrue(team['success'])

                code, weekly, _ = call('POST', '/api/solve_weekly', {'texts': ['クエストを3回クリアせよ']}, cookie=cookie_header)
                self.assertEqual(code, 200)
                self.assertTrue(weekly['success'])
