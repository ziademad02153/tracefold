import {chromium} from 'playwright-core'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {createRequire} from 'node:module'
import path from 'node:path'
import {fileURLToPath,pathToFileURL} from 'node:url'
import {fixture,profile,repo,encoded} from './fixtures.mjs'

// Browser checks of the current interface against controlled API fixtures.
// No model, environment or test execution is requested from the real backend.
const require=createRequire(import.meta.url),base=process.env.TRACEFOLD_TEST_BASE_URL||'http://127.0.0.1:5173'
const sourceDir=fileURLToPath(new URL('../../',import.meta.url))
const dataDir=process.env.TRACEFOLD_DATA_DIR||path.resolve(sourceDir,'..',path.basename(sourceDir)+'-data')
const output=pathToFileURL(path.join(dataDir,'ui-regression')+path.sep);fs.mkdirSync(output,{recursive:true})
const browser=await chromium.launch({headless:true,...(process.env.TRACEFOLD_BROWSER_PATH?{executablePath:process.env.TRACEFOLD_BROWSER_PATH}:{channel:'msedge'})})
const outcomes=[]
const T={timeout:8000}

async function go(p,route){
  await p.goto(base+'/#'+route)
  await p.locator('main h1').first().waitFor({state:'attached',...T})
  await p.waitForFunction(()=>![...document.querySelectorAll('[role=status]')].some(n=>/Loading/.test(n.textContent||'')),null,T)
}
async function test(name,fn,override){
  const ctx=await browser.newContext({viewport:{width:1440,height:1000}}),p=await ctx.newPage(),errors=[]
  p.setDefaultTimeout(8000);p.on('pageerror',e=>errors.push(e.message))
  const state=await fixture(p,override)
  try{await fn(p,state);assert.deepEqual(errors,[]);outcomes.push({name,passed:true});console.log('PASS',name)}
  catch(e){outcomes.push({name,passed:false,error:e.message});await p.screenshot({path:fileURLToPath(new URL(name.replace(/[^a-z0-9]/gi,'-')+'.png',output)),fullPage:true}).catch(()=>{});console.error('FAIL',name,'\n ',e.message.split('\n')[0])}
  finally{await ctx.close()}
}
const run2Route=`execution/${profile.id}/run-two`

