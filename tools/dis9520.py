#!/usr/bin/env python3
"""Disassembler for firmware built for the MCU the vendor labels "9520".

The code in these images is laid out like PIC18 code (16-bit little-endian
words, the PIC18 special-function register addresses, two-word instructions
whose second word is Fxxx) but the opcode numbers are different, so a stock
PIC18 disassembler prints nonsense. This tool decodes it with a remapped
opcode table.

The table was worked out from one firmware image by reading how the code
behaves. It was not taken from a datasheet and has not been checked against a
running chip or an emulator. Mnemonics are PIC18 names; one ending in "?" is
a weaker guess. docs/FIRMWARE-9520.md says what is established and what is
not.

This tool only reads a file. It does not talk to a device and has no code to
write or flash anything. It contains no firmware.

    python3 tools/dis9520.py firmware.bin                 # reachable code
    python3 tools/dis9520.py firmware.bin --check         # consistency report
    python3 tools/dis9520.py firmware.bin --linear --start 1BC0 --end 1C00

Addresses are word addresses in hex. A byte offset in the file is twice the
word address.
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# Entry points the walk starts from. Byte offsets 0x0000, 0x0008 and 0x0018
# are the PIC18 reset, high-priority and low-priority interrupt vectors, and
# the analysed image has code at all three. 0x3C00 (byte 0x7800) is where its
# bootloader starts. Entries past the end of a file are ignored.
DEFAULT_ENTRIES = (0x0000, 0x0004, 0x000C, 0x3C00)

# Special-function registers, at their PIC18 addresses.
REGISTERS: dict[int, str] = dict(
    enumerate(
        (
            "STATUS", "FSR2L", "FSR2H", "PLUSW2", "PREINC2", "POSTDEC2",
            "POSTINC2", "INDF2", "BSR", "FSR1L", "FSR1H", "PLUSW1", "PREINC1",
            "POSTDEC1", "POSTINC1", "INDF1", "WREG", "FSR0L", "FSR0H",
            "PLUSW0", "PREINC0", "POSTDEC0", "POSTINC0", "INDF0",
        ),
        0xFD8,
    )
)
REGISTERS.update(
    enumerate(("PRODL", "PRODH", "TABLAT", "TBLPTRL", "TBLPTRH", "TBLPTRU"), 0xFF3)
)

# In every table below the key is matched against the high byte of the
# instruction word unless the comment says otherwise.

# Whole-word matches: no operand.
FIXED = {
    0x0000: "NOP?",
    0x0004: "OP_0004?",
    0x0008: "CLRWDT?",
    0x000C: "TBLRD*",
    0x000D: "TBLRD*+",
    0x000E: "TBLRD*-?",
    0x0020: "RETFIE",
    0x0021: "RETFIE_FAST?",
    0x0022: "RETURN",
    0x00CF: "RESET?",
}

# High byte selects the operation, low byte is an 8-bit literal.
LITERAL = {
    0x01: "XORLW",
    0x02: "MOVLB",
    0x03: "SUBLW",
    0x06: "IORLW?",
    0x07: "ANDLW",
    0x0C: "ADDLW",
    0x0D: "MOVLW",
    0x0E: "MULLW",
    0x0F: "RETLW",
}

# Byte-oriented operations with a destination. Key is the high byte with its
# two low bits cleared. Bit 1 is d (1 = result to the file register, 0 = to
# W) and bit 0 is a (1 = banked through BSR, 0 = access bank), as on a PIC18.
FILE_DEST = {
    0x08: "DECF",
    0x10: "ADDWFC",
    0x14: "ADDWF",
    0x18: "INCF",
    0x1C: "DECFSZ",
    0x20: "IORWF",
    0x24: "ANDWF",
    0x28: "XORWF",
    0x2C: "COMF",
    0x80: "RRNCF?",
    0x84: "RLNCF?",
    0x88: "INFSNZ",
    0xA0: "MOVF",
    0xA8: "SUBWFB",
    0xAC: "SUBWF",
    0xC0: "RRCF?",
    0xC4: "RLCF?",
    0xC8: "SWAPF",
}

# Byte-oriented operations without a destination. Key is the high byte with
# bit 0 (a) cleared.
FILE_ONLY = {
    0x04: "MULWF?",
    0x90: "CPFSLT",
    0x94: "CPFSGT",
    0x98: "SETF",
    0x9A: "CLRF",
    0x9E: "MOVWF",
}

# Bit-oriented operations. Key is the high nibble; bits 11-9 are the bit
# number and bit 8 is a.
BIT = {0x4: "BSF", 0x5: "BTFSS", 0x6: "BCF", 0x7: "BTFSC"}

# Conditional branches with a signed 8-bit word offset.
CONDITIONAL = {0xD0: "BZ", 0xD1: "BNZ", 0xD2: "BC", 0xD3: "BNC"}

# Two-word instructions: the second word is Fxxx and carries more operand.
CALL, LFSR, GOTO = 0xDC, 0xDE, 0xDF
MOVFF_NIBBLE = 0x3

SKIPS = frozenset({"INFSNZ", "DECFSZ", "CPFSLT", "CPFSGT", "BTFSS", "BTFSC"})
NO_FALLTHROUGH = frozenset(
    {"RETURN", "RETLW", "RETFIE", "RETFIE_FAST?", "RESET?", "GOTO", "BRA", ".word"}
)

# The image the table was derived from. Used only to say whether a given
# file is that image; any file is decoded the same way.
REFERENCE_SHA256 = "bb35f9e52f1ce17a07aacf14fd361625bc4a81cad681069c703999d2bff87355"


@dataclass(frozen=True)
class Instruction:
    mnemonic: str
    operands: str = ""
    size: int = 1  # in words
    target: int | None = None  # word address of a direct jump, call or branch


def load_words(data: bytes) -> tuple[int, ...]:
    """Split an image into 16-bit little-endian words."""
    if not data:
        raise ValueError("the file is empty")
    if len(data) % 2:
        raise ValueError(f"odd length ({len(data)} bytes): not a stream of 16-bit words")
    return struct.unpack(f"<{len(data) // 2}H", data)


def _signed(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


def _name(address: int) -> str:
    return REGISTERS.get(address, f"0x{address:03X}")


def _file_operand(high: int, low: int) -> str:
    """Operand text for a file register.

    With a = 1 the register is in the bank BSR selects, which static decoding
    cannot know, so it prints as BSR:xx. With a = 0 the access bank is assumed
    to split at 0x60 as on a PIC18: below it is RAM 0x000-0x05F, from it up
    are the registers at 0xF60-0xFFF.
    """
    if high & 1:
        return f"BSR:{low:02X}"
    return _name(low if low < 0x60 else 0xF00 + low)


def is_two_word(word: int) -> bool:
    return word >> 12 == MOVFF_NIBBLE or word >> 8 in (CALL, LFSR, GOTO)


def decode(words: tuple[int, ...], pc: int) -> Instruction:
    """Decode the instruction at word address `pc`."""
    word = words[pc]
    high, low = word >> 8, word & 0xFF

    if is_two_word(word):
        if pc + 1 >= len(words) or words[pc + 1] >> 12 != 0xF:
            return Instruction(".word", f"0x{word:04X}  ; no Fxxx operand word follows")
        extra = words[pc + 1] & 0xFFF
        if high >> 4 == MOVFF_NIBBLE:
            return Instruction("MOVFF", f"{_name(word & 0xFFF)}, {_name(extra)}", 2)
        if high == LFSR:
            value = (low & 0x0F) << 8 | extra & 0xFF
            return Instruction("LFSR", f"{low >> 4}, 0x{value:03X}", 2)
        target = extra << 8 | low
        return Instruction("CALL" if high == CALL else "GOTO", f"{target:04X}", 2, target)

    if high in CONDITIONAL:
        target = pc + 1 + _signed(word, 8)
        return Instruction(CONDITIONAL[high], f"{target:04X}", 1, target)
    if high >> 4 == 0xE:
        # Bit 11 separates the two; the rest is a signed 11-bit word offset.
        target = pc + 1 + _signed(word, 11)
        return Instruction("RCALL" if high & 8 else "BRA", f"{target:04X}", 1, target)

    if word in FIXED:
        return Instruction(FIXED[word])
    if high in LITERAL:
        return Instruction(LITERAL[high], f"0x{low:02X}")
    if high & 0xFC in FILE_DEST:
        dest = "F" if high & 2 else "W"
        return Instruction(FILE_DEST[high & 0xFC], f"{_file_operand(high, low)}, {dest}")
    if high & 0xFE in FILE_ONLY:
        return Instruction(FILE_ONLY[high & 0xFE], _file_operand(high, low))
    if high >> 4 in BIT:
        return Instruction(BIT[high >> 4], f"{_file_operand(high, low)}, {(high >> 1) & 7}")
    if high >> 4 == 0xF:
        # An Fxxx word that is not the second word of anything: padding, or
        # executed as a no-operation as it would be on a PIC18.
        return Instruction("FILL_OR_NOP?")
    return Instruction(".word", f"0x{word:04X}")


def walk(words: tuple[int, ...], entries: tuple[int, ...] = DEFAULT_ENTRIES) -> set[int]:
    """Word addresses of every instruction reachable from `entries`.

    Follows direct jumps, calls and branches, both outcomes of a conditional
    branch or skip, and assumes every call returns. Computed jumps are not
    followed, so code reached only through one is missed; list such code with
    --linear instead.
    """
    seen: set[int] = set()
    todo = [e for e in entries if 0 <= e < len(words)]
    while todo:
        pc = todo.pop()
        if pc in seen or not 0 <= pc < len(words):
            continue
        seen.add(pc)
        ins = decode(words, pc)
        if ins.target is not None:
            todo.append(ins.target)
        following = pc + ins.size
        if ins.mnemonic not in NO_FALLTHROUGH:
            todo.append(following)
        if ins.mnemonic in SKIPS and following < len(words):
            todo.append(following + decode(words, following).size)
    return seen


def linear(words: tuple[int, ...], start: int, end: int) -> list[int]:
    """Instruction starts found by decoding straight through [start, end).

    `start` has to be a real instruction boundary: there is nothing in the
    encoding that resynchronises a decode that begins on an operand word.
    """
    starts = []
    pc = start
    while pc < min(end, len(words)):
        starts.append(pc)
        pc += decode(words, pc).size
    return starts


HEADER = "word byte  raw        instruction (? = tentative mnemonic)"


def format_line(words: tuple[int, ...], pc: int, marker: str = " ") -> str:
    ins = decode(words, pc)
    raw = " ".join(f"{w:04X}" for w in words[pc : pc + ins.size])
    return f"{pc:04X} {pc * 2:04X}  {raw:9} {marker}{ins.mnemonic:13} {ins.operands}".rstrip()


def listing(
    words: tuple[int, ...],
    entries: tuple[int, ...] = DEFAULT_ENTRIES,
    start: int = 0,
    end: int | None = None,
    straight: bool = False,
) -> list[str]:
    """The listing as lines of text.

    By default only instructions reachable from `entries` are listed. With
    `straight`, every word in the range is decoded in order and instructions
    the walk did not reach are marked with "*": those may be data.
    """
    end = len(words) if end is None else min(end, len(words))
    reached = walk(words, entries)
    if straight:
        return [
            format_line(words, pc, " " if pc in reached else "*")
            for pc in linear(words, start, end)
        ]
    return [format_line(words, pc) for pc in sorted(reached) if start <= pc < end]


def check(words: tuple[int, ...], entries: tuple[int, ...], digest: str) -> list[str]:
    """A report on how well the opcode table fits this image.

    A wrong table shows up here: paths run into words that do not decode, or
    a jump lands on the operand word of a two-word instruction.
    """
    reached = walk(words, entries)
    decoded = {pc: decode(words, pc) for pc in reached}
    operand_words = {pc + 1 for pc, ins in decoded.items() if ins.size == 2}
    undecodable = sorted(pc for pc, ins in decoded.items() if ins.mnemonic == ".word")
    edges = [(pc, ins.target) for pc, ins in decoded.items() if ins.target is not None]
    outside = sorted(pc for pc, t in edges if not 0 <= t < len(words))
    covered = len(reached) + len(operand_words)

    def followed_by_f(mask: int, value: int) -> tuple[int, int]:
        at = [p for p in range(len(words) - 1) if words[p] & mask == value]
        return sum(words[p + 1] >> 12 == 0xF for p in at), len(at)

    def addresses(found: list[int]) -> str:
        shown = " ".join(f"{p:04X}" for p in found[:16])
        return f"{len(found)}" + (f"  at {shown}" if found else "") + (" ..." if len(found) > 16 else "")

    same = "yes" if digest == REFERENCE_SHA256 else "no"
    lines = [
        f"SHA-256                    {digest}",
        f"image the table came from  {same}",
        f"size                       {len(words) * 2} bytes, {len(words)} words",
        "entry points               " + " ".join(f"{e:04X}" for e in entries if 0 <= e < len(words)),
        f"instructions reached       {len(reached)} ({len(operand_words)} of them two words)",
        f"words covered              {covered} of {len(words)}",
        f"direct jumps and calls     {len(edges)}, to {len({t for _, t in edges})} distinct targets",
        "",
        "Signs of a wrong table (all three should be 0):",
        f"  paths ending on a word that does not decode    {addresses(undecodable)}",
        f"  instructions starting on another's operand     {addresses(sorted(reached & operand_words))}",
        f"  jumps or calls leaving the image               {addresses(outside)}",
        "",
        "Two-word prefixes followed by an Fxxx word, over the whole file, data included:",
    ]
    for label, pairs in (
        ("this table ", (("CALL", 0xFF00, 0xDC00), ("GOTO", 0xFF00, 0xDF00), ("LFSR", 0xFF00, 0xDE00), ("MOVFF", 0xF000, 0x3000))),
        ("stock PIC18", (("CALL", 0xFE00, 0xEC00), ("GOTO", 0xFF00, 0xEF00), ("LFSR", 0xFFC0, 0xEE00), ("MOVFF", 0xF000, 0xC000))),
    ):
        cells = []
        for name, mask, value in pairs:
            hit, total = followed_by_f(mask, value)
            cells.append(f"{name} {hit}/{total}")
        lines.append(f"  {label}  " + "  ".join(cells))
    lines += ["", "Mnemonics reached:"]
    counts = Counter(ins.mnemonic for ins in decoded.values())
    row: list[str] = []
    for name, n in counts.most_common():
        row.append(f"{name}={n}")
        if len(row) == 8:
            lines.append("  " + "  ".join(row))
            row = []
    if row:
        lines.append("  " + "  ".join(row))
    return lines


def _hex(text: str) -> int:
    try:
        value = int(text, 16)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a hex word address: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("address cannot be negative")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dis9520.py",
        description="Disassemble a '9520' firmware image with a remapped PIC18-style "
        "opcode table. Reads the file and nothing else. Addresses are hex word "
        "addresses; a byte offset is twice the word address.",
    )
    parser.add_argument("file", type=Path, help="raw firmware image")
    parser.add_argument("--start", type=_hex, default=0, metavar="WORD", help="first word to list")
    parser.add_argument("--end", type=_hex, default=None, metavar="WORD", help="stop before this word")
    parser.add_argument(
        "--entry",
        type=_hex,
        action="append",
        metavar="WORD",
        help="entry point for the reachability walk; repeat for several. "
        "Default: 0000 0004 000C 3C00",
    )
    parser.add_argument(
        "--linear",
        action="store_true",
        help="decode every word from --start in order, marking with * what the walk "
        "did not reach. --start must be an instruction boundary",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="print a report on how well the opcode table fits this file, not a listing",
    )
    args = parser.parse_args(argv)

    try:
        data = args.file.read_bytes()
        words = load_words(data)
    except (OSError, ValueError) as exc:
        print(f"dis9520: {args.file}: {exc}", file=sys.stderr)
        return 2
    entries = tuple(args.entry) if args.entry else DEFAULT_ENTRIES

    try:
        if args.check:
            print("\n".join(check(words, entries, hashlib.sha256(data).hexdigest())))
        else:
            print(HEADER)
            for line in listing(words, entries, args.start, args.end, args.linear):
                print(line)
    except BrokenPipeError:
        # Listing piped into head or a pager that quit early.
        sys.stderr.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
