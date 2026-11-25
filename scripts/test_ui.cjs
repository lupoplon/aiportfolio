// Automated local application regression; no external browser profile or data.
const assert = require('node:assert/strict');
const { chromium } = require(process.argv[2] || 'playwright');
(async () => {
  for(let attempt=0;;attempt++){try {const r=await fetch('http://127.0.0.1:8766/api/status');if(r.ok)break;}catch{} if(attempt>=39)throw new Error('Fixture server did not become ready');await new Promise(resolve=>setTimeout(resolve,250));}
  console.log('launch');
  const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/google-chrome',timeout:10000,args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    console.log('browser ready');
    const page=await browser.newPage({viewport:{width:1440,height:1000}});
    const errors=[];page.on('pageerror',e=>errors.push(e.message));
    page.setDefaultTimeout(10000);
    await page.goto('http://127.0.0.1:8766',{waitUntil:'domcontentloaded',timeout:10000});
    console.log('navigation complete');
    await page.locator('#table tbody tr').first().waitFor();
    await page.locator('[data-operation="sample"]').click();
    await page.locator('#extraTitle').filter({hasText:'Выборка'}).waitFor();
    assert.equal(await page.locator('#extraContent tbody tr').count(),20);
    await page.locator('[data-operation="early_warning"]').click();
    await page.locator('#extraTitle').filter({hasText:'Ранние'}).waitFor();
    assert.match(await page.locator('#extraContent').innerText(),/Не созрел/);
    assert.match(await page.locator('#extraContent').innerText(),/валидированная модель не подключена/);
    await page.screenshot({path:'/tmp/eda-ui-early-warning.png',fullPage:true});
    await page.locator('[data-operation="discover_segments"]').click();
    await page.locator('#extraTitle').filter({hasText:'Плохие сочетания'}).waitFor();
    await page.locator('#extraContent summary').filter({hasText:'вклад без двойного счёта'}).click();
    await page.locator('#extraContent th').filter({hasText:'Изменение состава'}).waitFor();
    await page.locator('.mvp-row-actions button').filter({hasText:'Черновик мониторинга'}).first().click();
    await page.locator('button').filter({hasText:'Активировать проверенное правило'}).click();
    await page.waitForResponse(r=>r.url().endsWith('/api/alerts'));
    const sid=await page.locator('#sessions').inputValue();
    const session=await (await page.request.get('http://127.0.0.1:8766/api/sessions/'+sid)).json();
    const original=await (await page.request.get('http://127.0.0.1:8766/api/artifacts/'+session.analysis_id)).json();
    for (const name of ['S1','S1','S2']) {
      await Promise.all([
        page.waitForResponse(r=>r.url().endsWith('/api/upload')&&r.status()===200),
        page.locator('#upload').setInputFiles('/tmp/eda-ui-'+name+'.zip')
      ]);
      await page.locator('#alertPanel:not([hidden])').waitFor();
      const feed=await (await page.request.get('http://127.0.0.1:8766/api/alerts')).json();
      assert.equal(feed.alerts.filter(a=>a.type==='breached').length,1);
      if(name==='S2')assert.equal(feed.alerts.filter(a=>a.type==='recovered').length,1);
    }
    await page.locator('#showPinnedMonitors').click();
    await page.locator('#alertCards button').first().click();
    await page.locator('#extraContent th').filter({hasText:'Значение'}).waitFor();
    const unchanged=await (await page.request.get('http://127.0.0.1:8766/api/artifacts/'+session.analysis_id)).json();
    assert.deepEqual(unchanged,original);
    assert.equal(await page.locator('#alertCards [data-alert-id]').count(),2);
    await page.screenshot({path:'/tmp/eda-ui-alerts.png',fullPage:true});
    assert.deepEqual(errors,[]);
    console.log('sample, early warning, discovery, activation, breach, duplicate delivery, recovery and exact artifact passed; no JavaScript errors');
  } catch(e) {
    console.error(e);
    for (const page of browser.contexts().flatMap(c=>c.pages())) {console.error(await page.locator('body').innerText()); await page.screenshot({path:'/tmp/eda-ui-error.png',fullPage:true});}
    throw e;
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
