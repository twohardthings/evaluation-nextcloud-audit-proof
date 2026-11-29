const { chromium } = require('playwright');
const path = require('path'); const fs = require('fs');
const out = path.join(__dirname, 'results'); fs.mkdirSync(out, { recursive: true });
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({viewport:{width:1300,height:800}});
  await p.goto('http://localhost:8080/login');
  await p.fill('#user', 'bob'); await p.fill('#password', 'Test-Pass-bob-1'); await p.press('#password', 'Enter');
  await p.waitForURL(/apps/, {timeout: 60000});
  await p.goto('http://localhost:8080/apps/files/files?dir=/Archive'); await p.waitForTimeout(5000); await p.keyboard.press('Escape'); await p.waitForTimeout(1500);
  await p.screenshot({path: path.join(out, 'files-ui-bob-archive.png')});
  const t = await p.locator('body').innerText(); console.log(t.includes('res-') || t.includes('chunk-') ? 'ARCHIVE_FILES_VISIBLE' : 'NOT_VISIBLE');
  await b.close();
})();
