#!/usr/bin/env python3
"""Tests for dis9520.py. Every byte here is made up: no firmware is involved.

    python3 tools/test_dis9520.py
"""

from __future__ import annotations

import contextlib
import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dis9520  # noqa: E402
from dis9520 import decode, linear, listing, load_words, walk  # noqa: E402

JUNK = 0xB000  # matches nothing in the opcode table


def image(*words: int) -> bytes:
    return struct.pack(f"<{len(words)}H", *words)


def one(*words: int, pc: int = 0) -> tuple[str, str, int, int | None]:
    ins = decode(tuple(words), pc)
    return ins.mnemonic, ins.operands, ins.size, ins.target


class TestLoading(unittest.TestCase):
    def test_words_are_little_endian(self):
        self.assertEqual(load_words(b"\x12\x0d\x22\x00"), (0x0D12, 0x0022))

    def test_odd_length_is_rejected(self):
        with self.assertRaises(ValueError):
            load_words(b"\x12\x0d\x22")

    def test_empty_file_is_rejected(self):
        with self.assertRaises(ValueError):
            load_words(b"")


class TestDecode(unittest.TestCase):
    def test_literal(self):
        self.assertEqual(one(0x0D12), ("MOVLW", "0x12", 1, None))
        self.assertEqual(one(0x0F00), ("RETLW", "0x00", 1, None))

    def test_fixed_words(self):
        self.assertEqual(one(0x0022)[0], "RETURN")
        self.assertEqual(one(0x0020)[0], "RETFIE")
        self.assertEqual(one(0x000D)[0], "TBLRD*+")

    def test_access_bank_splits_at_0x60(self):
        self.assertEqual(one(0x9E5F)[1], "0x05F")
        self.assertEqual(one(0x9E60)[1], "0xF60")
        self.assertEqual(one(0x9EDE), ("MOVWF", "POSTINC2", 1, None))

    def test_banked_operand_is_not_resolved(self):
        self.assertEqual(one(0xA1F2), ("MOVF", "BSR:F2, W", 1, None))

    def test_destination_bit(self):
        self.assertEqual(one(0x1805)[1], "0x005, W")
        self.assertEqual(one(0x1A05)[1], "0x005, F")
        self.assertEqual(one(0x1B05)[1], "BSR:05, F")

    def test_bit_operations(self):
        self.assertEqual(one(0x4605), ("BSF", "0x005, 3", 1, None))
        self.assertEqual(one(0x7FD8), ("BTFSC", "BSR:D8, 7", 1, None))
        self.assertEqual(one(0x60D8), ("BCF", "STATUS, 0", 1, None))

    def test_call_and_goto_take_a_20_bit_word_target(self):
        self.assertEqual(one(0xDCD8, 0xF00D), ("CALL", "0DD8", 2, 0x0DD8))
        self.assertEqual(one(0xDF54, 0xF000), ("GOTO", "0054", 2, 0x0054))

    def test_movff(self):
        self.assertEqual(one(0x3FD8, 0xF123), ("MOVFF", "STATUS, 0x123", 2, None))

    def test_lfsr(self):
        self.assertEqual(one(0xDE21, 0xF034), ("LFSR", "2, 0x134", 2, None))

    def test_two_word_prefix_without_its_operand_word(self):
        self.assertEqual(one(0xDC10, 0x0022)[0], ".word")
        self.assertEqual(one(0xDC10)[0], ".word")  # last word of the image
        self.assertEqual(one(0xDC10, 0x0022)[2], 1)

    def test_relative_branches(self):
        words = (0,) * 10 + (0xE002, 0xE7FF, 0xE823, 0xD0FE, 0xD101)
        self.assertEqual(one(*words, pc=10), ("BRA", "000D", 1, 13))
        self.assertEqual(one(*words, pc=11), ("BRA", "000B", 1, 11))
        self.assertEqual(one(*words, pc=12), ("RCALL", "0030", 1, 0x30))
        self.assertEqual(one(*words, pc=13), ("BZ", "000C", 1, 12))
        self.assertEqual(one(*words, pc=14), ("BNZ", "0010", 1, 16))

    def test_unknown_word(self):
        self.assertEqual(one(JUNK), (".word", "0xB000", 1, None))

    def test_lone_f_word(self):
        self.assertEqual(one(0xF123)[0], "FILL_OR_NOP?")

    def test_tables_do_not_overlap(self):
        # Every high byte belongs to at most one table, so the order of the
        # checks in decode() cannot change a result.
        for high in range(0x100):
            claims = [
                high >> 4 == dis9520.MOVFF_NIBBLE or high in (dis9520.CALL, dis9520.LFSR, dis9520.GOTO),
                high in dis9520.CONDITIONAL,
                high >> 4 == 0xE,
                high in dis9520.LITERAL,
                high & 0xFC in dis9520.FILE_DEST,
                high & 0xFE in dis9520.FILE_ONLY,
                high >> 4 in dis9520.BIT,
                high >> 4 == 0xF,
            ]
            self.assertLessEqual(sum(claims), 1, f"high byte {high:02X}")


