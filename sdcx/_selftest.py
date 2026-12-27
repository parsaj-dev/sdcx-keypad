"""Offline tests for the byte packing and the keycode parser.

Run with: python3 -m sdcx._selftest

Nothing here touches hardware. Everything the driver writes to the device is
built by a pure function first, so the packing can be checked against the wire
formats in docs/PROTOCOL.md §3.3 and §3.5 without a keypad plugged in.
"""

from __future__ import annotations

import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

from . import __version__, cli
from .cli import build_parser, main
from .device import DeviceInfo, SdcxError
from .keycodes import (
    TYPE_CONSUMER,
    TYPE_CONTROL,
    TYPE_MACRO,
    TYPE_STANDARD,
    describe,
    lookup,
    parse_keycode,
)
from .protocol import (
    MACRO_AREA_SIZE,
    MACRO_INDEX_SIZE,
    STEP_FLAG_LAST,
    STEP_FLAG_PRESS,
    STEP_KEYBOARD,
    Macro,
    MacroStep,
    decode_macros,
    encode_macros,
    macro_from_sequence,
    u16le,
)


class TestKeycodeParsing(unittest.TestCase):
    def test_plain_key(self):
        self.assertEqual(parse_keycode("f5").wire, (TYPE_STANDARD, 0, 62, 0))

    def test_case_and_separator_tolerance(self):
        for text in ("ctrl+c", "Ctrl + C", "ctrl-c", "CONTROL_C", "  ctrl  +  C  "):
            with self.subTest(text=text):
                self.assertEqual(parse_keycode(text).wire, (TYPE_STANDARD, 0x01, 6, 0))

    def test_multiple_modifiers(self):
        # LCTRL | LSHIFT = 0x03, "s" is usage 22.
        self.assertEqual(parse_keycode("ctrl+shift+s").wire, (TYPE_STANDARD, 0x03, 22, 0))

    def test_right_hand_modifiers(self):
        self.assertEqual(parse_keycode("ralt+a").wire, (TYPE_STANDARD, 0x40, 4, 0))

    def test_aliases(self):
        self.assertEqual(parse_keycode("esc"), lookup("escape"))
        self.assertEqual(parse_keycode("super+l").wire, (TYPE_STANDARD, 0x08, 15, 0))

    def test_consumer_and_control(self):
        self.assertEqual(parse_keycode("volume_up").wire, (TYPE_CONSUMER, 233, 0, 0))
        self.assertEqual(parse_keycode("light_switch").wire, (TYPE_CONTROL, 0, 0, 0))

    def test_macro_forms(self):
        for text in ("macro:3", "macro3", "M3", "m3"):
            with self.subTest(text=text):
                self.assertEqual(parse_keycode(text).wire, (TYPE_MACRO, 3, 1, 0))

    def test_raw_escape_hatch(self):
        self.assertEqual(parse_keycode("raw:32,1,6,0").wire, (TYPE_STANDARD, 1, 6, 0))
        self.assertEqual(parse_keycode("raw:0x20,0x01,0x06,0").wire, (TYPE_STANDARD, 1, 6, 0))

    def test_trailing_separator_is_a_key(self):
        self.assertEqual(parse_keycode("ctrl+-").wire, (TYPE_STANDARD, 0x01, 45, 0))

    def test_refusals_are_actionable(self):
        for text in ("", "nonsense", "ctrl+nonsense", "ctrl+shift", "ctrl+volume_up", "raw:1,2"):
            with self.subTest(text=text):
                with self.assertRaises(SdcxError):
                    parse_keycode(text)


class TestDescribe(unittest.TestCase):
    def test_round_trip(self):
        for text in ("f5", "ctrl+c", "volume_up", "macro:3", "mouse_left", "light_switch"):
            with self.subTest(text=text):
                code = parse_keycode(text)
                rendered = describe(*code.wire)
                self.assertEqual(parse_keycode(rendered).wire, code.wire)

    def test_unset_and_unknown(self):
        self.assertEqual(describe(0, 0, 0, 0), "unset")
        self.assertEqual(describe(200, 1, 2, 3), "raw:200,1,2,3")


class TestWireHelpers(unittest.TestCase):
    def test_u16le(self):
        self.assertEqual(u16le(0), [0, 0])
        self.assertEqual(u16le(56), [56, 0])
        self.assertEqual(u16le(300), [44, 1])


