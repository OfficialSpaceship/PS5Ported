import unittest
from unittest.mock import patch

from tools.run_x11_check import read_display_number


class DisplayHandshakeTests(unittest.TestCase):
    def test_fragmented_digits_and_newline_are_read_before_reporting_ready(self):
        with patch("tools.run_x11_check.select.select", return_value=([7], [], [])), \
                patch("tools.run_x11_check.os.read", side_effect=[b"4", b"3", b"\n"]) as read:
            self.assertEqual(read_display_number(7), "43")
        self.assertEqual(read.call_count, 3)

    def test_end_of_pipe_without_the_newline_is_not_a_ready_display(self):
        with patch("tools.run_x11_check.select.select", return_value=([7], [], [])), \
                patch("tools.run_x11_check.os.read", side_effect=[b"43", b""]):
            with self.assertRaisesRegex(OSError, "complete startup reply"):
                read_display_number(7)

    def test_partial_reply_timeout_and_invalid_display_numbers_are_rejected(self):
        with patch("tools.run_x11_check.select.select", side_effect=[([7], [], []), ([], [], [])]), \
                patch("tools.run_x11_check.os.read", return_value=b"43"):
            with self.assertRaisesRegex(OSError, "finish starting"):
                read_display_number(7)
        for reply in (b"\n", b":43\n", b"43\n44\n", b"4x\n", b"9" * 32):
            with self.subTest(reply=reply), \
                    patch("tools.run_x11_check.select.select", return_value=([7], [], [])), \
                    patch("tools.run_x11_check.os.read", return_value=reply):
                with self.assertRaises(OSError):
                    read_display_number(7)