try{
  await test('Projects list shows each project once with its status and no repeated title',async p=>{
    await go(p,'projects')
    assert.equal(await p.getByText('Projects / Projects').count(),0)
    const card=p.locator('.project-card').filter({hasText:'example'})
    await card.waitFor()
    assert(await card.getByText('Failed',{exact:true}).isVisible())
    assert(await card.getByText(/3 test sets · 2 runs/).isVisible())
    assert.equal(await card.getByRole('link',{name:'Open',exact:true}).getAttribute('href'),'#project/'+encoded)
  })

  await test('Project search filters and can be cleared',async p=>{
    await go(p,'projects')
    await p.getByPlaceholder('Search projects').fill('missing')
    await p.getByText(/No projects match this search/).waitFor()
    await p.getByRole('button',{name:'Clear',exact:true}).click()
    await p.locator('.project-card').first().waitFor()
  })

  await test('Project list failure can be retried without reloading the browser',async(p,s)=>{
    s.failProjects=true
    await go(p,'projects')
    const retry=p.getByRole('button',{name:'Retry loading page'})
    await retry.waitFor();s.failProjects=false;await retry.click()
    await p.locator('.project-card').first().waitFor()
  },({path,state})=>path==='projects'&&state.failProjects?{status:503,json:{detail:'Unavailable'}}:undefined)

  await test('Add project needs a path before it can be submitted',async p=>{
    await go(p,'connect')
    const add=p.getByRole('button',{name:'Add project',exact:true})
    assert(await add.isDisabled())
    await p.getByLabel('Folder path').fill('E:/Projects/app')
    assert(await add.isEnabled())
    await p.getByRole('button',{name:'GitHub repository',exact:true}).click()
    assert(await p.getByRole('button',{name:'Add repository',exact:true}).isDisabled())
  })

  await test('Project overview explains depth and lists the included testing types',async p=>{
    await go(p,'project/'+encoded)
    await p.getByText('How deep should Tracefold check?').waitFor()
    for(const type of ['Unit','Integration','API','Boundary / Edge cases','Negative','Fault injection','Regression','Smoke','Mutation'])
      assert(await p.locator('.type-chip',{hasText:type}).first().isVisible(),type)
    assert.equal(await p.locator('.type-chip',{hasText:/White-box|Black-box|Grey-box/}).count(),0)
    assert(await p.locator('.type-chip',{hasText:'Coverage gaps'}).isVisible())
    assert.equal(await p.getByText(/min per file|minutes?\b/).count(),0,'no guessed times')
    await p.getByText('Quick',{exact:true}).click()
    assert.equal(await p.locator('.type-chip',{hasText:'Coverage gaps'}).count(),0)
  })

  await test('Pull request review is offered only for GitHub projects',async p=>{
    await go(p,'project/'+encoded)
    assert(await p.getByRole('link',{name:'Pull request review'}).isVisible())
    await go(p,'project/'+encodeURIComponent('local/demo'))
    assert.equal(await p.getByRole('link',{name:'Pull request review'}).count(),0)
  })

  await test('Each project page has a single main heading',async p=>{
    for(const route of ['projects','project/'+encoded,'runs/'+encoded,run2Route]){
      await go(p,route)
      assert.equal(await p.locator('h1').count(),1,route)
    }
  })

  await test('Project menu holds the GitHub link and a cancellable delete',async p=>{
    await go(p,'project/'+encoded)
    await p.locator('.project-header').getByLabel('More project actions').click()
    assert.equal(await p.getByRole('link',{name:'View on GitHub ↗'}).getAttribute('href'),'https://github.com/'+repo)
    await p.getByRole('button',{name:'Delete project…'}).click()
    const dialog=p.getByRole('dialog')
    await dialog.getByText('Repository suites').waitFor()
    assert(await dialog.getByRole('button',{name:'Delete saved project data'}).isDisabled())
    await dialog.getByRole('button',{name:'Cancel'}).click()
    assert.equal(await dialog.isVisible(),false)
  })

  await test('Confirmed deletion removes the project from the list',async(p,s)=>{
    await go(p,'projects')
    const card=p.locator('.project-card').filter({hasText:'example'})
    await card.getByLabel('More project actions').click()
    await card.getByRole('button',{name:'Delete project…'}).click()
    const dialog=p.getByRole('dialog')
    await dialog.getByLabel('Type '+repo+' to confirm').fill(repo)
    await dialog.getByRole('button',{name:'Delete saved project data'}).click()
    await p.waitForFunction(()=>!document.querySelector('dialog[open]'))
    assert(s.posts.some(x=>x.method==='DELETE'&&x.path==='projects'))
  })

  await test('Results show the problem with a copyable fix request and re-check',async p=>{
    await go(p,run2Route)
    await p.getByText(/thing to fix/).waitFor()
    assert(await p.getByRole('button',{name:'Copy fix request'}).first().isVisible())
    assert(await p.getByRole('button',{name:'Check again after fixing'}).isVisible())
    assert(await p.getByRole('button',{name:'Download report'}).isVisible())
  })

  await test('Results list risky code found while checking, without style notes',async p=>{
    await go(p,run2Route)
    await p.getByRole('heading',{name:'Risky code to look at'}).waitFor()
    assert(await p.getByText('Array index 16 is out of bounds.').isVisible())
    assert(await p.getByText(/signed integer overflow/).isVisible())
    assert.equal(await p.getByText('Unused variable.').count(),0)
  })

  await test('Run history lists runs and opens the chosen one',async p=>{
    await go(p,'runs/'+encoded)
    const open=p.getByRole('link',{name:/Open/}).first()
    await open.waitFor()
    assert.match(await open.getAttribute('href'),/^#execution\//)
  })

  await test('Virtual board runs a finished program and shows what the device wrote',async(p,s)=>{
    await go(p,'project/'+encodeURIComponent('local/oven'))
    await p.getByRole('button',{name:'Run on the virtual board'}).click()
    await p.getByText('The program started and kept running').waitFor()
    await p.getByText('oven ready').waitFor()
    assert.deepEqual(s.board,{repo:'local/oven',image:'Debug/oven.elf',chip:'STM32F407',seconds:4})
  },({path,method,body,state})=>{
    if(path==='board'&&method==='POST'){state.board=body;return {json:{started:true,chip:'STM32F407',board:'stm32f4',device_seconds:4,real_seconds:9,instructions:1,serial:{usart1:'oven ready'},problems:[],missing_peripherals:[],limits:['x']}}}
    if(path==='board')return {json:{images:[{path:'Debug/oven.elf',chip:'STM32F407'}]}}
    if(path==='executions/profiles')return {json:[{...state.profile,repo:'local/oven',provider_id:'c-host'}]}
  })

  await test('Starting a firmware project says what was found and asks for the system file',async p=>{
    await go(p,'project/'+encodeURIComponent('local/oven'))
    await p.getByRole('button',{name:/tests/i}).filter({hasText:/Start|generate|again/i}).first().click()
    await p.getByText('Found: embedded firmware (C/C++)').waitFor()
    await p.getByText(/Chip STM32F103C8/).waitFor()
    assert.match(await p.getByRole('link',{name:'Add the system file'}).getAttribute('href'),/^#requirements/)
    assert(await p.getByRole('button',{name:'Continue without it'}).isVisible())
  },({path})=>{
    if(path==='executions/discover')return {json:{source:{revision:'local',file_count:2},provider_id:'c-host',discovery:{chip:'STM32F103C8',chip_family:'ARM Cortex-M',testable_modules:24,recommended_config:{}}}}
    if(path==='requirements')return {json:[]}
    if(path==='board')return {json:{images:[]}}
    if(path==='executions/profiles')return {json:[]}
    if(path==='executions/suites')return {json:[]}
  })

  const systemFile=({path,method,body,state})=>{
    const rule={id:'SYS-1',text:'The motor shall stop when the door opens.',location:'line 1',status:'proposed',origin:'document'}
    if(path==='requirements'&&method==='POST'){state.uploaded=body;state.doc={id:'doc1',repo,token:'t1',name:body.name,kind:'Text',size:40,uploaded_at:'2026-12-25T10:00:00Z',reviewed_at:null,found_by:'identifiers',rules:[rule]};return {json:state.doc}}
    if(path==='requirements')return {json:state.doc?[state.doc]:[]}
    if(path==='requirements/trace'){const on=state.doc?.rules[0].status==='accepted';return {json:{accepted:on?1:0,linking:'',counts:on?{'no test':1}:{},rules:on?[{...rule,document:'system.txt',state:'no test',tests:[]}]:[]}}}
    if(path==='requirements/doc1'&&method==='PUT'){state.doc={...state.doc,token:'t2',reviewed_at:'2026-12-25T10:01:00Z',rules:body.rules};return {json:state.doc}}
  }
  await test('System file can be uploaded, its rules accepted and followed to tests',async(p,s)=>{
    await go(p,'requirements/'+encoded)
    await p.getByText(/No system file yet/).waitFor()
    await p.locator('#requirements-file').setInputFiles({name:'system.txt',mimeType:'text/plain',buffer:Buffer.from('SYS-1 The motor shall stop when the door opens.')})
    await p.getByRole('button',{name:'Accept all waiting'}).click()
    await p.getByRole('button',{name:'Save decisions'}).click()
    await p.getByText('No test yet',{exact:true}).first().waitFor()
    assert.equal(s.doc.rules[0].status,'accepted')
    assert(s.uploaded.name==='system.txt')
  },systemFile)

  await test('Draft review shows each behaviour as a sentence and asks for approval',async p=>{
    await go(p,`execution/${profile.id}/generate/draft-one`)
    await p.getByText('The price is reduced by the required percentage.').first().waitFor()
    assert(await p.getByRole('button',{name:/Approve/}).first().isVisible())
  })

  const firmwareDraft=file=>({path,state})=>path==='executions/suites'?{json:[{...state.suites[0],files:[file],metadata:{title:'Oven',
    scenarios:[{name:'test_off',description:'The heater stops at 90.'},{name:'test_on',description:'The heater runs below 90.'},{name:'Heater.StopsAt90',description:'The heater stops at 90.'}],
    self_check:[{path:file.path,rounds:0,repaired:[],dropped:[],preview:{test_off:{status:'failed',summary:'Expected 0 Was 1'},test_on:{status:'passed',summary:''},'Heater.StopsAt90':{status:'failed',summary:'Expected 0'}}}]}}]}:undefined
  await test('C firmware tests can be reviewed one by one',async p=>{
    await go(p,`execution/${profile.id}/generate/draft-one`)
    await p.getByText('Needs your decision · 1').waitFor()
    await p.getByText('Already works · 1').waitFor()
    // Unsaved decisions must not be lost by approving.
    const approve=p.getByRole('button',{name:/^Approve/})
    assert(await approve.isEnabled())
    await p.getByText('No, remove this test').first().click()
    await p.getByText(/Press “Save my 1 decision” above first/).waitFor()
    assert(await approve.isDisabled())
    await p.getByRole('button',{name:'Clear decisions'}).click()
    await p.getByText(/above first; then you can approve/).waitFor({state:'detached'})
    assert(await approve.isEnabled())
    assert(await p.getByText('The heater stops at 90.').first().isVisible())
  },firmwareDraft({path:'tests/test_src_heat_abc123.c',content:'#include "unity.h"\nvoid test_off(void) { TEST_FAIL(); }\nvoid test_on(void)\n{\n}\n'}))

  await test('A draft says what is still not tested',async p=>{
    await go(p,`execution/${profile.id}/generate/draft-one`)
    const box=p.locator('details.untested')
    await box.getByText('What is still not tested').waitFor()
    await box.getByText('1 rule · 3 lines of code · 1 small change no test notices').waitFor()
    assert(await box.getByText('The AI found no file that does this. It may be missing from the code.').isVisible())
    await box.locator('code',{hasText:'src/heat.c'}).click()
    assert(await box.getByText('heater_fault, line 40–42').isVisible())
    assert(await p.getByText('Tests for heat',{exact:true}).count()<=1)
  },({path,state})=>path==='executions/suites'?{json:[{...state.suites[0],files:[{path:'tests/test_src_heat_abc123.c',content:'void test_on(void) { }\n'},{path:'tests/test_src_heat_more1_abc123.c',content:'void test_more(void) { }\n'}],
    metadata:{title:'Oven',scenarios:[],self_check:[],untested:{rules:[{id:'REQ-9',text:'The buzzer sounds at the end.',reason:'The AI found no file that does this. It may be missing from the code.'}],
      modules:[{module:'src/heat.c',lines:3,stopped:false,parts:[{function:'heater_fault',from:40,to:42,code:'fault = 1;'}],changes:1,mistakes:[{line:12,code:'n++;',change:'`++` changed to `--`'}]}]}}}]}:undefined)

  await test('A draft is called complete only when everything was measured',async p=>{
    await go(p,`execution/${profile.id}/generate/draft-one`)
    const box=p.locator('details.untested')
    await box.getByText('1 file not measured completely').waitFor()
    await box.locator('summary').first().click()
    assert(await box.getByText('its tests changed after this was measured').isVisible())
    assert.equal(await p.getByText('Nothing was left out in these files.').count(),0)
  },({path,state})=>path==='executions/suites'?{json:[{...state.suites[0],metadata:{title:'Oven',scenarios:[],self_check:[],untested:{rules:[],
    modules:[{module:'src/heat.c',lines:0,stopped:false,note:'its tests changed after this was measured',parts:[],changes:0,mistakes:[]}]}}}]}:undefined)

  await test('C++ firmware tests can be reviewed one by one',async p=>{
    await go(p,`execution/${profile.id}/generate/draft-one`)
    await p.getByText('Needs your decision · 1').waitFor()
  },firmwareDraft({path:'tests/test_src_heat_abc123.cpp',content:'#include <gtest/gtest.h>\nTEST(Heater, StopsAt90) { FAIL(); }\n'}))

  await test('Keyboard skip link reaches main content',async p=>{
    await go(p,'projects')
    await p.getByRole('link',{name:'Skip to content'}).focus()
    await p.keyboard.press('Enter')
    assert.equal(await p.evaluate(()=>document.activeElement?.id),'main-content')
  })

  await test('Main screens fit phone to desktop widths and pass accessibility checks',async p=>{
    const routes=['projects','connect','project/'+encoded,'runs/'+encoded,`execution/${profile.id}/generate/draft-one`,run2Route]
    for(const route of routes){
      await go(p,route)
      for(const width of [360,390,768,1440]){
        await p.setViewportSize({width,height:1000})
        assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Horizontal overflow: '+route+' at '+width)
      }
      await p.addScriptTag({path:require.resolve('axe-core/axe.min.js')})
      const result=await p.evaluate(async()=>await window.axe.run(document,{resultTypes:['violations'],rules:{'color-contrast':{enabled:false}}}))
      const serious=result.violations.filter(v=>['serious','critical'].includes(v.impact))
      assert.deepEqual(serious.map(v=>v.id+' ('+route+')'),[])
    }
  })
}finally{
  await browser.close()
  fs.writeFileSync(new URL('results.json',output),JSON.stringify({base,mode:'Controlled browser API fixtures; no model or environment execution',outcomes},null,2))
}
const failures=outcomes.filter(r=>!r.passed)
console.log(`${outcomes.length-failures.length}/${outcomes.length} UI checks passed`)
if(failures.length)process.exitCode=1
