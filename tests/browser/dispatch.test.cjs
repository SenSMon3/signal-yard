// Use the files served by Pages, with no API, login or external website.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright-core");

const root = path.resolve(__dirname, "../../docs/dispatch");
const desk = "https://return.test/signal-yard/dispatch/";
const orders = JSON.parse(fs.readFileSync(path.join(root, "orders.json"), "utf8"));
const assets = new Map(["index.html", "desk.css", "desk.js", "orders.json", "confirmation.json"]
  .map(name => [desk + (name === "index.html" ? "" : name), path.join(root, name)]));
assets.set(new URL("../mark.svg", desk).href, path.resolve(root, "../mark.svg"));
let browser;

before(async () => {
  const options = process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" };
  browser = await chromium.launch({ ...options, headless: true });
});
after(async () => browser?.close());

async function open(t, width) {
  const page = await browser.newPage({ viewport: { width, height: 860 }, reducedMotion: "reduce" });
  page.setDefaultTimeout(6000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const url = new URL(route.request().url());
    url.search = "";
    const file = assets.get(url.href);
    if (!file) {
      errors.push("Unexpected request: " + url.href);
      return route.abort();
    }
    return route.fulfill({ path: file });
  });
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  return page;
}

async function checkWidth(page) {
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), page.url());
}

for (const [lang, width] of [["zh", 360], ["en", 1280]]) {
  test(lang + " / every label decision matches the recorded receipt", async t => {
    const page = await open(t, width);
    const click = action => page.locator('[data-action="' + action + '"]').click();
    const phase = () => page.locator("#stage").getAttribute("data-phase");
    for (const row of orders.cases) {
      const printer = ["deny", "outside"].includes(row.mode) ? "retry" : row.mode;
      const args = new URLSearchParams({ lang, age: row.days, policy: row.change, printer, step: "check" });
      await page.goto(desk + "?" + args);
      await click("next");
      if (row.eligible) {
        assert.equal(await phase(), "review");
        if (row.mode === "deny") {
          await click("decline");
        } else {
          await click("approve");
          await click("next");
          if (row.mode !== "clean") {
            assert.equal(await phase(), "lost");
            assert.equal(await page.locator("#labels").innerText(), "?");
            await click("recover");
          }
        }
      }
      assert.equal(await phase(), row.eligible ? row.mode === "deny" ? "deny" : "done" : "outside");
      assert.equal(await page.locator("#requests").innerText(), String(row.receipt.requests));
      assert.equal(await page.locator("#labels").innerText(), String(row.receipt.labels));
      assert.equal(await page.locator("#orderId").innerText(), row.order);
      await page.locator("#log summary").click();
      assert.equal(await page.locator("#spans .tick").count(), row.spans.length);
      await checkWidth(page);
    }
  });

  test(lang + " / an old button, a duplicate click and a language switch", async t => {
    const page = await open(t, width);
    await page.goto(desk + "?step=lost&trial=late&lang=" + lang);
    await page.locator("#trialView").waitFor();
    for (const choice of ["late", "keep", "check"]) {
      await page.locator('[data-trial="' + choice + '"]').click();
      assert.match(await page.locator("#trialCount").innerText(), choice === "check" ? /1.*1/ : /0.*0/);
      await page.locator("#lang").click();
      const url = new URL(page.url());
      assert.equal(url.searchParams.get("trial"), choice);
      assert.equal(url.searchParams.get("step"), "lost");
      assert.equal(url.searchParams.get("lang"), lang === "en" ? "zh" : "en");
      assert.equal(await page.locator('[data-trial][aria-pressed=true]').getAttribute("data-trial"), choice);
      await checkWidth(page);
      await page.locator("#lang").click();
    }
  });
}

test("a duplicated order cannot replace a missing branch", async t => {
  const page = await open(t, 390);
  const invalid = structuredClone(orders);
  invalid.cases[0] = invalid.cases[1];
  await page.route("**/orders.json", route => route.fulfill({ json: invalid }));
  await page.goto(desk + "?lang=en");
  await page.getByText(/recording couldn.t load/).waitFor();
  assert.equal(await page.locator("#app").isVisible(), false);
});
