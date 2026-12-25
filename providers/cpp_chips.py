"""Facts about the microcontroller families whose firmware Tracefold tests on a PC, in one table.

For each family: how wide its numbers are, whether plain `char` is signed, where its registers live, how a project gives itself
away (chip name in the IDE file, header names, words of the vendor's compiler) and what a test author must know.
"""
import re
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Chip:
    label: str
    int_bytes: int = 4            # size of int on the chip; the PC build always calculates with 4
    char: str = 'unsigned'        # plain char in the compilers commonly used for the family
    short_enums: bool = False     # an enum takes 1 or 2 bytes when its values fit
    align8: bool = False          # 8-byte numbers start at multiples of 8 inside structures
    double_bytes: int = 8
    big_endian: bool = False
    low_registers: bool = False   # registers at addresses below 0x10000, which a PC program cannot map
    word_size: int = 32
    names: str = ''               # chip names as IDEs write them (regular expression)
    headers: str = ''             # vendor headers firmware includes (regular expression)
    note: str = ''                # for the author of tests


SMALL = ('Registers are ordinary memory that starts at zero in every test: set input and flag registers BEFORE calling code that reads or waits '
         'for them, and read output registers afterwards, using the same register and bit names as the module. ')
ASSEMBLY = ('Inline assembly is not executed: tf_asm_ran("sei") tells how often assembly starting with that text ran. '
            'Intrinsics the project does not define (for example __enable_interrupt(), NOP(), CLRWDT()) are fakes like any other function: '
            'check NOP_fake.call_count. An interrupt handler is an ordinary function: call it directly to simulate the interrupt. ')

CHIPS = {
    'cortex-m': Chip('ARM Cortex-M (STM32, GD32, nRF, SAM, NXP, Renesas RA, Infineon...)', short_enums=True, align8=True,
                     names=r'STM32|GD32(?!VF)|nRF5|AT?SAM|LPC\d|S?9?MK[A-Z]?\d|S9KE|KEAZ|MIMXRT|MCXN|XMC\d|EF[MR]32|CY8C[456]|S6E|FM[0-4]\b|NUC\d|M0[25]\d|M4\d\d|M2[36]\d|MINI5|HC32|HDSC|APM32|AT32F|CH32F|HT32|'
                           r'TMPM|R7FA|TM4C|LM4F|LM3S|MSPM0|MSP432|MAX32\d|ADuCM|MM32|HK32|N32|CKS32|SWM|PY32|RP20\d\d|CC(?:13|26|32)\d\d|Cortex',
                     headers=r'stm32\w+|core_cm\w+|cmsis_\w+|nrf\w*|sam\w+|LPC\w+|fsl_\w+|MK\w+|gd32(?!v)\w+|xmc\w+|em_\w+|cyhal\w*|cy_pdl|cytypes|project_?|NUC\w+|NuMicro|M051\w*|'
                             r'HT32\w*|ht32\w*|hal_data|bsp_api|r_\w+_api|apm32\w+|at32f\w+|hc32\w+|mm32\w+|TMPM\w+|tm4c\w+|inc/hw_\w+|ti_msp_dl_config|py32\w+|n32\w+'),
    'esp32': Chip('ESP32 / ESP8266 (ESP-IDF)', align8=True, names=r'ESP(?:32|8266|8285)', headers=r'esp_\w+|freertos/FreeRTOS|driver/\w+|nvs_flash|sdkconfig|ets_sys|osapi|user_interface'),
    'arduino': Chip('Arduino', char='signed', headers=r'Arduino'),
    'avr': Chip('AVR (ATmega, ATtiny)', 2, 'signed', double_bytes=4, low_registers=True, names=r'AT(?:mega|tiny|xmega|90)|AVR\d', headers=r'avr/\w+|ioavr|util/delay'),
    'rl78': Chip('Renesas RL78 / 78K', 2, 'unsigned', double_bytes=4, low_registers=True, names=r'R5F1[0-2]|R7F[0-9][A-Z]|R7F10|uPD78|D78F|UPD78|RL78',
                 headers=r'ior5f\w+|iodefine|r_cg_\w+', note=SMALL + 'A port bit is P1_bit.no3 (or TF_BIT(P1, 3) where the module writes P1.3). ' + ASSEMBLY),
    'rx': Chip('Renesas RX', 4, 'unsigned', double_bytes=4, low_registers=True, names=r'R5F5\d|RX\d{3}', headers=r'iodefine|machine|r_cg_\w+|iorx\w+|platform|r_bsp\w*|yrdkrx\w+|rskrx\w*',
               note=SMALL + 'Peripherals are structures such as PORT1.PODR.BIT.B3 and ICU.IR[n].BIT.IR. ' + ASSEMBLY),
    'stm8': Chip('ST STM8', 2, 'unsigned', short_enums=True, double_bytes=4, big_endian=True, low_registers=True, names=r'STM8', headers=r'stm8\w*|iostm8\w*',
                 note=SMALL + 'With the ST library a port is GPIOB->ODR; without it PB_ODR. ' + ASSEMBLY),
    'mcs51': Chip('8051 (STC, Nuvoton N76E/MS51, SinoWealth, Silicon Labs, Cmsemicon...)', 2, 'signed', short_enums=True, double_bytes=4, big_endian=True, low_registers=True,
                  names=r'AT89|STC\d|STC8|IAP\d|N7[69]E|MS51|SH79|SH88|SH69|C8051|EFM8|CC25[34]|W7[78]|P89|80C5|8051|8052|MC96F|SC9[25]F|CMS80|CMS8S|BF7|HC89|SONIX8|SN8F5|DS8\d|TM52',
                  headers=r'(?i:reg_?5\w*|at89\w*|stc\d\w*|intrins|absacc|80[35][12]|n76e\w*|ms51\w*|sh79f?\w*|c8051f\w*|si_efm8\w*|cc25\w+|mcs51/\w+|sc9[25]f?\w*|cms8\w*)',
                  note=SMALL + 'Ports are P0 to P3, a pin named by the project with sbit (LED, KEY1) can be set and read by its name; P1 and its pins are the same memory. ' + ASSEMBLY),
    'pic': Chip('Microchip PIC / dsPIC', 2, 'unsigned', double_bytes=4, low_registers=True, names=r'(?:ds)?PIC\d', headers=r'(?i:xc|htc|pic|pic1\w+|pic18\w*|p1[0268]\w+|p24\w+|p30\w+|p33\w+|p32\w+|1[0268]f\w+|18f\w+|libpic30|sys/attribs|plib)',
                note=SMALL + 'PORTB and PORTBbits.RB3 are the same register; flags such as INTCONbits.T0IF can be set by the test to simulate the hardware. ' + ASSEMBLY),
    'msp430': Chip('TI MSP430', 2, 'unsigned', low_registers=True, names=r'MSP430', headers=r'msp430\w*|io430\w*|in430|legacymsp430|driverlib/MSP430\w*',
                   note=SMALL + 'Low-power calls such as __bis_SR_register() are fakes and return at once. ' + ASSEMBLY),
    's08': Chip('NXP / Freescale S08, HC08', 2, 'unsigned', double_bytes=4, big_endian=True, low_registers=True, names=r'(?:MC|S)?9S08|MC9RS08|MC68HC\d*08|HCS08|68HC08|S08', headers=r'(?i:derivative|hidef|mc9s08\w+|mc68hc\w+)',
               note=SMALL + 'A port bit is PTAD_PTAD3. ' + ASSEMBLY),
    'c2000': Chip('TI C2000', 2, 'signed', double_bytes=4, low_registers=True, names=r'TMS320F?28|F28\d', headers=r'DSP28\w*|F28\w+|DSP2833x\w*|driverlib_c2000|IQmathLib',
                  note=SMALL + 'Peripherals are structures such as GpioDataRegs.GPASET.bit.GPIO6. ' + ASSEMBLY),
    'holtek': Chip('Holtek HT45 / HT66', 2, 'unsigned', double_bytes=4, low_registers=True, names=r'HT(?:4[5-9]|6[6-9]|8[26]|95|BS)', headers=r'HT(?:4[5-9]|6[6-9]|8[26]|95)\w*|BS\d+\w*',
                   note=SMALL + ASSEMBLY),
    'riscv': Chip('RISC-V (WCH CH32V, GD32V)', align8=True, names=r'CH32V|CH5[78]\d|CH32X|GD32VF|FE310|BL60\d', headers=r'ch32v\w+|ch32x\w+|gd32vf\w+|riscv_\w+|CH5[78]\w+',
                  note='Registers and peripheral structures (GPIOA->OUTDR) are ordinary memory that starts at zero in every test. ' + ASSEMBLY),
    'generic': Chip('Other / plain C or C++', char='signed', word_size=64),
}
FAMILIES = tuple(CHIPS)