class _FakeTransport:
    """Records what would have gone to the device, and replays canned reads."""

    def __init__(self, responses: list[bytes] | None = None):
        self.written: list[list[int]] = []
        # Frames sent with write() alone, that is, without waiting for a reply.
        self.unacknowledged: list[list[int]] = []
        self.responses = responses or []

    def write(self, payload):
        self.written.append(list(payload))
        self.unacknowledged.append(list(payload))

    def request(self, payload):
        self.written.append(list(payload))
        return self.responses.pop(0) if self.responses else bytes(64)

    def close(self):
        pass


def _fake_pad():
    from .layouts import get_layout
    from .protocol import Keypad

    pad = Keypad.__new__(Keypad)
    pad.transport = _FakeTransport()
    pad.info = None
    pad.layout = get_layout(0x0816, 0x246F)
    return pad


class TestInfo(unittest.TestCase):
    def test_single_layer_numbering(self):
        for layer in (0, 1):
            pad = _fake_pad()
            pad.info = DeviceInfo("/dev/hidraw0", 0x0816, 0x246F, "test", "")
            reply = bytearray(64)
            reply[17:19] = (1, layer)  # layer count and active layer
            pad.transport.responses = [bytes(reply), bytes(reply)]
            with self.subTest(layer=layer), patch("sdcx.cli.Keypad.open", return_value=pad):
                with redirect_stdout(StringIO()) as out:
                    self.assertEqual(main(["info"]), 0)
                self.assertRegex(out.getvalue(), r"layer\s+1 of 1")
                with redirect_stdout(StringIO()) as out:
                    self.assertEqual(main(["--json", "info"]), 0)
                config = json.loads(out.getvalue())["config"]
                self.assertEqual((config["layer"], config["layer_count"]), (layer, 1))


class TestCommandLine(unittest.TestCase):
    def test_version(self):
        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as stop:
            main(["--version"])
        self.assertEqual(stop.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"sdcx {__version__}")

    def test_bare_light_is_light_get(self):
        parser = build_parser()
        self.assertIs(parser.parse_args(["light"]).func, cli.cmd_light_get)
        self.assertIs(parser.parse_args(["light", "off"]).func, cli.cmd_light_off)

    def test_bare_group_prints_its_own_help(self):
        for group, subcommand in (("keymap", "reset"), ("key", "color"), ("macro", "reset")):
            with self.subTest(group=group):
                with redirect_stderr(StringIO()) as err, redirect_stdout(StringIO()) as out:
                    self.assertEqual(main([group]), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn(f"usage: sdcx {group}", err.getvalue())
                self.assertIn(subcommand, err.getvalue())
                self.assertNotIn(f"{group}_command", err.getvalue())

    def test_keymap_set_names_the_index(self):
        pad = _fake_pad()
        with patch("sdcx.cli.Keypad.open", return_value=pad):
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["keymap", "set", "4", "kp_7"]), 0)
            self.assertEqual(out.getvalue().strip(), "Index 4 is now kp_7.")
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["--json", "keymap", "set", "4", "kp_7"]), 0)
            reply = json.loads(out.getvalue())
            self.assertEqual((reply["ok"], reply["layer"], reply["key"]["name"]), (True, 0, "kp_7"))


