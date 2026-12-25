import type {EditorProps} from '../executionTypes'

const FAMILIES:[string,string][]=[['cortex-m','ARM Cortex-M (STM32, GD32, nRF, NXP, Renesas RA…)'],['rl78','Renesas RL78 / 78K'],['rx','Renesas RX'],['stm8','ST STM8'],['mcs51','8051 (STC, Nuvoton, SinoWealth…)'],['pic','Microchip PIC / dsPIC'],['avr','AVR (ATmega, ATtiny)'],['msp430','TI MSP430'],['c2000','TI C2000'],['s08','NXP S08 / HC08'],['holtek','Holtek HT45 / HT66'],['riscv','RISC-V (CH32V, GD32V)'],['esp32','ESP32 / ESP8266'],['arduino','Arduino'],['generic','Other / plain C or C++']]

export function cppDefaults(discovery:Record<string,unknown>):Record<string,unknown>{
  const recommended=discovery.recommended_config as Record<string,unknown>|undefined
  return recommended||{component_root:discovery.component_root||'.',family:'generic',c_std:'gnu11',cxx_std:'gnu++17',include_dirs:[],vendor_include_dirs:[],defines:[],test_timeout:10,memory_check:true}
}

export function CppEnvironmentForm({value,onChange,disabled,discovery}:EditorProps){
  function field(key:string,next:unknown){onChange({...value,[key]:next})}
  const list=(key:string)=>((value[key]||[]) as string[]).join('\n')
  const lines=(text:string)=>text.split('\n').map(s=>s.trim()).filter(Boolean)
  const builds=(discovery.build_systems||[]) as string[]
  return <fieldset disabled={disabled} className="environment-fields"><legend>Firmware build on this computer</legend>
    <div className="discovery-summary"><strong>{String(discovery.project_name||'Detected project')}</strong>
      <p>{String(discovery.testable_modules)} firmware files to test · {String(discovery.vendor_files)} library/driver files used but not tested{builds.length?' · '+builds.join(', '):''}</p>
      {Boolean(discovery.chip)&&<p>Chip: {String(discovery.chip)}, read from the project file.</p>}
      <p>Each file is built on its own. Hardware calls become automatic fakes and registers become ordinary memory, so no board is needed.</p>
      {((discovery.firmware_projects||[]) as string[]).length>1&&<p>This folder holds {((discovery.firmware_projects||[]) as string[]).length} separate firmware projects. Each file is built with the chip settings and headers of its own project.</p>}</div>
    {discovery.testable_modules===0&&<p className="notice">No firmware source files were found in this folder. Check the project folder.</p>}
    <div className="form-columns">
      <div><label htmlFor="cpp-family">Hardware family</label><select id="cpp-family" value={String(value.family)} onChange={e=>field('family',e.target.value)}>{FAMILIES.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select><p className="field-help">Chooses how registers, interrupts and the core library are stood in for.</p></div>
      <div><label htmlFor="cpp-timeout">Time limit per test (seconds)</label><input id="cpp-timeout" type="number" min={2} max={60} value={Number(value.test_timeout)} onChange={e=>field('test_timeout',Math.max(2,Math.min(60,Number(e.target.value)||10)))}/><p className="field-help">A test that waits longer is stopped and reported as waiting for hardware.</p></div>
    </div>
    <label className="module-choice"><input type="checkbox" checked={Boolean(value.memory_check)} onChange={e=>field('memory_check',e.target.checked)}/><span><strong>Check for memory errors</strong><small>Finds buffer overruns, use after free and undefined behaviour while the tests run.</small></span></label>
    <label className="module-choice"><input type="checkbox" checked={Number(value.word_size??64)===32} onChange={e=>field('word_size',e.target.checked?32:64)}/><span><strong>Build like a 32-bit microcontroller</strong><small>int, long and pointers get 4 bytes, as on STM32 or ESP32, so overflows and counter wrap-around behave as on the chip.</small></span></label>
    <label className="module-choice"><input type="checkbox" checked={Number(value.int_bytes??4)===2} onChange={e=>field('int_bytes',e.target.checked?2:4)}/><span><strong>Repeat the tests with 2-byte numbers</strong><small>For 8- and 16-bit chips, where int has 2 bytes. Finds calculations that are right on a PC and overflow on the chip.</small></span></label>
    <details className="advanced-settings"><summary>Advanced build settings</summary>
      <label htmlFor="cpp-defines">Compiler defines · one per line (NAME or NAME=value)</label><textarea id="cpp-defines" value={list('defines')} onChange={e=>field('defines',lines(e.target.value))} rows={3}/>
      <label htmlFor="cpp-includes">Project header folders · one per line</label><textarea id="cpp-includes" value={list('include_dirs')} onChange={e=>field('include_dirs',lines(e.target.value))} rows={4}/>
      <label htmlFor="cpp-vendor">Library and driver header folders · one per line</label><textarea id="cpp-vendor" value={list('vendor_include_dirs')} onChange={e=>field('vendor_include_dirs',lines(e.target.value))} rows={3}/>
      <div className="form-columns">
        <div><label htmlFor="cpp-cstd">C standard</label><select id="cpp-cstd" value={String(value.c_std)} onChange={e=>field('c_std',e.target.value)}>{['gnu99','gnu11','gnu17','c99','c11'].map(s=><option key={s}>{s}</option>)}</select></div>
        <div><label htmlFor="cpp-char">Plain char on this chip</label><select id="cpp-char" value={String(value.plain_char??'signed')} onChange={e=>field('plain_char',e.target.value)}><option value="unsigned">0 to 255 (unsigned)</option><option value="signed">-128 to 127 (signed)</option></select></div>
        <div><label htmlFor="cpp-cxxstd">C++ standard</label><select id="cpp-cxxstd" value={String(value.cxx_std)} onChange={e=>field('cxx_std',e.target.value)}>{['gnu++11','gnu++14','gnu++17','gnu++20'].map(s=><option key={s}>{s}</option>)}</select></div>
      </div>
    </details>
    <details><summary>What this checks and what it does not</summary><ul>{((discovery.limits||[]) as string[]).map(limit=><li key={limit}>{limit}</li>)}</ul></details>
  </fieldset>
}
