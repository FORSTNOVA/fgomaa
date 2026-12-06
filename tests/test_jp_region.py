import json
import base64
import gzip
import zlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.parser.chaldea_parser import ChaldeaParser
from src.server.web_server import GlobalState
from src.workflows.battle_runner import resolve_battle_request
from src.workflows.jp_chaldea_import import import_backup
from src.strategy.quest_catalog import _jp_starter_catalog


class JapaneseRegionTests(unittest.TestCase):
    def test_saved_response_formats_and_region_guard(self):
        rows = {"userSvt": [{"svtId": 404200, "lv": 75}], "userEquip": [{"equipId": 20, "lv": 9}]}
        data = {"cache": {"replaced": rows}, "response": [{"nid": "login", "resCode": "00"}]}
        raw = json.dumps(data).encode()
        with tempfile.TemporaryDirectory() as tmp, patch('src.server.web_server.get_root_dir', return_value=Path(tmp)):
            path = Path(tmp) / "response.bin"
            for body in (raw, base64.b64encode(raw), gzip.compress(raw), zlib.compress(raw),
                         zlib.compress(raw)[2:-4]):
                path.write_bytes(body)
                saved = import_backup(path, GlobalState("JP"))
                self.assertEqual(saved.servants[404200].lv, 75)
                self.assertEqual(saved.mystic_codes, {20: 9})
            rows["globalUser"] = []
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "区服"):
                import_backup(path, GlobalState("JP"))
            data["response"][0]["resCode"] = "01"
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "成功"):
                import_backup(path, GlobalState("JP"))

    def test_chaldea_backup_file_persists_jp_and_preserves_it_on_region_mismatch(self):
        mapping = json.loads(Path('data/jp_collection_ids.json').read_text(encoding='utf8'))
        number = next(iter(mapping['basic_servant']))
        user = {'region': 'JP', 'servants': {number: {'cur': {'favorite': True, 'lv': 75}}},
                'mysticCodes': {'210': 7}}
        with tempfile.TemporaryDirectory() as tmp, patch('src.server.web_server.get_root_dir', return_value=Path(tmp)):
            backup = Path(tmp) / 'userdata.json'
            backup.write_text(json.dumps({'users': [user]}), encoding='utf-8-sig')
            import_backup(backup, GlobalState('JP'))
            backup.write_text(json.dumps({'users': [{**user, 'region': 'CN'}]}), encoding='utf8')
            with self.assertRaisesRegex(ValueError, '区服'):
                import_backup(backup, GlobalState('JP'))
            saved = GlobalState('JP').chaldea_parser
            self.assertEqual(saved.mystic_codes, {210: 7})
            self.assertEqual(next(iter(saved.servants.values())).lv, 75)

    def test_current_chaldea_user_maps_owned_collection_numbers(self):
        mapping = json.loads(Path('data/jp_collection_ids.json').read_text(encoding='utf8'))
        servant = next(k for k, v in mapping['basic_servant'].items() if v[0] == 404200)
        equip = next(k for k, v in mapping['basic_equip'].items() if v[0] == 9400340)
        parser = ChaldeaParser(region='JP')
        parser.parse_data({'curUserKey': 1, 'users': [{'region': 'CN'}, {
            'region': 'jp', 'servants': {servant: {'cur': {'favorite': True, 'npLv': 5}},
                                          '1': {'cur': {'favorite': False}}},
            'craftEssences': {equip: {'status': 2, 'lv': 70, 'limitCount': 4}},
            'mysticCodes': {'20': 6}}]})
        self.assertEqual(list(parser.servants), [404200])
        self.assertEqual((parser.servants[404200].lv, parser.servants[404200].np_lv), (1, 5))
        self.assertEqual(parser.craft_essences[9400340].lv, 70)
        self.assertEqual(parser.mystic_codes, {20: 6})

    def test_accounts_survive_reload_and_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch('src.server.web_server.get_root_dir', return_value=Path(tmp)):
            cn, jp = GlobalState(), GlobalState('JP')
            cn.import_account({'region': 'CN', 'servants': {'704000': {'cur': {'lv': 80}}}})
            jp.import_account({'region': 'JP', 'servants': {'404200': {'cur': {'lv': 90}}}})
            with self.assertRaisesRegex(ValueError, '区服'):
                jp.import_account(cn.chaldea_parser.export_data())
            self.assertEqual(list(GlobalState().chaldea_parser.servants), [704000])
            self.assertEqual(list(GlobalState('JP').chaldea_parser.servants), [404200])

    def test_simulation_rejects_cn_target_and_jp_device_execution(self):
        parser = ChaldeaParser(region='JP')
        parser.parse_data([{'svtId': 404200, 'lv': 80}])
        with patch('src.workflows.battle_runner.quest_bindings', return_value=_jp_starter_catalog()):
            with self.assertRaises(ValueError):
                resolve_battle_request({'quest_id': 'fuyuki_x_a'}, parser)
            with self.assertRaisesRegex(ValueError, '仅可模拟'):
                resolve_battle_request({'quest_id': 'atlas_jp_93000001', 'device_serial': 'test',
                                        'auto_battle': True}, parser)
