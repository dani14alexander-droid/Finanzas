const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const path = require('node:path');

(async () => {
  const browser = await chromium.launch({...(process.env.CHROMIUM_PATH ? {executablePath:process.env.CHROMIUM_PATH} : {}),headless:true,args:['--no-sandbox']});
  try {
    const page = await browser.newPage();
    const makeRows = n => Array.from({length:n}, (_,i)=>'<tr data-page-item><td>'+i+'</td><td><select><option>A</option><option>B</option></select></td></tr>').join('');
    await page.setContent('<div class="table-wrap"><table><tbody id="rows" data-paginate="movimientos">'+makeRows(32)+'</tbody></table></div><ul id="cargo" data-paginate="facturación">'+Array.from({length:21},(_,i)=>'<li data-page-item draggable="true">'+i+'</li>').join('')+'</ul>');
    await page.addScriptTag({path:path.resolve(__dirname,'../static/paginacion.js')});
    const panel=page.getByRole('navigation',{name:'Paginación de movimientos'});
    const rows=page.locator('#rows > tr');
    assert.equal(await rows.count(),32);
    assert.equal(await page.locator('#rows > tr:not([hidden])').count(),15);
    assert.equal(await panel.locator('.pagina-rango').textContent(),'1–15 de 32');
    await rows.first().locator('select').selectOption('B');
    await panel.getByRole('button',{name:'Siguiente ›'}).click();
    assert.equal(await panel.locator('.pagina-rango').textContent(),'16–30 de 32');
    await panel.getByRole('button',{name:'Siguiente ›'}).click();
    assert.equal(await page.locator('#rows > tr:not([hidden])').count(),2);
    assert.equal(await panel.locator('.pagina-rango').textContent(),'31–32 de 32');
    assert.equal(await rows.first().locator('select').inputValue(),'B');
    await panel.getByRole('button',{name:'‹ Anterior'}).click();
    // Filter across all 32 rows, including current hidden pages.
    await page.locator('#rows').evaluate(el=>{[...el.children].forEach((row,i)=>row.dataset.filterHidden=String(i%2!==0));el.dispatchEvent(new Event('finanzas:filter'));});
    assert.equal(await panel.locator('.pagina-rango').textContent(),'1–15 de 16');
    await panel.locator('select').selectOption('25');
    assert.equal(await panel.locator('.pagina-rango').textContent(),'1–16 de 16');
    assert.equal(await rows.first().locator('select').inputValue(),'B');
    // Replacing the summary body with date results triggers a fresh count.
    await page.locator('#rows').evaluate((el,html)=>{el.innerHTML=html},makeRows(5));
    await page.waitForFunction(()=>document.querySelector('.pagina-rango').innerText==='1–5 de 5');
    assert.equal(await page.locator('#rows > tr:not([hidden])').count(),5);
    const cargoPanel=page.getByRole('navigation',{name:'Paginación de facturación'});
    assert.equal(await cargoPanel.locator('.pagina-rango').textContent(),'1–15 de 21');
    await cargoPanel.getByRole('button',{name:'Siguiente ›'}).click();
    assert.equal(await cargoPanel.locator('.pagina-rango').textContent(),'16–21 de 21');
    assert.equal(await page.locator('#cargo > li:not([hidden])[draggable="true"]').count(),6);
    console.log('Pagination browser fixtures passed.');
  } finally { await browser.close(); }
})().catch(error=>{ console.error(error); process.exitCode=1; });
