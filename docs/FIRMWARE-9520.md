# Reading `9520` firmware

The vendor's device files give each product an `mcu_type`. One of the values is `9520`. It is
the vendor's own label, not a part number, and the maker of the chip is not known.

Firmware built for it is PIC18-style code with the opcode numbers changed. A stock PIC18
disassembler prints nonsense on it. [`tools/dis9520.py`](../tools/dis9520.py) decodes it with a
remapped opcode table, so the code can be read offline.

This came out of [issue #7](https://github.com/parsaj-dev/sdcx-keypad/issues/7), where a
keyboard on this MCU stores per-key colours but has no working custom light mode.

## What the tool is and is not

- It reads one file and prints text. It does not open a device, and it has no code that writes
  or flashes anything. The firmware update commands stay out of this project, as
  [`PROTOCOL.md` §5](PROTOCOL.md) explains.
- It contains no firmware, and this repository holds none. Bring your own image.
- It is standard library Python, like the rest of the project, and is not part of the installed
  `sdcx` package. Run it from a checkout.
- It is a reading aid built from one image. Treat its output as a strong hypothesis, not as a
  reference manual for the chip.

## Running it

```sh
git clone https://github.com/parsaj-dev/sdcx-keypad
cd sdcx-keypad

python3 tools/dis9520.py firmware.bin --check                          # does the table fit this file?
python3 tools/dis9520.py firmware.bin > listing.txt                    # all code the walk can reach
python3 tools/dis9520.py firmware.bin --start 1BC0 --end 1C00          # part of it
python3 tools/dis9520.py firmware.bin --linear --start 27E8 --end 2810 # every word in a range
```

`firmware.bin` is a raw image: the bytes as they sit in flash, starting at address 0. Addresses
on the command line and in the output are **word addresses in hex**. A byte offset in the file
is twice the word address, and the listing prints both.

Start with `--check`. On a file the table fits, the three counts under "Signs of a wrong table"
are 0. If they are not, the file is probably for a different MCU, is encrypted or packed, or
does not start at address 0.

### The listing

```text
word byte  raw        instruction (? = tentative mnemonic)
1BCB 3796  0D3C       MOVLW         0x3C
1BCC 3798  9EDE       MOVWF         POSTINC2
1BCE 379C  A1F2       MOVF          BSR:F2, W
1BCF 379E  DCF1 F003  CALL          03F1
```

- By default only code reachable from the entry points is listed. The walk follows direct
  jumps, calls and branches, takes both sides of every conditional branch and skip, and assumes
  calls return. It does not follow computed jumps, so code reached only through one is missing.
- `--linear` decodes every word from `--start` in order and puts `*` in front of anything the
  walk did not reach. Those lines are often data. `--start` has to be a real instruction
  boundary.
- The default entry points are words `0000`, `0004` and `000C` (byte offsets 0, 8 and 0x18: the
  PIC18 reset and interrupt vectors) and `3C00` (byte 0x7800, where the analysed image's
  bootloader starts). Add or replace them with `--entry`.
- `BSR:F2` is a banked register: file `0xF2` in whatever bank `BSR` selects at that point. The
  nearest `MOVLB` above it usually says which.
- `.word` is a word the table does not cover.

### Tests

```sh
python3 tools/test_dis9520.py
```

28 tests on made-up bytes. No firmware is needed or used.

## The encoding

Words are 16-bit, little-endian. `hh` is the high byte and `kk` the low byte.

| words | instruction | operand |
|---|---|---|
| `DCkk Fnnn` | `CALL` | word address `nnn:kk` |
| `DFkk Fnnn` | `GOTO` | word address `nnn:kk` |
| `DEfk F0kk` | `LFSR` | FSR number `f`, 12-bit value |
| `3sss Fddd` | `MOVFF` | source `sss`, destination `ddd`, both 12-bit addresses |
| `D0kk` to `D3kk` | `BZ`, `BNZ`, `BC`, `BNC` | signed 8-bit offset from the next word |
| `E0kk` to `E7kk` | `BRA` | signed 11-bit offset from the next word |
| `E8kk` to `EFkk` | `RCALL` | signed 11-bit offset from the next word |
| `0022`, `0020`, `0021?` | `RETURN`, `RETFIE`, `RETFIE_FAST?` | |
| `000C`, `000D`, `000E?` | `TBLRD*`, `TBLRD*+`, `TBLRD*-?` | |
| `0000?`, `0008?`, `00CF?` | `NOP?`, `CLRWDT?`, `RESET?` | |
| `01kk` `02kk` `03kk` `06kk?` `07kk` | `XORLW` `MOVLB` `SUBLW` `IORLW?` `ANDLW` | literal `kk` |
| `0Ckk` `0Dkk` `0Ekk` `0Fkk` | `ADDLW` `MOVLW` `MULLW` `RETLW` | literal `kk` |
| `40` to `7F` | `BSF` (4), `BTFSS` (5), `BCF` (6), `BTFSC` (7) | bits 11 to 9: bit number, bit 8: `a` |
| `08` `10` `14` `18` `1C` | `DECF` `ADDWFC` `ADDWF` `INCF` `DECFSZ` | file, `d`, `a` |
| `20` `24` `28` `2C` | `IORWF` `ANDWF` `XORWF` `COMF` | file, `d`, `a` |
| `80?` `84?` `88` | `RRNCF?` `RLNCF?` `INFSNZ` | file, `d`, `a` |
| `A0` `A8` `AC` | `MOVF` `SUBWFB` `SUBWF` | file, `d`, `a` |
| `C0?` `C4?` `C8` | `RRCF?` `RLCF?` `SWAPF` | file, `d`, `a` |
| `04?` `90` `94` `98` `9A` `9E` | `MULWF?` `CPFSLT` `CPFSGT` `SETF` `CLRF` `MOVWF` | file, `a` |

For the file operations the listed value is the high byte with the flag bits cleared. Bit 1 is
`d` (1 stores the result in the file register, 0 in `W`) and bit 0 is `a` (1 selects the bank in
`BSR`, 0 the access bank). The special-function registers sit at their PIC18 addresses:
`STATUS` at `0xFD8`, `BSR` at `0xFE0`, `WREG` at `0xFE8`, `TABLAT` and `TBLPTR` at `0xFF5` to
`0xFF8`, the three `FSR` groups at `0xFD9` to `0xFEF`.

## What is established and what is guessed

Everything here rests on one image: the vendor's firmware for USB ID `36ae:fead`, 32768 bytes,
SHA-256 `bb35f9e52f1ce17a07aacf14fd361625bc4a81cad681069c703999d2bff87355`. `--check` says
whether a file is that image. Nothing was checked against a datasheet, an emulator or a running
chip, and no other `9520` image has been tried.

**Shown by the structure of that image** (`--check` prints the numbers in the first two points):

- From the four entry points the walk reaches 10,392 instructions through 2,395 direct jumps,
  calls and branches. No path runs into a word that does not decode, and no jump lands on the
  operand word of a two-word instruction. With a wrong table for `CALL`, `GOTO`, `MOVFF`, the
  branches or the returns, that does not happen by chance.
- All 580 `DCxx` words and all 225 `DFxx` words in the file are followed by an `Fxxx` word. The
  stock PIC18 prefixes for the same instructions do not show that pattern.
- Relative branch targets land on instruction boundaries only when the offset counts from the
  next word.

**Cross-checked against data in the image:**

- Five small routines load an offset and a length with `MOVLW` and `MOVWF`. Each pair matches the
  position and size of a USB descriptor in the bootloader area, selected by descriptor type
  through an `XORLW` and `BNZ` chain. That ties down `MOVLW`, `MOVWF`, `XORLW`, `BNZ` and `GOTO`.
- The interrupt entry copies `STATUS`, `WREG`, `BSR`, `FSR2`, `TBLPTR` and `TABLAT` away with
  `MOVFF` and copies them back in reverse order before `RETFIE`. That ties down `MOVFF`,
  `RETFIE` and the register addresses.

**Inferred from how each instruction is used:** every other mnemonic. They were named by reading
the surrounding code and by the way the encoding lines up with the PIC18 one. The common ones
(`MOVF`, `CLRF`, `ADDWF`, `INCF`, the bit tests and the skips) appear hundreds of times in
contexts that make sense. The rare ones could be wrong.

**Guessed** (marked `?`): the rotates, `MULWF`, `IORLW`, `NOP`, `CLRWDT`, `RESET`, `RETFIE_FAST`
and `TBLRD*-`. `OP_0004?` is an instruction whose function is not known.

**Assumed without separate evidence:** that the access bank splits at `0x60`, that `d` and `a`
mean what they mean on a PIC18, and that the status flags behave the same way.

**Not known:** the maker and part number of the chip, the peripheral registers below `0xFD8`,
the configuration bits, and how the bootloader checks an image.

## Limits

- Opcodes that do not occur in the analysed image are not in the table and print as `.word`.
- Data in the middle of code can decode as plausible instructions. Trust the walk over
  `--linear`.
- The default entry point `3C00` is specific to an image with its bootloader at byte `0x7800`.
