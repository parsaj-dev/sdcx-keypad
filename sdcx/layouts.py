"""Per-device capability descriptions.

The vendor web app ships one JSON per USB ID describing the light modes the
firmware implements and where the physical keys sit. The parts a driver needs,
which modes exist and which key indices are addressable, are transcribed here
so the package has no runtime dependency on the vendor's site.

devices.json, shipped inside this package, holds the full 196-ID list the
vendor bundle accepts. Only devices with an entry in LAYOUTS below have a key
map, and only those marked verified have had it checked on hardware. Everything
else falls back to a generic profile that still supports the global lighting
commands. Those commands are identical across the family, but the mode numbers
are not: the fallback assumes the K006's six modes, which is wrong for devices
whose JSON declares a longer list.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

_DEVICE_LIST = Path(__file__).resolve().parent / "devices.json"


@dataclass(frozen=True)
class LightMode:
    value: int
    name: str
    name_zh: str
    brightness: bool = False
    speed: bool = False
    direction: bool = False
    color: bool = False
    palette: bool = False


@dataclass(frozen=True)
class Key:
    """One addressable input.

    `index` is the device's key_index, used to address the key in per-key colour
    and keymap writes. It is sparse: on the K006 the six keys are 0-5 but the
    three knob actions are 16, 17 and 18.

    `row`/`col` are the key's position as it physically sits on the pad, derived
    from the x/y coordinates in the vendor layout. They are deliberately not the
    JSON's own `row`/`col`, which are electrical matrix positions and do not
    correspond to where the key is on the board; a UI drawing the pad wants the
    physical arrangement.
    """

    index: int
    label: str
    row: int
    col: int
    kind: str = "key"  # "key" | "knob"


@dataclass(frozen=True)
class Layout:
    model: str
    vendor_id: int
    product_id: int
    keys: tuple[Key, ...]
    modes: tuple[LightMode, ...]
    matrix_rows: int = 0
    matrix_cols: int = 0
    mcu_type: str = ""
    verified: bool = False

    @property
    def key_count(self) -> int:
        return len(self.keys)

    def mode_by_value(self, value: int) -> LightMode | None:
        return next((m for m in self.modes if m.value == value), None)

    def mode_by_name(self, name: str) -> LightMode | None:
        target = name.strip().lower().replace("-", " ").replace("_", " ")
        return next(
            (m for m in self.modes if m.name.lower().replace("-", " ") == target), None
        )

    def key_by_index(self, index: int) -> Key | None:
        return next((k for k in self.keys if k.index == index), None)


    @property
    def custom_mode(self) -> int | None:
        """The mode value that hands per-key colour to the host, if any.

        It is 5 on the K006 but not across the family: the vendor JSON for
        36ae:246f puts it at 12. Every per-device JSON names it "custom".
        """
        return next((m.value for m in self.modes if m.name_zh == "custom"), None)


# Modes as declared in 0816_246f.json. The booleans mirror the vendor's own
# capability flags: they say which fields the firmware honours in that mode.
_K006_MODES = (
    LightMode(0, "Off", "关闭"),
    LightMode(1, "Steady", "常亮", brightness=True, color=True, palette=True),
    LightMode(2, "Breath", "呼吸", brightness=True, speed=True, color=True, palette=True),
    LightMode(3, "Press-lit", "按亮", brightness=True, speed=True, color=True, palette=True),
    LightMode(4, "Tidal", "潮汐", brightness=True, speed=True, color=True, palette=True),
    LightMode(5, "Custom", "custom", brightness=True, palette=True),
)

_K006 = Layout(
    model="HCY-K006",
    vendor_id=0x0816,
    product_id=0x246F,
    matrix_rows=6,
    matrix_cols=5,
    mcu_type="951",
    verified=True,
    modes=_K006_MODES,
    keys=(
        # Two visual rows of three, from the x/y coordinates in 0816_246f.json:
        # indices 0-2 sit at y=1.05, indices 3-5 at y=3.1.
        Key(0, "Key 1", 0, 0),
        Key(1, "Key 2", 0, 1),
        Key(2, "Key 3", 0, 2),
        Key(3, "Key 4", 1, 0),
        Key(4, "Key 5", 1, 1),
        Key(5, "Key 6", 1, 2),
        # The knob's three actions. They share one physical encoder, so a UI
        # should draw them as one control rather than as three keys.
        #
        # Rotation direction is taken from what the firmware actually ships:
        # reading the factory keymap gives index 17 = volume up, 18 = volume
        # down, and louder-clockwise is universal. The vendor's own layout JSON
        # captions them the other way round (18 = 音量+), which contradicts both
        # its firmware and the x-coordinates it gives them; it is wrong.
        Key(17, "Knob CW", 0, 3, kind="knob"),
        Key(16, "Knob press", 1, 3, kind="knob"),
        Key(18, "Knob CCW", 2, 3, kind="knob"),
    ),
)

# 0816_2473.json declares exactly the K006's six light modes with the same
# capability flags, so the mode tuple is shared rather than restated.
_K007 = Layout(
    model="SD014-K007",
    vendor_id=0x0816,
    product_id=0x2473,
    matrix_rows=6,
    matrix_cols=5,
    mcu_type="951",
    verified=True,
    modes=_K006_MODES,
    keys=(
        # Three visual rows of four, from the x/y coordinates in
        # 0816_2473.json: indices 0-3 sit at y=0.57, 4-7 at y=1.86,
        # 8-11 at y=3.16.
        Key(0, "Key 1", 0, 0),
        Key(1, "Key 2", 0, 1),
        Key(2, "Key 3", 0, 2),
        Key(3, "Key 4", 0, 3),
        Key(4, "Key 5", 1, 0),
        Key(5, "Key 6", 1, 1),
        Key(6, "Key 7", 1, 2),
        Key(7, "Key 8", 1, 3),
        Key(8, "Key 9", 2, 0),
        Key(9, "Key 10", 2, 1),
        Key(10, "Key 11", 2, 2),
        Key(11, "Key 12", 2, 3),
        # Two clickable rotary encoders, three actions each. The index block
        # is sparse exactly like the K006's: keys end at 11 and encoders take
        # 16-21, with nothing at 12-15.
        #
        # Rotation direction is taken from the hardware: turning each encoder
        # clockwise fires 17 (top) and 20 (bottom), counter-clockwise fires 18
        # and 21. The vendor's layout JSON captions them the other way round,
        # as it does on the K006; trust the device.
        Key(17, "Knob 1 CW", 0, 4, kind="knob"),
        Key(16, "Knob 1 press", 1, 4, kind="knob"),
        Key(18, "Knob 1 CCW", 2, 4, kind="knob"),
        Key(20, "Knob 2 CW", 0, 5, kind="knob"),
        Key(19, "Knob 2 press", 1, 5, kind="knob"),
        Key(21, "Knob 2 CCW", 2, 5, kind="knob"),
    ),
)

# 36ae:246f, reported in issue #4. USB strings "G-LRA" / "k6_n1"; the case is
# marked HCY-K006 and the pad looks like the 0816:246f one, but the electronics
# differ: MCU 9520, a 4x7 matrix, thirteen light modes and other key indices.
#
# Transcribed from 36ae_246f.json and not yet run on the hardware, so it stays
# unverified. In particular the knob direction is an inference: on the K006 the
# action drawn at the larger x is clockwise, and the same rule is applied here.
# The JSON captions index 5 "Vol+", but its captions were backwards on the K006.
_K6N1 = Layout(
    model="G-LRA k6_n1",
    vendor_id=0x36AE,
    product_id=0x246F,
    matrix_rows=4,
    matrix_cols=7,
    mcu_type="9520",
    verified=False,
    modes=(
        LightMode(0, "Off", "关闭"),
        LightMode(1, "Steady", "常亮", brightness=True, color=True, palette=True),
        LightMode(2, "Breath", "呼吸", brightness=True, speed=True, color=True, palette=True),
        LightMode(3, "Spectrum", "光谱", brightness=True, speed=True, palette=True),
        LightMode(4, "Flow horizontal", "左右流光", brightness=True, speed=True, color=True, palette=True),
        LightMode(5, "Flow vertical", "上下流光", brightness=True, speed=True, color=True, palette=True),
        LightMode(6, "Raindrop", "雨滴", brightness=True, speed=True, color=True, palette=True),
        LightMode(7, "Meteor", "流星", brightness=True, speed=True, color=True, palette=True),
        LightMode(8, "Starry", "满天星", brightness=True, speed=True, palette=True),
        LightMode(9, "Ripple lit", "涟漪常亮", brightness=True, speed=True, palette=True),
        LightMode(10, "Ripple dark", "涟漪熄灭", brightness=True, speed=True, palette=True),
        LightMode(11, "Press-lit", "按亮", brightness=True, speed=True, color=True, palette=True),
        LightMode(12, "Custom", "custom", brightness=True, palette=True),
    ),
    keys=(
        # Two visual rows of three: indices 0-2 at y=1.05, 7-9 at y=3.1.
        Key(0, "Key 1", 0, 0),
        Key(1, "Key 2", 0, 1),
        Key(2, "Key 3", 0, 2),
        Key(7, "Key 4", 1, 0),
        Key(8, "Key 5", 1, 1),
        Key(9, "Key 6", 1, 2),
        Key(6, "Knob CW", 0, 3, kind="knob"),
        Key(4, "Knob press", 1, 3, kind="knob"),
        Key(5, "Knob CCW", 2, 3, kind="knob"),
    ),
)

# 7dfa:dcfd, reported in issue #6. USB strings "SDCXinnovation" / "SD-K4", case
# marked HCY-004: four keys in a row, no knob. Verified from the reporter's
# 'sdcx report' with this layout in place: colour indices 0-3 run left to
# right, all four keys remap, and all six modes behave as named.
_SD_K4 = Layout(
    model="SD-K4",
    vendor_id=0x7DFA,
    product_id=0xDCFD,
    matrix_rows=1,
    matrix_cols=8,
    mcu_type="9800",
    verified=True,
    modes=(
        LightMode(0, "Off", "关闭"),
        LightMode(1, "Steady", "常亮", brightness=True, color=True, palette=True),
        LightMode(2, "Breath", "呼吸", brightness=True, speed=True, color=True, palette=True),
        LightMode(3, "Press-lit", "按亮", brightness=True, speed=True, color=True, palette=True),
        LightMode(4, "Gradient", "幻彩渐变", brightness=True, speed=True, color=True, palette=True),
        LightMode(5, "Custom", "custom", brightness=True, palette=True),
    ),
    keys=(
        Key(0, "Key 1", 0, 0),
        Key(1, "Key 2", 0, 1),
        Key(2, "Key 3", 0, 2),
        Key(3, "Key 4", 0, 3),
    ),
)

# 0816:2471, contributed in pull request #11. USB strings "SDINNOVATION" /
# "SIDE-KEYBOARD", the same as the K006 and K007. Verified from the
# contributor's 'sdcx report' with this layout in place: colour indices 0-8
# match the physical keys, all nine keys and both encoders remap, and the six
# modes behave as named. 0816_2471.json declares the K006's mode list.
_K009 = Layout(
    model="K009",
    vendor_id=0x0816,
    product_id=0x2471,
    matrix_rows=6,
    matrix_cols=5,
    mcu_type="951",
    verified=True,
    modes=_K006_MODES,
    keys=(
        # Three visual rows of three, from the x/y coordinates in
        # 0816_2471.json: indices 0-2 sit at y=0.59, 3-5 at y=1.89,
        # 6-8 at y=3.18.
        Key(0, "Key 1", 0, 0),
        Key(1, "Key 2", 0, 1),
        Key(2, "Key 3", 0, 2),
        Key(3, "Key 4", 1, 0),
        Key(4, "Key 5", 1, 1),
        Key(5, "Key 6", 1, 2),
        Key(6, "Key 7", 2, 0),
        Key(7, "Key 8", 2, 1),
        Key(8, "Key 9", 2, 2),
        # Two clickable rotary encoders on the same sparse block as the
        # K007's, 16-21. Direction follows the factory keymap read off the
        # device: 17 and 20 are volume up, 18 and 21 volume down. The vendor
        # JSON captions them the other way round here too.
        Key(17, "Knob 1 CW", 0, 3, kind="knob"),
        Key(16, "Knob 1 press", 1, 3, kind="knob"),
        Key(18, "Knob 1 CCW", 2, 3, kind="knob"),
        Key(20, "Knob 2 CW", 0, 4, kind="knob"),
        Key(19, "Knob 2 press", 1, 4, kind="knob"),
        Key(21, "Knob 2 CCW", 2, 4, kind="knob"),
    ),
)

LAYOUTS: dict[tuple[int, int], Layout] = {
    (_K006.vendor_id, _K006.product_id): _K006,
    (_K007.vendor_id, _K007.product_id): _K007,
    (_K6N1.vendor_id, _K6N1.product_id): _K6N1,
    (_SD_K4.vendor_id, _SD_K4.product_id): _SD_K4,
    (_K009.vendor_id, _K009.product_id): _K009,
}


def generic_layout(vendor_id: int, product_id: int) -> Layout:
    """Fallback for a supported USB ID with no transcribed key map.

    Global lighting works identically across the family, so this exposes the
    standard mode set and no keys. Per-key operations will report that the
    layout is unknown rather than guessing at indices.
    """
    return Layout(
        model=f"Unknown ({vendor_id:04x}:{product_id:04x})",
        vendor_id=vendor_id,
        product_id=product_id,
        keys=(),
        modes=_K006_MODES,
        verified=False,
    )


def get_layout(vendor_id: int, product_id: int) -> Layout:
    return LAYOUTS.get((vendor_id, product_id)) or generic_layout(vendor_id, product_id)


def _load_supported() -> set[tuple[int, int]]:
    try:
        raw = json.loads(_DEVICE_LIST.read_text())
    except (OSError, ValueError):
        return set(LAYOUTS)
    return {
        (int(d["vendor_id"], 16), int(d["product_id"], 16)) for d in raw.get("devices", [])
    }


_SUPPORTED: set[tuple[int, int]] = _load_supported()


def is_supported(vendor_id: int, product_id: int) -> bool:
    return (vendor_id, product_id) in _SUPPORTED


def supported_ids() -> list[tuple[int, int]]:
    return sorted(_SUPPORTED)