class TestKeymapPacking(unittest.TestCase):
    def test_set_key_frame(self):
        pad = _fake_pad()
        pad.set_key(0, "ctrl+c")
        # [group, 16, 7, off_lo, off_hi, 0, layer, 0, type, c1, c2, c3]
        self.assertEqual(
            pad.transport.written[0],
            [0x06, 16, 7, 0, 0, 0, 0, 0, 32, 1, 6, 0],
        )

    def test_set_key_offset_is_index_times_four(self):
        pad = _fake_pad()
        pad.set_key(18, "volume_up")
        frame = pad.transport.written[0]
        self.assertEqual(frame[2:5], [7, 18 * 4, 0])
        self.assertEqual(frame[8:12], [48, 233, 0, 0])

    def test_set_key_rejects_indices_the_pad_does_not_have(self):
        pad = _fake_pad()
        with self.assertRaises(SdcxError):
            pad.set_key(7, "a")

    def test_get_keymap_command(self):
        pad = _fake_pad()
        pad.transport.responses = [bytes(64)]
        pad.get_keymap(layer=1)
        # Span is (18 + 1) * 4 = 76 bytes, so two 56-byte reads.
        self.assertEqual(pad.transport.written[0], [0x06, 8, 58, 0, 0, 0, 1])

    def test_get_keymap_indexes_by_key_index(self):
        pad = _fake_pad()
        first = bytearray(64)
        first[8:12] = bytes([32, 1, 6, 0])  # key_index 0 -> ctrl+c
        second = bytearray(64)
        # key_index 18 sits at byte 72, which is byte 16 of the second chunk.
        second[8 + 16 : 8 + 20] = bytes([48, 233, 0, 0])
        pad.transport.responses = [bytes(first), bytes(second)]
        keymap = pad.get_keymap()
        self.assertEqual(keymap[0].name, "lctrl+c")
        self.assertEqual(keymap[18].name, "volume_up")

    def test_bulk_keymap_chunking(self):
        from .protocol import KeyAssignment

        pad = _fake_pad()
        pad.transport.responses = [bytes(64), bytes(64)]
        pad.set_keymap({0: KeyAssignment(0, 32, 1, 6, 0)})
        writes = [w for w in pad.transport.written if w[1] == 9]
        self.assertEqual(len(writes), 2)
        # [group, 9, len, off_lo, off_hi, 0, layer, 0, data...]
        self.assertEqual(writes[0][1:8], [9, 59, 0, 0, 0, 0, 0])
        # 76 bytes total, so the tail is 20 bytes and declares 20 + 3.
        self.assertEqual(writes[1][1:8], [9, 76 % 56 + 3, 56, 0, 0, 0, 0])
        # Data starts at wire offset 8, as PROTOCOL.md §3.3 gives it and as the
        # single-key write does. A full chunk therefore fills the report.
        self.assertEqual(writes[0][8:12], [32, 1, 6, 0])
        self.assertEqual(len(writes[0]), 64)

    def test_bulk_keymap_states_the_layer(self):
        from .protocol import KeyAssignment

        pad = _fake_pad()
        pad.set_keymap({0: KeyAssignment(0, 32, 1, 6, 0)}, layer=1)
        writes = [w for w in pad.transport.written if w[1] == 9]
        self.assertEqual([w[6] for w in writes], [1, 1])

    def test_bulk_keymap_keeps_indices_the_layout_does_not_name(self):
        from .protocol import KeyAssignment

        pad = _fake_pad()
        first = bytearray(64)
        # key_index 7 is not a key on the K006, but the table still has a slot.
        first[8 + 28 : 8 + 32] = bytes([19, 0, 0, 0])
        pad.transport.responses = [bytes(first), bytes(64)]
        pad.set_keymap({0: KeyAssignment(0, 32, 1, 6, 0)})
        writes = [w for w in pad.transport.written if w[1] == 9]
        self.assertEqual(writes[0][8 + 28 : 8 + 32], [19, 0, 0, 0])

    def test_bulk_writes_wait_for_each_reply(self):
        from .protocol import KeyAssignment

        pad = _fake_pad()
        pad.set_keymap({0: KeyAssignment(0, 32, 1, 6, 0)})
        pad.set_key_colors({0: (1, 2, 3)})
        pad.set_macro_data(bytes(MACRO_AREA_SIZE))
        self.assertEqual(pad.transport.unacknowledged, [])


class TestUnknownLayout(unittest.TestCase):
    """A recognised USB ID with no transcribed layout must refuse, not guess."""

    def _pad(self):
        from .layouts import generic_layout

        pad = _fake_pad()
        pad.layout = generic_layout(0x36AE, 0xFEAD)
        return pad

    def test_keymap_reset_says_the_layout_is_unknown(self):
        pad = self._pad()
        with self.assertRaises(SdcxError) as caught:
            pad.reset_keymap()
        self.assertIn("layout is not known", str(caught.exception))
        self.assertEqual(pad.transport.written, [])

    def test_single_key_writes_still_work(self):
        pad = self._pad()
        pad.set_key(2, "a")
        pad.set_key_color(2, (1, 2, 3))
        self.assertEqual(len(pad.transport.written), 2)


