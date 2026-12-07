/* Read-only visual audit of the actual local application and saved results.
 * Usage: node ui-audit.cjs <playwright-module> <output-directory> [project-name]
 * No mocks, writes, provider requests, downloads of source documents or saved decisions.
 */
'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const assert = require('node:assert/strict');

const [modulePath, outputPath, projectName = 'New'] = process.argv.slice(2);
const WEB = 'http://localhost:5173';
const API = 'http://localhost:8000/api/v1';
const origins = new Set([new URL(WEB).origin, new URL(API).origin,
  'http://127.0.0.1:5173','http://127.0.0.1:8000']);
const isApi = value => value.startsWith(API+'/') ||
  value.startsWith('http://127.0.0.1:8000/api/v1/');
const report = {projectName, startedAt:new Date().toISOString(), steps:[], events:[], captures:[]};
let output, browser, sequence = 0;
const sleep = ms => new Promise(resolve=>setTimeout(resolve,ms));
const textLimit = (value,n=1500) => String(value ?? '').slice(0,n);
const safeUrl = value => {
  try {const u = new URL(value);return u.origin+u.pathname;} catch {return textLimit(value,300);}
};
function event(kind, details) {
  if (report.events.length < 500) report.events.push({kind,...details});
}
async function get(route) {
  const response = await fetch('http://127.0.0.1:8000/api/v1'+route,{method:'GET',signal:AbortSignal.timeout(15000)});
  if (!response.ok) throw new Error('GET '+route+': HTTP '+response.status);
  return response.json();
}
async function visible(locator,timeout=15000) {
  await locator.waitFor({state:'visible',timeout});
  return locator;
}
async function settle(page, pending) {
  // Avoid networkidle: the application polls operation status continuously.
  const deadline = Date.now()+12000;
  let quiet = 0;
  while (Date.now()<deadline) {
    await sleep(200);
    if (!pending.size) {if (++quiet>=3) break;} else quiet=0;
  }
  await page.evaluate(async () => {if (document.fonts) await document.fonts.ready;});
}
async function inspect(page) {
  return page.evaluate(() => {
    const clean = s => (s || '').replace(/\s+/g,' ').trim().slice(0,160);
    const isVisible = el => {
      const r=el.getBoundingClientRect(), st=getComputedStyle(el);
      return r.width>0 && r.height>0 && st.visibility!=='hidden' && st.display!=='none' &&
        !el.closest('[hidden]') && !el.closest('details:not([open]) > :not(summary)');
    };
    const identify = el => ({
      tag:el.tagName.toLowerCase(), id:el.id || undefined,
      className:typeof el.className==='string' ? el.className.slice(0,160) : undefined,
      label:clean(el.getAttribute('aria-label') || el.innerText || el.getAttribute('title')),
    });
    const dimensions=el=>({width:Math.round(el.clientWidth),scrollWidth:Math.round(el.scrollWidth),
      height:Math.round(el.clientHeight),scrollHeight:Math.round(el.scrollHeight)});
    const root=document.documentElement;
    const elements=[...document.querySelectorAll('main *')].filter(isVisible);
    const overflow=[], obscured=[], controls=[], scrollContainers=[];
    for (const el of elements) {
      const st=getComputedStyle(el), r=el.getBoundingClientRect();
      if (el.clientWidth>0 && el.scrollWidth-el.clientWidth>4) {
        const item={...identify(el),...dimensions(el),overflowX:st.overflowX};
        if (['auto','scroll'].includes(st.overflowX)) {
          if (scrollContainers.length<50) scrollContainers.push(item);
        } else if (overflow.length<80) {
          overflow.push({...item, intentionalTruncation:st.textOverflow==='ellipsis' ||
            (st.webkitLineClamp && st.webkitLineClamp!=='none')});
        }
      }
      if (!el.matches('button,a[href],input,select,textarea,summary')) continue;
      if (controls.length<200) controls.push({...identify(el),disabled:!!el.disabled,
        width:Math.round(r.width),height:Math.round(r.height)});
      if (r.top<0 || r.bottom>innerHeight || r.left<0 || r.right>innerWidth ||
          el.disabled || r.width<3 || r.height<3) continue;
      const x=r.left+r.width/2,y=r.top+r.height/2, top=document.elementFromPoint(x,y);
      if (top && !el.contains(top) && !top.contains(el) && obscured.length<40) {
        obscured.push({control:identify(el),above:identify(top)});
      }
    }
    return {
      viewport:{width:innerWidth,height:innerHeight},
      document:dimensions(root),horizontalPageOverflow:root.scrollWidth>innerWidth+4,
      scrollY:Math.round(scrollY),title:document.title,
      headings:[...document.querySelectorAll('main h1,main h2,main h3,main h4')].filter(isVisible).slice(0,150).map(identify),
      alerts:[...document.querySelectorAll('[role=alert],.error')].filter(isVisible).map(el=>clean(el.innerText)),
      collapsedDetails:[...document.querySelectorAll('details:not([open]) > summary')].filter(isVisible).slice(0,100).map(el=>clean(el.innerText)),
      expandedRequirements:document.querySelectorAll('.pilot-requirement.expanded').length,
      overflow,scrollContainers,obscured,controls,
      // Actual rendered text, not API payloads. Treat the archive as private.
      visibleText:(document.querySelector('main')?.innerText || '').slice(0,70000),
    };
  });
}
async function capture(page,pending,name,{focus,full=false,top=true}={}) {
  await settle(page,pending);
  if (focus) {
    await visible(focus);
    await focus.evaluate(el=>el.scrollIntoView({block:'start',inline:'nearest',behavior:'instant'}));
    await page.evaluate(()=>window.scrollBy(0,-85));
  } else if (top) await page.evaluate(()=>window.scrollTo(0,0));
  await sleep(250);
  const id=String(++sequence).padStart(3,'0')+'-'+name;
  const data=await inspect(page);
  const file=id+'.png';
  await page.screenshot({path:path.join(output,file),animations:'disabled',timeout:20000});
  if (full && data.document.scrollHeight<=12000 && data.document.scrollHeight>data.viewport.height+100) {
    await page.screenshot({path:path.join(output,id+'-full.png'),fullPage:true,animations:'disabled',timeout:20000});
    data.fullScreenshot=id+'-full.png';
  }
  data.screenshot=file;
  data.url=safeUrl(page.url());
  await fs.writeFile(path.join(output,id+'.json'),JSON.stringify(data,null,2),'utf8');
  report.captures.push({name,file,layout:id+'.json',fullScreenshot:data.fullScreenshot,
    horizontalPageOverflow:data.horizontalPageOverflow,overflowCandidates:data.overflow.length,
    obscuredCandidates:data.obscured.length,alerts:data.alerts});
  console.log('  captured '+file);
}
async function step(page,pending,name,action) {
  const started=Date.now();
  try {
    await action();
    report.steps.push({name,status:'ok',ms:Date.now()-started});
  } catch (error) {
    console.error(name+': '+error.message);
    report.steps.push({name,status:'failed',error:textLimit(error.message,3000),ms:Date.now()-started});
    try {await capture(page,pending,name+'-error',{top:false});}
    catch (e) {event('capture-error',{step:name,message:textLimit(e.message)});}
  }
}
async function openDetails(summary) {
  await visible(summary);
  const isOpen=await summary.evaluate(el=>el.parentElement.open);
  if (!isOpen) await summary.click();
}
async function tab(page,pending,key) {
  await visible(page.locator('.workspace-tab[href$="/'+key+'"]'));
  await page.locator('.workspace-tab[href$="/'+key+'"]').click();
  await page.waitForURL(u=>u.pathname.endsWith('/'+key));
  await settle(page,pending);
}
async function runViewport(size,project,pair,docs,items,atoms,sourceRoles) {
  const prefix=size.name;
  const context=await browser.newContext({
    viewport:{width:size.width,height:size.height},deviceScaleFactor:1,
    locale:'ru-RU',serviceWorkers:'block',acceptDownloads:false,
  });
  const pending=new Set();
  let activeStep=prefix;
  // Read-only by construction: all writes and external HTTP calls are denied.
  await context.route('**/*',async route=>{
    const req=route.request();
    let allowed=false;
    try {allowed=origins.has(new URL(req.url()).origin) && ['GET','HEAD','OPTIONS'].includes(req.method());} catch {}
    if (!allowed) {
      event('blocked-request',{step:activeStep,method:req.method(),url:safeUrl(req.url())});
      await route.abort('blockedbyclient');
    } else await route.continue();
  });
  const page=await context.newPage();
  page.setDefaultTimeout(12000);
  page.on('request',req=>{if (isApi(req.url())) pending.add(req);});
  page.on('requestfinished',req=>pending.delete(req));
  page.on('requestfailed',req=>{
    pending.delete(req);
    if (isApi(req.url())) event('request-failed',{step:activeStep,url:safeUrl(req.url()),error:req.failure()?.errorText});
  });
  page.on('response',res=>{
    if (res.status()>=400) event('http-error',{step:activeStep,status:res.status(),url:safeUrl(res.url())});
  });
  page.on('pageerror',err=>event('page-error',{step:activeStep,message:textLimit(err.message)}));
  page.on('console',msg=>{
    if (['error','warning'].includes(msg.type())) event('console-'+msg.type(),{step:activeStep,message:textLimit(msg.text())});
  });
  page.on('dialog',async dialog=>{
    event('blocked-dialog',{step:activeStep,message:textLimit(dialog.message())});
    await dialog.dismiss();
  });
  const snap=(name,opts)=>capture(page,pending,prefix+'-'+name,opts);
  const task=async(name,fn)=>{activeStep=prefix+'-'+name;await step(page,pending,activeStep,fn);};
  const base='/projects/'+project.id;
  const go=async(route)=>{await page.goto(WEB+route,{waitUntil:'domcontentloaded'});await settle(page,pending);};
  const review=async()=>{
    await go(base+'/comparisons/'+pair.id+'?run='+encodeURIComponent(pair.current_run_id));
    await visible(page.locator('.pilot-overview'),20000);
    await settle(page,pending);
    assert.equal(new URL(page.url()).searchParams.get('run'),pair.current_run_id,
      'Current run must not be replaced by a completed historical job');
    assert.equal(await page.locator('.pilot-requirement').count(),items.length,
      'Visible requirements must belong to the selected current run');
  };
  try {
    await task('projects',async()=>{
      await go('/');
      assert.ok(await page.locator('.content-frame').evaluate(el=>el.getBoundingClientRect().width <= 1281),'Centered content width');
      const link=page.getByRole('link',{name:project.name,exact:true});
      await visible(link);await snap('projects',{full:true});
      await link.click();
      await visible(page.locator('.workspace-tabs'));
    });
    await task('documents',async()=>{
      await tab(page,pending,'documents');
      await visible(page.locator('.documents-files'));
      await page.waitForFunction(count=>document.querySelectorAll('.documents-file').length>=count,docs.length);
      await snap('documents',{full:true});
      const doc=docs.find(d=>d.kind==='tu') || docs[0];
      if (!doc) return;
      const row=page.locator('.documents-file').filter({hasText:doc.filename}).first();
      await row.getByRole('button',{name:'Читать текст',exact:true}).click();
      await visible(page.locator('.documents-paper'),20000);
      await snap('document-reader',{focus:page.locator('.documents-viewer')});
    });
    await task('matrix',async()=>{
      await tab(page,pending,'comparisons');
      await visible(page.locator('.workspace-matrix'));
      await snap('matrix',{full:true});
      if (size.name==='desktop') {
        const admin=page.getByText('Управление созданными сверками',{exact:false}).first();
        await openDetails(admin);
        await snap('matrix-management',{focus:admin});
        await admin.click();
      }
      await page.locator('.workspace-matrix a[href="'+base+'/comparisons/'+pair.id+'"]').click();
      await visible(page.locator('.pilot-overview'),20000);
      await page.waitForURL(u=>u.searchParams.get('run')===pair.current_run_id);
      await settle(page,pending);
      assert.equal(new URL(page.url()).searchParams.get('run'),pair.current_run_id,'Matrix opens current run');
    });
    await task('result-overview',async()=>{
      await review();
      await snap('result-overview',{full:true});
      const source=page.locator('.pilot-unresolved > summary');
      if (await source.count()) {
        await openDetails(source);
        await snap('unresolved-sources',{focus:source});
        await source.click();
      }
      if (size.name==='desktop') {
        const diag=page.getByText('Техническая диагностика запуска и источников',{exact:true});
        await openDetails(diag);await snap('run-diagnostics',{focus:diag,full:true});await diag.click();
        const history=page.locator('.workspace-history > summary');
        await openDetails(history);await snap('run-history',{focus:history});
        const older=page.locator('.workspace-run-select').filter({hasText:'Исторический снимок'}).first();
        if (await older.count()) {
          await older.click();
          await visible(page.getByRole('button',{name:'К актуальному результату',exact:true}));
          await settle(page,pending);
          const historic=new URL(page.url()).searchParams.get('run');
          assert.notEqual(historic,pair.current_run_id,'Explicit history selection');
          await snap('historical-result',{full:true});
          await page.getByRole('button',{name:'К актуальному результату',exact:true}).click();
          await page.waitForURL(u=>u.searchParams.get('run')===pair.current_run_id);
          await visible(page.getByText('Актуальный результат',{exact:true}));
          await settle(page,pending);
          assert.equal(await page.locator('.pilot-requirement').count(),items.length);
        }
        if (await history.evaluate(el=>el.parentElement.open)) await history.click();
      }
    });
    await task('requirements',async()=>{
      await review();
      await visible(page.locator('.pilot-requirement-toggle').first());
      await snap('requirements-list',{focus:page.locator('.pilot-requirement').first(),full:true});
      const filter=page.getByLabel('Фильтр статусов');
      const search=page.getByLabel('Поиск по требованиям');
      await filter.selectOption('needs_review');
      await settle(page,pending);
      const expected=items.filter(i=>i.status==='needs_review').length;
      const actual=await page.locator('.pilot-requirement').count();
      assert.equal(actual,expected,'Status filter count: actual '+actual+', expected '+expected+', run '+new URL(page.url()).searchParams.get('run'));
      await search.fill('__audit_no_matching_requirement__');
      await visible(page.getByText('По фильтру требований не найдено.',{exact:true}));
      await snap('requirements-empty-filter',{focus:filter});
      await search.fill('');
      const pendingItems=items.filter(i=>!i.is_confirmed_by_human || i.status==='needs_review');
      const ready=pendingItems.filter(i=>{
        const conditions=i.validation_details?.obligation_coverage || [];
        return conditions.length>0 && conditions.every(c=>c.status==='fulfilled' && c.checked!==false);
      });
      if (ready.length) await page.locator('.pilot-review-queue button').first().click();
      else await filter.selectOption('local_covered_pending');
      await settle(page,pending);
      assert.equal(await filter.inputValue(),'local_covered_pending','Queue button selects covered requirements');
      assert.equal(await page.locator('.pilot-requirement').count(),ready.length,'Locally covered review queue');
      if (pendingItems.length-ready.length) await page.locator('.pilot-review-queue button').nth(1).click();
      else await filter.selectOption('local_incomplete_pending');
      await settle(page,pending);
      assert.equal(await filter.inputValue(),'local_incomplete_pending','Queue button selects incomplete requirements');
      assert.equal(await page.locator('.pilot-requirement').count(),pendingItems.length-ready.length,'Remaining review queue');
      await filter.selectOption('all');
      if (ready.length) {
        await page.getByRole('button',{name:'Перейти к проверке',exact:true}).click();
        await visible(page.locator('.pilot-requirement.expanded'));
        assert.equal(await page.locator('.pilot-requirement.expanded').getAttribute('id'),
          'req-'+ready[0].requirement.id,'Start review with locally covered requirement');
        await snap('priority-review',{focus:page.locator('.pilot-requirement.expanded')});
      }
      const ranked=[...items].sort((a,b)=>
        (b.validation_details?.obligation_coverage?.length||0)-(a.validation_details?.obligation_coverage?.length||0) ||
        (b.validation_details?.matches?.length||0)-(a.validation_details?.matches?.length||0));
      const first=items.find(i=>i.validation_details?.matches?.length>0) || items[0];
      const selected=[first,ranked.find(item=>ready.some(i=>i.id===item.id)) || ranked[0]].filter(Boolean).filter((x,i,a)=>a.findIndex(y=>y.id===x.id)===i);
      for (const [index,item] of selected.entries()) {
        const card=page.locator('[id="req-'+item.requirement.id+'"]');
        const toggle=card.locator('.pilot-requirement-toggle');
        await visible(toggle);
        if (await toggle.getAttribute('aria-expanded')!=='true') await toggle.click();
        assert.equal(await page.locator('.pilot-requirement.expanded').count(),1,'One expanded requirement');
        const label='requirement-'+(index+1);
        await snap(label,{focus:card,full:true});
        const match=card.locator('.pilot-match > summary').first();
        if (await match.count()) {
          await openDetails(match);
          await snap(label+'-evidence',{focus:match});
          if (size.name==='desktop') {
            const extra=card.getByText('Другие найденные связи',{exact:false}).first();
            if (await extra.count()) {await openDetails(extra);await snap(label+'-other-links',{focus:extra});}
            const technical=card.locator('.pilot-match[open]').getByText('Полный текст и технические данные связи',{exact:true}).first();
            if (await technical.count()) {await openDetails(technical);await snap(label+'-source-context',{focus:technical});}
          }
        }
        await snap(label+'-decision',{focus:card.locator('.workspace-engineer')});
        if (size.name==='desktop') {
          const next=card.getByRole('button',{name:/Следующее требование без окончательного решения/});
          if (await next.count()) {
            await next.click();await settle(page,pending);
            assert.equal(await page.locator('.pilot-requirement.expanded').count(),1);
            assert.notEqual(await page.locator('.pilot-requirement.expanded').getAttribute('id'),'req-'+item.requirement.id);
            await snap(label+'-next',{top:false});
          }
        }
      }
    });
    await task('reverse-view',async()=>{
      await review();
      const reverse=page.getByRole('button',{name:/Обратный просмотр ЗнП/});
      if (!(await reverse.count())) {event('not-available',{step:activeStep,reason:'No saved ZnP atoms'});return;}
      await reverse.click();
      const atom=page.locator('.pilot-atom').filter({has:page.locator('.workspace-znp-link')}).first();
      await visible(page.locator('.pilot-atom').first());
      assert.equal(await page.locator('.pilot-atom').count(),atoms.length,'All saved ZnP provisions shown');
      for (const [index,entry] of atoms.entries()) {
        const summary=page.locator('.pilot-atom').nth(index).locator(':scope > summary');
        assert.equal(await summary.locator('.pilot-atom-open-label').innerText(),'Открыть подробности');
        for (const [relation,style,label] of [['supports','support','Подтверждают'],['partial','partial','Частично подтверждают'],['conflicts','conflict','Противоречат']]) {
          const count=entry.links.filter(link=>link.relation===relation).length;
          const group=summary.locator('.pilot-atom-relation.'+style);
          assert.equal(await group.count(),count ? 1 : 0,'Relation group '+relation);
          if (count) assert.equal(await group.locator('strong').innerText(),label+': '+count);
        }
        assert.equal(await summary.locator('.pilot-atom-role').count(),1,'Source role is visible');
        assert.equal(await summary.locator('.pilot-atom-status').count(),1,'Matching outcome is visible');
        if (!entry.links.length) assert.equal(await summary.locator('.pilot-atom-empty').count(),1);
        const ids=[...new Set((entry.sources || []).map(s=>s.fragment_id).filter(Boolean))];
        const id=ids.length===1 ? ids[0] : ids.length===0 ? entry.fragment_id : undefined;
        const role=id && sourceRoles[id];
        if (role==='metadata') {
          assert.equal(await summary.locator('.pilot-atom-role').getAttribute('data-role'),'metadata');
          if (!entry.links.length) assert.match(await summary.locator('.pilot-atom-status').innerText(),/Служебный текст/);
        }
        if (role==='uncertain') assert.equal(await summary.locator('.pilot-atom-role').getAttribute('data-role'),'uncertain');
      }
      await snap('reverse-list',{focus:page.locator('.pilot-atom').first()});
      if (await atom.count()) {
        await openDetails(atom.locator(':scope > summary'));
        const link=atom.locator('.workspace-znp-link > summary').first();
        await openDetails(link);
        await snap('reverse-link',{focus:link});
        await atom.getByRole('button',{name:'Открыть требование ТУ и решение',exact:true}).first().click();
        await visible(page.locator('.pilot-requirement.expanded'));
        await snap('reverse-to-tu',{focus:page.locator('.pilot-requirement.expanded')});
      }
    });
    await task('normatives',async()=>{
      await tab(page,pending,'prepare');await visible(page.locator('.normatives-workspace'));
      await snap('normatives',{full:true});
      if (size.name==='desktop') {
        await page.getByRole('link',{name:'Общий реестр НТД',exact:true}).click();
        await visible(page.getByRole('heading',{name:'Локальный реестр',exact:true}));
        await snap('normative-registry',{focus:page.getByRole('heading',{name:'Локальный реестр',exact:true})});
        await go(base+'/prepare');await visible(page.locator('.normatives-workspace'));
      }
    });
    await task('report',async()=>{
      await go(base+'/report');
      await visible(page.locator('.report-cover'),20000);
      const selection=page.getByLabel('Пара документов',{exact:true});
      if (await selection.count()) {
        await selection.selectOption(pair.tu_document_id+'|'+pair.znp_document_id);
        await settle(page,pending);
        await visible(page.locator('.report-cover'),20000);
      }
      await snap('report',{full:true});
      const entry=page.locator('.pilot-report-entry').first();
      if (await entry.count()) {
        await openDetails(entry.locator(':scope > summary'));
        await snap('report-requirement',{focus:entry});
      }
      if (size.name==='desktop') await snap('report-normatives',{focus:page.locator('.report-cover')});
    });
  } finally {await context.close();}
}
async function main() {
  if (!modulePath || !outputPath) throw new Error('Expected Playwright module and output directory');
  output=path.resolve(outputPath);
  await fs.mkdir(output,{recursive:true});
  const projects=await get('/projects');
  const matches=projects.filter(p=>p.name===projectName);
  assert.equal(matches.length,1,'Expected exactly one project named '+projectName);
  const project=matches[0], base='/projects/'+project.id;
  const [pairs,docs,jobs]=await Promise.all([get(base+'/comparisons'),get(base+'/documents'),get(base+'/operations')]);
  assert.ok(!jobs.some(j=>['running','queued'].includes(j.status)),
    'Wait for existing operations to finish or pause them before the audit.');
  const completed=pairs.filter(p=>p.current_run_id && p.latest && !p.latest.test_mode);
  assert.ok(completed.length,'No saved full comparison in project '+projectName);
  // Prefer the known demo pair if the project contains several completed runs.
  const pair=completed.find(p=>p.tu_filename==='01_TU.docx' && p.znp_filename==='01_ZNP.docx') || completed[0];
  const detail=await get(base+'/comparisons/'+pair.id+'/runs/'+pair.current_run_id);
  const items=detail.result.checked_requirements;
  report.selection={projectId:project.id,pairId:pair.id,runId:pair.current_run_id,
    tu:pair.tu_filename,znp:pair.znp_filename,requirements:items.length,stats:detail.result.stats,
    documentCount:docs.length,otherCompletedPairs:completed.length-1};
  const {chromium}=require(path.resolve(modulePath));
  browser=await chromium.launch({headless:true});
  report.browserVersion=browser.version();
  // Same actual saved result, at both desktop and narrow viewport widths.
  for (const size of [{name:'desktop',width:1440,height:900},{name:'narrow',width:390,height:844}]) {
    console.log('Auditing '+size.name+' '+size.width+'x'+size.height);
    await runViewport(size,project,pair,docs,items,detail.result.trace_info?.znp_atom_results || [],detail.result.trace_info?.source_recovery?.roles || {});
  }
}
main().catch(error=>{
  console.error(error.stack || error.message);
  report.fatalError=textLimit(error.stack || error.message,4000);
}).finally(async()=>{
  if (browser) await browser.close().catch(()=>{});
  report.finishedAt=new Date().toISOString();
  report.summary={screenshots:report.captures.length,failedSteps:report.steps.filter(s=>s.status==='failed').length,
    pageErrors:report.events.filter(e=>e.kind==='page-error').length,
    blockedRequests:report.events.filter(e=>e.kind==='blocked-request').length,
    horizontalOverflowScreens:report.captures.filter(c=>c.horizontalPageOverflow).length};
  if (output) await fs.writeFile(path.join(output,'audit-report.json'),JSON.stringify(report,null,2),'utf8');
  console.log(JSON.stringify(report.summary,null,2));
  if (report.fatalError || report.summary.failedSteps || report.summary.pageErrors) process.exitCode=1;
});
