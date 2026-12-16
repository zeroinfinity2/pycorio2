"""Exercise serial adapter behavior without requiring pyserial or real hardware."""
import sys
import types
import unittest
from unittest.mock import Mock, patch

from pycorio2.transport import SerialTransport


class SerialAdapterTests(unittest.TestCase):
    def test_serial_configuration_and_io(self):
        mock_port = Mock()
        mock_port.in_waiting = 3
        factory = Mock(return_value=mock_port)
        with patch.dict(sys.modules, {"serial": types.SimpleNamespace(Serial=factory)}):
            transport = SerialTransport("COM9")
        factory.assert_called_once_with("COM9", baudrate=57600, bytesize=8,
                                        parity="N", stopbits=1, timeout=0.2,
                                        write_timeout=3.0)
        mock_port.read.side_effect = [b"F", b"440", b""]
        self.assertEqual(transport.recv(4096), b"F440")
        with self.assertRaises(TimeoutError):
            transport.recv(4096)
        mock_port.write.return_value = 4
        transport.send(b"test")
        mock_port.write.return_value = 2
        with self.assertRaises(OSError):
            transport.send(b"test")
        transport.close()
        mock_port.close.assert_called_once()