class TestLayouts(unittest.TestCase):
    def test_every_layout_is_internally_consistent(self):
        from .layouts import LAYOUTS, is_supported

        for (vid, pid), layout in LAYOUTS.items():
            with self.subTest(model=layout.model):
                self.assertEqual((layout.vendor_id, layout.product_id), (vid, pid))
                self.assertTrue(is_supported(vid, pid))
                indices = [k.index for k in layout.keys]
                self.assertEqual(len(indices), len(set(indices)))
                positions = [(k.row, k.col) for k in layout.keys]
                self.assertEqual(len(positions), len(set(positions)))
                values = [m.value for m in layout.modes]
                self.assertEqual(values, list(range(len(values))))
                self.assertIsNotNone(layout.custom_mode)

    def test_custom_mode_is_per_device(self):
        from .layouts import get_layout

        self.assertEqual(get_layout(0x0816, 0x246F).custom_mode, 5)
        self.assertEqual(get_layout(0x36AE, 0x246F).custom_mode, 12)

    def test_verified_layouts_are_the_ones_with_a_hardware_report(self):
        # A layout is verified by a report run on the hardware with the layout
        # in place, never by transcription. Changing this list needs that report.
        from .layouts import LAYOUTS

        self.assertEqual(
            [layout.model for layout in LAYOUTS.values() if layout.verified],
            ["HCY-K006", "SD014-K007", "SD-K4", "K009"],
        )

    def test_light_colour_survives_a_read_write_cycle(self):
        from .protocol import LightConfig

        for byte in range(255):
            first = LightConfig.from_wire(bytes([byte] * 11))
            again = LightConfig.from_wire(bytes(first.to_wire()))
            self.assertEqual((again.h, again.s, again.v), (first.h, first.s, first.v))


class TestColourPacking(unittest.TestCase):
    def test_bulk_colour_chunking(self):
        pad = _fake_pad()
        pad.set_key_colors({0: (1, 2, 3), 18: (7, 8, 9)})
        writes = [w for w in pad.transport.written if w[1] == 18]
        # Span is (18 + 1) * 3 = 57 bytes: one full chunk and a one-byte tail.
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0][1:8], [18, 59, 0, 0, 0, 0, 0])
        self.assertEqual(writes[0][8:11], [1, 2, 3])
        # key_index 18 starts at byte 54 and straddles the chunk boundary.
        self.assertEqual(writes[0][8 + 54 : 8 + 56], [7, 8])
        self.assertEqual(writes[1][1:9], [18, 1 + 3, 56, 0, 0, 0, 0, 9])


class TestMacroCodec(unittest.TestCase):
    def test_empty_area_decodes_to_empty_slots(self):
        blob = b"\xff" * MACRO_INDEX_SIZE + b"\x00" * (MACRO_AREA_SIZE - MACRO_INDEX_SIZE)
        self.assertTrue(all(not m.steps for m in decode_macros(blob)))

    def test_encode_layout(self):
        macro = Macro(0, [MacroStep(STEP_KEYBOARD, 6, True, 10), MacroStep(STEP_KEYBOARD, 6, False, 0)])
        blob = encode_macros([macro])
        self.assertEqual(len(blob), MACRO_AREA_SIZE)
        self.assertEqual(list(blob[0:2]), [MACRO_INDEX_SIZE, 0])  # pointer to 64
        self.assertEqual(list(blob[2:4]), [0xFF, 0xFF])  # slot 1 still empty
        self.assertEqual(list(blob[64:68]), [10, 0, STEP_KEYBOARD | STEP_FLAG_PRESS, 6])
        self.assertEqual(list(blob[68:72]), [0, 0, STEP_KEYBOARD | STEP_FLAG_LAST, 6])

    def test_round_trip(self):
        macros = [
            Macro(0, macro_from_sequence("ctrl+c, a", delay=5)),
            Macro(3, macro_from_sequence("enter")),
        ]
        decoded = decode_macros(encode_macros(macros))
        self.assertEqual(
            [s.to_dict() for s in decoded[0].steps],
            [s.to_dict() for s in macros[0].steps],
        )
        self.assertEqual(len(decoded[3].steps), 2)
        self.assertFalse(decoded[1].steps)

    def test_sequence_expands_modifiers(self):
        steps = macro_from_sequence("ctrl+c", delay=7)
        self.assertEqual(
            [(s.code, s.press) for s in steps],
            [(224, True), (6, True), (6, False), (224, False)],
        )
        self.assertTrue(all(s.delay == 7 for s in steps))

    def test_sequence_refuses_non_key_codes(self):
        with self.assertRaises(SdcxError):
            macro_from_sequence("volume_up")

    def test_overflow_is_reported(self):
        huge = Macro(0, [MacroStep(STEP_KEYBOARD, 4, True, 0)] * 2000)
        with self.assertRaises(SdcxError):
            encode_macros([huge])


