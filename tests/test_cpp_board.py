"""Whole firmware on a virtual board: which files are accepted, how a run is explained, and the API's folder limits."""
import struct
import tempfile
import unittest
from pathlib import Path

from execution_core.contracts import ProviderError
from providers import cpp_board as board


def elf(machine=40, kind=2):
    return b'\x7fELF\x01\x01\x01' + bytes(9) + struct.pack('<HH', kind, machine) + bytes(3000)


class BoardTests(unittest.TestCase):
    def test_only_finished_arm_programs_are_offered(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'Debug').mkdir()
            (root / 'Debug/app.elf').write_bytes(elf())
            (root / 'Debug/pc.elf').write_bytes(elf(machine=62))
            (root / 'Debug/part.axf').write_bytes(elf(kind=1))
            (root / 'notes.elf').write_text('text' * 500)
            self.assertEqual(board.images(root), ['Debug/app.elf'])
            with self.assertRaises(ProviderError):
                board.run(root / 'Debug/pc.elf', 'STM32F407')
            with self.assertRaises(ProviderError):
                board.run(root / 'Debug/app.elf', 'PIC16F877')

    def test_chip_names_choose_the_board(self):
        for chip, expected in (('STM32F407VGTx', 'stm32f4'), ('stm32f103c8', 'stm32f103'), ('R7FA2L1AB', 'renesas-r7fa2l1a'), ('nRF52840_xxAA', 'nrf52840'), ('MSP430G2553', None)):
            self.assertEqual(board.platform_for(chip), expected)

    def raw(self, places, executed, fault, serial=None):
        return {'output': '\n'.join(hex(p) for p in places) + f'\n{hex(executed)}\n{hex(fault)}\n', 'serial': serial or {}, 'timed_out': False, 'seconds': 3}

    def test_a_run_is_explained_in_plain_words(self):
        good = board.summarize(self.raw([1, 2, 3, 4], 10**8, 0, {'usart1': 'ready'}), 'STM32F407', 'stm32f4', 4)
        self.assertTrue(good['started'])
        self.assertEqual(good['problems'], [])
        crash = board.summarize(self.raw([9, 9, 9, 9], 10**8, 0x8200), 'STM32F407', 'stm32f4', 4)
        self.assertFalse(crash['started'])
        self.assertIn('crashed', crash['problems'][0])
        stuck = board.summarize(self.raw([9, 9, 9, 9], 10**8, 0), 'STM32F407', 'stm32f4', 4)
        self.assertIn('waiting for hardware', stuck['problems'][0])


if __name__ == '__main__':
    unittest.main()
