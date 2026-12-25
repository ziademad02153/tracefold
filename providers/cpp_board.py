"""Runs a complete firmware image (.elf) on a virtual board and reports what the device did.

File tests check one source file at a time. This starts the program the way the product does: clocks, interrupts, RTOS and
drivers together on a simulated chip (Renode). It answers: does it start, what does it say on its serial ports, does it crash
or reset? Only peripherals the simulator knows are present, so a program waiting for a missing sensor waits here too.
"""
import json
import os
import re
import struct
import tempfile
from pathlib import Path, PurePosixPath
from uuid import uuid4

from execution_core.contracts import ProviderError
from .docker_worker import command, remove, run_args

IMAGE = 'tracefold-board:1'
RUNNER_DIR = Path(__file__).resolve().parent.parent / 'runner' / 'board'
SIZE_LIMIT = 60_000_000

# Chip name as the IDE or the code writes it -> Renode platform, most specific first.
BOARDS = (
    (r'STM32F042', 'stm32f042'), (r'STM32F07', 'stm32f072'), (r'STM32F0', 'stm32f0'), (r'STM32F10|STM32F1', 'stm32f103'), (r'STM32F412', 'stm32f412'),
    (r'STM32F4[23]9', 'stm32f429'), (r'STM32F4', 'stm32f4'), (r'STM32F7', 'stm32f746'), (r'STM32G0', 'stm32g0'), (r'STM32H75', 'stm32h753'), (r'STM32H7', 'stm32h743'),
    (r'STM32L071', 'stm32l071'), (r'STM32L0', 'stm32l072'), (r'STM32L1', 'stm32l151'), (r'STM32L5', 'stm32l552'), (r'STM32WBA', 'stm32wba52'),
    (r'NRF52', 'nrf52840'), (r'AT?SAMD21', 'atsamd21j17d-aft'), (r'AT?SAMD51', 'atsamd51g19a'), (r'AT?SAME70', 'sam_e70'), (r'AT?SAM4S', 'sam4s'),
    (r'R7FA2E1', 'renesas-r7fa2e1a9'), (r'R7FA2L1', 'renesas-r7fa2l1a'), (r'R7FA4M1', 'renesas-r7fa4m1a'), (r'R7FA6M5', 'renesas-r7fa6m5b'), (r'R7FA8M1', 'renesas-r7fa8m1a'),
)


def platform_for(chip):
    return next((board for pattern, board in BOARDS if re.match(pattern, chip.strip(), re.I)), None)


def images(root):
    """Firmware images in the project folder, newest first. Build folders are looked at: that is where they are."""
    found, looked = [], 0
    for folder, names, files in os.walk(root):
        names[:] = [n for n in names if n not in ('.git', '.svn', 'node_modules', '.venv', 'managed_components')]
        looked += len(files)
        for name in files:
            path = Path(folder) / name
            if path.suffix.lower() not in ('.elf', '.axf', '.out') or path.is_symlink() or not 1000 < path.stat().st_size <= SIZE_LIMIT:
                continue
            try:
                arm_image(path)
            except (ProviderError, OSError):
                continue
            found.append(path)
        if len(found) >= 50 or looked > 100_000:
            break
    return [p.relative_to(root).as_posix() for p in sorted(found, key=lambda p: -p.stat().st_mtime)]


def arm_image(path):
    """Refuses anything that is not a linked 32-bit ARM program."""
    with open(path, 'rb') as handle:
        head = handle.read(20)
    if len(head) < 20 or head[:4] != b'\x7fELF' or head[4] != 1 or struct.unpack('<HH', head[16:20]) != (2, 40):
        raise ProviderError('Choose the .elf (or .axf) file of an ARM firmware project: the finished program, not an object file or a .hex.')


SCRIPT = r'''
import json, os, re, subprocess, time
job = json.load(open('/control/job.json'))
os.environ['HOME'] = '/tmp'
os.chdir('/tmp')
repl = open(f"/opt/renode/platforms/cpus/{job['platform']}.repl").read()
ports = re.findall(r'^(\w+)\s*:\s*UART\.', repl, re.M)
lines = ['mach create "board"', f"machine LoadPlatformDescription @/opt/renode/platforms/cpus/{job['platform']}.repl", 'logLevel 2',
         'sysbus LoadELF @/control/firmware.elf']
lines += [f'sysbus.{p} CreateFileBackend @/tmp/{p}.txt true' for p in ports]
lines += [f'emulation RunFor "{job["seconds"] / 4}"\nsysbus.cpu PC' for _ in range(4)]
lines += ['sysbus.cpu ExecutedInstructions', 'sysbus ReadDoubleWord 0xE000ED28', 'quit']
open('run.resc', 'w').write('\n'.join(lines) + '\n')
started = time.time()
try:
    out = subprocess.run(['/opt/renode/renode', '--disable-gui', '--console', '--plain', 'run.resc'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=job['limit']).stdout.decode(errors='replace')
    timed_out = False
except subprocess.TimeoutExpired as slow:
    out, timed_out = (slow.stdout or b'').decode(errors='replace'), True
serial = {}
for p in ports:
    try:
        text = open(f'{p}.txt', 'rb').read(40000).decode(errors='replace')
    except OSError:
        continue
    if text.strip('\0\r\n '):
        serial[p] = text
print('\n' + job['marker'] + json.dumps({'output': out[-20000:], 'serial': serial, 'timed_out': timed_out, 'seconds': round(time.time() - started, 1)}))
'''


