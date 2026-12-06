import threading
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src.core.device_manager import DeviceInfo, DeviceManager
from src.server.web_server import GlobalState


def device(serial, state='device'):
    return DeviceInfo(serial=serial, state=state, is_emulator=True)


class TestDeviceConnections(unittest.TestCase):
    def setUp(self):
        with patch.object(DeviceManager, 'find_adb', return_value='shared-adb'):
            self.manager = DeviceManager()
        self.manager.scan_and_connect_emulators = Mock()
        self.manager.run_adb = Mock(return_value=(0, 'FGOMAA_CONNECTED'))

    def test_offline_and_nonresponsive_transports_are_not_available(self):
        m = self.manager
        m.get_connected_devices = Mock(return_value=[device('old', 'offline'), device('live'), device('ghost')])
        m.run_adb.side_effect = lambda args, **kw: (0, 'FGOMAA_CONNECTED') if args[1] == 'live' else (-1, 'timeout')
        self.assertEqual([d.serial for d in m.get_available_devices()], ['live'])
        self.assertEqual(m.select_device().serial, 'live')
        m.scan_and_connect_emulators.assert_not_called()
        self.assertFalse(any(c.args[0][1] == 'old' for c in m.run_adb.call_args_list))

    def test_explicit_selection_is_shared_by_automatic_consumers(self):
        m = self.manager
        m.get_connected_devices = Mock(return_value=[device('a'), device('b')])
        self.assertEqual(m.select_device('b').serial, 'b')
        self.assertEqual(m.select_device().serial, 'b')
        self.assertEqual(m.get_available_devices()[0].serial, 'b')

    def test_multiple_devices_require_selection(self):
        self.manager.get_connected_devices = Mock(return_value=[device('a'), device('b')])
        with self.assertRaisesRegex(ValueError, '多个'):
            self.manager.select_device()

    def test_explicit_choice_survives_restart_and_rechecks_target(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "profile" / "device_selection.json"
            m = DeviceManager(selection_path=path)
            m.get_connected_devices = Mock(return_value=[device('phone'), device('mumu')])
            m._responsive = Mock(return_value=True)
            m.select_device('mumu')
            restored = DeviceManager(selection_path=path)
            restored._responsive = Mock(return_value=False)
            with self.assertRaisesRegex(RuntimeError, 'mumu'):
                restored.select_device()
            restored._responsive.assert_called_once_with('mumu', fresh=True)

    def test_invalid_selection_requires_new_explicit_choice(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "device.json"
            path.write_text("truncated", encoding="utf-8")
            m = DeviceManager(selection_path=path)
            with self.assertRaisesRegex(ValueError, '重新选择'):
                m.select_device()
            m.get_connected_devices = Mock(return_value=[device('mumu')])
            m._responsive = Mock(return_value=True)
            m.select_device('mumu')
            self.assertEqual(DeviceManager(selection_path=path).selected_serial, 'mumu')

    def test_explicit_requirement_does_not_use_remembered_device(self):
        self.manager.selected_serial = 'a'
        with self.assertRaisesRegex(ValueError, '明确'):
            self.manager.select_device(require_explicit=True)
        self.manager.run_adb.assert_not_called()

    def test_reconnects_only_requested_tcp_address(self):
        m = self.manager
        m.get_connected_devices = Mock(return_value=[device('127.0.0.1:16417')])
        m.run_adb.side_effect = [(1, 'offline'), (0, 'connected'), (0, 'FGOMAA_CONNECTED')]
        self.assertEqual(m.select_device('127.0.0.1:16417').serial, '127.0.0.1:16417')
        self.assertEqual(m.run_adb.call_args_list[1].args[0], ['connect', '127.0.0.1:16417'])

    def test_failed_explicit_or_remembered_device_never_switches_target(self):
        m = self.manager
        m.selected_serial = '127.0.0.1:16416'
        m.run_adb.return_value = (1, 'offline')
        m.get_connected_devices = Mock(return_value=[device('other')])
        with self.assertRaisesRegex(RuntimeError, '未切换'):
            m.select_device()
        self.assertEqual(m.selected_serial, '127.0.0.1:16416')
        m.scan_and_connect_emulators.assert_not_called()

    def test_list_refresh_uses_brief_health_cache_but_task_rechecks(self):
        m = self.manager
        m.get_connected_devices = Mock(return_value=[device('a')])
        m.get_available_devices(); m.get_available_devices()
        self.assertEqual(m.run_adb.call_count, 1)
        m.select_device('a')
        self.assertEqual(m.run_adb.call_count, 2)

    def test_unavailable_discovery_scans_are_throttled(self):
        m = self.manager
        m.get_connected_devices = Mock(return_value=[])
        m.get_available_devices(); m.get_available_devices()
        m.scan_and_connect_emulators.assert_called_once()

    def test_preview_follows_selection_and_adb_path(self):
        state = GlobalState.__new__(GlobalState)
        state.device_mgr = self.manager
        state._preview_lock = threading.Lock()
        state._controller = Mock(device_serial='a', adb_path='old-adb')
        self.manager.get_connected_devices = Mock(return_value=[device('b')])
        self.manager.select_device('b')
        with patch('src.server.web_server.FGOController') as controller:
            state.capture_preview()
            controller.assert_called_once_with(device_serial='b', adb_path='shared-adb', log_callback=state.add_log)
            controller.return_value.screencap.assert_called_once_with(require_capture=True)