class TestMacroTransfer(unittest.TestCase):
    def test_write_chunks_at_59(self):
        pad = _fake_pad()
        pad.set_macro_data(bytes(MACRO_AREA_SIZE))
        first = pad.transport.written[0]
        self.assertEqual(first[1:5], [13, 59, 0, 0])
        self.assertEqual(len(first) - 5, 59)
        second = pad.transport.written[1]
        self.assertEqual(second[3:5], [59, 0])

    def test_reset_writes_an_empty_area(self):
        pad = _fake_pad()
        pad.reset_macros()
        self.assertEqual(pad.transport.written[0][:3], [0x06, 15, 4])
        chunks = [w for w in pad.transport.written if w[1] == 13]
        blob = b"".join(bytes(w[5:]) for w in chunks)
        self.assertEqual(blob, encode_macros([]))
        self.assertEqual(pad.transport.unacknowledged, [])

    def test_read_chunks_at_56(self):
        pad = _fake_pad()
        pad.transport.responses = [bytes(64)] * 80
        blob = pad.get_macro_data()
        self.assertEqual(len(blob), MACRO_AREA_SIZE)
        self.assertEqual(pad.transport.written[0], [0x06, 12, 56, 0, 0])
        self.assertEqual(pad.transport.written[1][2:5], [56, 56, 0])


class TestEffectRendering(unittest.TestCase):
    def test_cpu_bar_uses_only_visible_keys(self):
        from unittest.mock import patch

        from .effects import EFFECTS, EffectParams
        from .layouts import get_layout

        keys = get_layout(0x0816, 0x246F).keys
        render = EFFECTS["cpu"].render
        params = EffectParams()
        with patch("sdcx.effects._read_proc_stat", side_effect=[(100, 100), (150, 150)]):
            first = render(0, 0.0, keys, params)
            half = render(1, 1.0, keys, params)
        self.assertEqual(first, dict.fromkeys(range(6), (0, 0, 0)))
        self.assertEqual(set(half), set(range(6)))
        self.assertEqual([i for i, rgb in half.items() if rgb != (0, 0, 0)], [0, 1, 2])

    def test_spatial_effects_ignore_encoder_positions(self):
        from .effects import EFFECTS, EffectParams
        from .layouts import get_layout

        keys = get_layout(0x0816, 0x246F).keys
        switches = tuple(k for k in keys if k.kind == "key")
        for name in ("rainbow", "gradient", "wave", "ripple"):
            with self.subTest(effect=name):
                render = EFFECTS[name].render
                # Removing unlit controls must not change the rendered image.
                self.assertEqual(render(0, 0.0, keys, EffectParams()),
                                 render(0, 0.0, switches, EffectParams()))
        params = EffectParams()
        gradient = EFFECTS["gradient"].render(0, 0.0, keys, params)
        self.assertEqual(gradient[0], params.rgb("color"))
        self.assertEqual(gradient[5], params.rgb("secondary_color"))
        # Preserve the accepted CLI range, but clamp an unavailable origin.
        ripple = EFFECTS["ripple"].render
        self.assertEqual(ripple(0, 0.0, keys, EffectParams(values={"origin": 8})),
                         ripple(0, 0.0, keys, EffectParams(values={"origin": 5})))

    def test_clock_preserves_binary_digits_without_encoder_writes(self):
        from time import struct_time
        from unittest.mock import patch

        from .effects import EFFECTS, EffectParams
        from .layouts import get_layout

        keys = get_layout(0x0816, 0x246F).keys
        params = EffectParams(values={"field": "minute"})
        fixed_time = struct_time((2026, 12, 27, 7, 45, 12, 6, 361, 0))
        with patch("sdcx.effects.time.localtime", return_value=fixed_time):
            frame = EFFECTS["clock"].render(0, 0.0, keys, params)
        self.assertEqual(set(frame), set(range(6)))
        # 45 is 0b101101, most significant bit first.
        self.assertEqual([i for i, rgb in frame.items() if rgb != (0, 0, 0)], [0, 2, 3, 5])


if __name__ == "__main__":
    unittest.main()