def _image():
    code, _ = command(['docker', 'image', 'inspect', '--format', '{{.Id}}', IMAGE], seconds=15)
    if code != 0:
        code, out = command(['docker', 'build', '-t', IMAGE, str(RUNNER_DIR)], seconds=900, limit=4_000_000)
        if code != 0:
            raise ProviderError('Could not build the virtual board tool: ' + out[-1500:])


def run(elf, chip, seconds=4, limit=90):
    """Start the image on the virtual board of `chip` for some seconds of device time."""
    elf = Path(elf)
    arm_image(elf)
    if elf.stat().st_size > SIZE_LIMIT:
        raise ProviderError('The firmware file is larger than 60 MB.')
    platform = platform_for(chip)
    if not platform:
        raise ProviderError(f'There is no virtual board for {chip or "this chip"} yet. Available: STM32 F0, F1, F4, F7, G0, H7, L0, L1, L5, WBA; nRF52; SAM D21, D51, E70, 4S; Renesas RA.')
    _image()
    name, marker = 'tracefold-board-' + uuid4().hex, 'TRACEFOLD-BOARD-' + uuid4().hex + ':'
    with tempfile.TemporaryDirectory(prefix='tracefold-board-') as temporary:
        control = Path(temporary)
        (control / 'firmware.elf').write_bytes(elf.read_bytes())
        (control / 'run.py').write_text(SCRIPT, encoding='utf-8')
        (control / 'job.json').write_text(json.dumps({'platform': platform, 'seconds': max(1, min(30, seconds)), 'limit': limit, 'marker': marker}), encoding='utf-8')
        args = run_args(name, memory='3g', pids=512, tmp='rw,exec,nosuid,size=1g', cpus=4) + [
            '--user', '65534:65534', '--mount', f'type=bind,source={control.resolve()},target=/control,readonly', IMAGE, 'python3', '/control/run.py']
        try:
            _, output = command(args, seconds=limit + 40, limit=4_000_000)
        finally:
            remove('container', name)
    _, separator, payload = output.rpartition(marker)
    if not separator:
        raise ProviderError('The virtual board returned no result.\n' + output[-3000:])
    return summarize(json.loads(payload.strip()), chip, platform, seconds)


def summarize(raw, chip, platform, seconds):
    """What happened, in plain words, from the simulator's own output."""
    out = raw['output']
    numbers = [int(n, 16) for n in re.findall(r'^\s*(0x[0-9A-Fa-f]+)\s*$', out, re.M)]
    places, executed, fault = numbers[:4], numbers[4] if len(numbers) > 4 else 0, numbers[5] if len(numbers) > 5 else 0
    problems = []
    if raw['timed_out']:
        problems.append('The simulation was too slow to finish, so only its beginning was seen.')
    if fault:
        problems.append(f'The processor reported a fault (status register CFSR = 0x{fault:08X}): the program crashed, for example through a bad address.')
    elif re.search(r'CPU abort|lockup|\[ERROR\] cpu', out, re.I):
        problems.append('The processor stopped with an error: ' + re.search(r'[^\n]*(?:CPU abort|lockup|\[ERROR\] cpu)[^\n]*', out, re.I).group(0)[:300])
    elif len(places) == 4 and len(set(places)) == 1 and not raw['serial']:
        problems.append(f'The program stayed at one place (0x{places[0]:08X}) and wrote nothing. It is probably waiting for hardware the virtual board does not have, or asleep.')
    missing = sorted({m for m in re.findall(r'non existing peripheral at (0x[0-9A-Fa-f]+)', out, re.I)})[:20]
    started = executed > 1000 and not fault and not any('stopped with an error' in p for p in problems)
    return {'started': started, 'chip': chip, 'board': platform, 'device_seconds': seconds, 'real_seconds': raw['seconds'], 'instructions': executed,
            'serial': raw['serial'], 'problems': problems, 'missing_peripherals': missing, 'limits': [
                'Only the peripherals the virtual board knows are present; sensors and motors outside the chip are not.',
                'Device time is simulated: a slow computer does not change the result, but electrical timing is not shown.']}


def chip_of(root, image, projects):
    """The chip of an image: from its IDE project, else from the names in the program and its path."""
    for project in projects:
        if project.chip and platform_for(project.chip):
            return project.chip
    text = str(PurePosixPath(image)) + ' ' + ' '.join(d for p in projects for d in p.defines)
    match = re.search(r'STM32[A-Z]{1,3}\d[A-Z0-9]*|NRF52[A-Z0-9]*|R7FA[A-Z0-9]+|AT?SAM[A-Z]?\d[A-Z0-9]*', text, re.I)
    return match.group(0) if match else ''