class TestWalk(unittest.TestCase):
    #  0  GOTO 0004        entry, jumps over junk
    #  2  junk
    #  3  junk
    #  4  MOVLW 0x01
    #  5  BTFSC 0x005, 0   skip: both 6 and 8 follow
    #  6  GOTO 000A        two words, so the skip lands on 8
    #  8  RETURN
    #  9  junk
    # 10  RETLW 0x07
    # 11  junk
    PROGRAM = (
        0xDF04, 0xF000, JUNK, JUNK, 0x0D01, 0x7005, 0xDF0A, 0xF000,
        0x0022, JUNK, 0x0F07, JUNK,
    )

    def test_follows_jumps_and_both_sides_of_a_skip(self):
        self.assertEqual(walk(self.PROGRAM, (0,)), {0, 4, 5, 6, 8, 10})

    def test_call_is_assumed_to_return(self):
        program = (0xDC04, 0xF000, 0x0022, JUNK, 0x0022)
        self.assertEqual(walk(program, (0,)), {0, 2, 4})

    def test_stops_on_a_word_that_does_not_decode(self):
        self.assertEqual(walk((0x0D01, JUNK, 0x0022), (0,)), {0, 1})

    def test_entries_and_targets_outside_the_image_are_ignored(self):
        self.assertEqual(walk((0xDFFF, 0xF0FF), (0, 0x3C00)), {0})

    def test_linear_steps_over_operand_words(self):
        self.assertEqual(linear(self.PROGRAM, 0, 12), [0, 2, 3, 4, 5, 6, 8, 9, 10, 11])
        self.assertEqual(linear(self.PROGRAM, 4, 9), [4, 5, 6, 8])


class TestOutput(unittest.TestCase):
    def test_listing_lines(self):
        lines = listing(TestWalk.PROGRAM, (0,))
        self.assertEqual(lines[0], "0000 0000  DF04 F000  GOTO          0004")
        self.assertEqual(lines[1], "0004 0008  0D01       MOVLW         0x01")
        self.assertEqual(lines[-1], "000A 0014  0F07       RETLW         0x07")
        self.assertEqual(len(lines), 6)

    def test_range_limits_the_listing(self):
        lines = listing(TestWalk.PROGRAM, (0,), start=5, end=9)
        self.assertEqual([line[:4] for line in lines], ["0005", "0006", "0008"])

    def test_straight_listing_marks_what_the_walk_did_not_reach(self):
        lines = listing(TestWalk.PROGRAM, (0,), straight=True)
        self.assertEqual(lines[1], "0002 0004  B000      *.word         0xB000")
        self.assertEqual(lines[3], "0004 0008  0D01       MOVLW         0x01")

    def test_check_reports_a_clean_fit_and_a_bad_one(self):
        clean = "\n".join(dis9520.check(TestWalk.PROGRAM, (0,), "0" * 64))
        self.assertIn("instructions reached       6 (2 of them two words)", clean)
        self.assertIn("does not decode    0", clean)
        self.assertIn("image the table came from  no", clean)
        # A jump into the operand word of the GOTO at 0, then junk.
        bad = "\n".join(dis9520.check((0xDF01, 0xF000, JUNK), (0,), "0" * 64))
        self.assertIn("starting on another's operand     1  at 0001", bad)

    def _run(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dis9520.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "made-up.bin"
            path.write_bytes(image(*TestWalk.PROGRAM))
            before = path.read_bytes()

            code, out, _ = self._run(str(path), "--entry", "0")
            self.assertEqual(code, 0)
            self.assertEqual(out.splitlines()[0], dis9520.HEADER)
            self.assertEqual(len(out.splitlines()), 7)

            code, out, _ = self._run(str(path), "--linear", "--start", "4", "--end", "9")
            self.assertEqual(len(out.splitlines()), 5)

            code, out, _ = self._run(str(path), "--check")
            self.assertEqual(code, 0)
            self.assertIn("24 bytes, 12 words", out)

            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_unreadable_or_malformed_file_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err = self._run(str(Path(tmp) / "missing.bin"))
            self.assertEqual((code, out), (2, ""))
            self.assertIn("missing.bin", err)
            odd = Path(tmp) / "odd.bin"
            odd.write_bytes(b"\x00\x00\x00")
            self.assertEqual(self._run(str(odd))[0], 2)


if __name__ == "__main__":
    unittest.main()