def family_of_chip(name):
    """The family of a chip as an IDE project names it (STM32F103C8, R5F100LE, PIC16F877A); '' when unknown."""
    best = ''
    for family, chip in CHIPS.items():
        if chip.names and re.match(r'(?:' + chip.names + r')', name.strip(), re.I if family not in ('cortex-m',) else 0):
            best = family
            break
    return best


def header_votes(texts, own_files):
    """How often each family's vendor headers are included. Headers whose name the project itself uses for something else
    (its own esp_link.h) do not count for families whose SDK is never copied into a project."""
    own = {PurePosixPath(f).name.lower() for f in own_files}
    votes = {}
    includes = [h for text in texts for h in re.findall(r'#\s*include\s*[<"]([^>"\n]+?)\.h[>"]', text, re.I)]
    for family, chip in CHIPS.items():
        if not chip.headers:
            continue
        pattern = re.compile(r'(?:.*/)?(?:' + chip.headers + r')')
        for header in includes:
            if pattern.fullmatch(header) and not (family == 'esp32' and PurePosixPath(header + '.h').name.lower() in own):
                votes[family] = votes.get(family, 0) + 1
    return votes


def build_settings(family, word_size, chip_char='', chip_enums=''):
    """How the PC build should treat numbers for this family; the IDE project's own choice wins over the family's habit."""
    chip = CHIPS[family]
    return {'plain_char': chip_char or chip.char, 'short_enums': chip_enums == 'short' if chip_enums else chip.short_enums,
            'int_bytes': chip.int_bytes}


def limits(family, int_bytes=None):
    """What a PC build of this family cannot show, in plain words."""
    chip = CHIPS[family]
    lines = []
    size = int_bytes or chip.int_bytes
    if size == 2:
        lines.append('On this chip int has 2 bytes; the PC calculates with 4. After the normal run, the tests are repeated with 2-byte numbers and '
                     'any difference is reported')
    if chip.big_endian:
        lines.append('This chip stores the high byte first; the PC stores the low byte first. Code that splits numbers into bytes through a union or a '
                     'pointer gives them in the other order here')
    return lines
