// Drives the reviewer page headlessly: applies decisions to the page state and prints the page's
// live verdict, total and the review.json it would sign. Used by tests/test_reviewer_page.py.
const [,, puppeteerPath, file, decisionsJson] = process.argv;
const puppeteer = require(puppeteerPath);
(async () => {
  const b = await puppeteer.launch({args: ['--no-sandbox']});
  const p = await b.newPage();
  const errs = []; p.on('pageerror', e => errs.push(e.message));
  await p.goto('file://' + file);
  const out = await p.evaluate((d) => {
    Object.assign(state, d); render();
    const s = finalScores(), c = compute(s), v = verdict(c, s);
    let review = null;
    const orig = URL.createObjectURL; const origClick = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () {};
    URL.createObjectURL = (blob) => { window.__blob = blob; return 'blob:x'; };
    document.getElementById('signbtn').click();
    URL.createObjectURL = orig; HTMLAnchorElement.prototype.click = origClick;
    return {verdict: v, total: c.total, disabled: document.getElementById('signbtn').disabled, signed: !!window.__blob,
            problems: problems(v), blobText: null};
  }, JSON.parse(decisionsJson));
  if (out.signed) out.review = JSON.parse(await p.evaluate(() => window.__blob.text()));
  out.errors = errs;
  console.log(JSON.stringify(out));
  await b.close();
})();
