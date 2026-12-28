// Replay Pages from disk. No gateway, model, GitHub or listening server.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright-core");

const root = path.resolve(__dirname, "../../docs/shift");
const yard = "https://yard.test/signal-yard/shift/";
const read = file => JSON.parse(fs.readFileSync(path.join(root, file), "utf8"));
const runs = read("runs.json");
const skills = read("skills.json");
const assets = new Map(["index.html", "board.css", "scenery.js", "board.js", "runs.json", "skills.json"]
  .map(name => [yard + (name === "index.html" ? "" : name), path.join(root, name)]));
assets.set(new URL("../mark.svg", yard).href, path.resolve(root, "../mark.svg"));
let browser;

before(async () => {
  const options = process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : { channel: "chrome" };
  browser = await chromium.launch({ ...options, headless: true });
});
after(async () => browser?.close());

async function open(t, width, overrides = new Map()) {
  const page = await browser.newPage({
    viewport: { width, height: width < 600 ? 780 : 860 },
    reducedMotion: "reduce",
    serviceWorkers: "block",
    offline: true,
  });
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
    const name = path.basename(file);
    if (overrides.has(name)) return route.fulfill({ json: overrides.get(name) });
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

async function checkRoute(page, expected) {
  const url = new URL(page.url());
  for (const [key, value] of Object.entries(expected)) {
    assert.equal(url.searchParams.get(key), String(value), key + " in " + url.href);
  }
  const lang = await page.locator("html").getAttribute("lang");
  assert.equal(lang.split("-")[0], expected.lang);
  const links = await page.locator("a.localized").evaluateAll(items => items.map(a => a.href));
  assert.ok(links.some(href => href.startsWith("https://sensmon3.github.io/triage-desk/returns/")));
  assert.ok(links.some(href => new URL(href).pathname.endsWith("/dispatch/")));
  for (const href of links) assert.equal(new URL(href).searchParams.get("lang"), expected.lang, href);
}

for (const [lang, width] of [["zh", 360], ["en", 1280]]) {
  test(lang + " / five incidents and four deadlines replay the saved HTTP and answer counts", async t => {
    const page = await open(t, width);
    await page.goto(yard + "?view=shift&lang=" + lang);
    const incident = page.locator("#incident");
    await incident.waitFor();
    assert.equal(runs.cases.length, 20);
    for (const scene of ["resume", "late", "cancel", "busy", "auth"]) {
      await incident.selectOption(scene);
      for (const budget of [5, 8, 12, 20]) {
        const row = runs.cases.find(r => r.scene === scene && r.budget === budget);
        assert.ok(row, scene + " / " + budget);
        await page.locator('[data-time="' + budget + '"]').click();
        await page.locator("#end").click();
        assert.equal(await incident.inputValue(), scene);
        assert.equal(await page.locator("#shift").getAttribute("data-state"), row.state, page.url());
        const calls = await page.locator("#calls").innerText();
        assert.deepEqual(calls.split(/\s*→\s*/).map(Number), row.calls, page.url());
        const answered = await page.locator("#answered").innerText();
        assert.equal(answered.replace(/\s/g, ""), row.answers.length + "/2", page.url());
        await checkWidth(page);
      }
    }
  });

  test(lang + " / all 72 picks, including incorrect choices on unrelated questions", async t => {
    const page = await open(t, width);
    await page.goto(yard + "?view=skills&lang=" + lang + "&sample=enPwd&mode=reversed");
    await page.locator("#skills").waitFor();
    assert.equal(skills.rows.length, 24);
    assert.equal(await page.locator("#matrix button[data-sample]").count(), 24);
    const names = skills.catalog.map(item => item.name);
    for (const mode of ["names", "descriptions", "reversed"]) {
      const button = page.locator('.modes button[data-mode="' + mode + '"]');
      await button.click();
      const score = skills.rows.filter(row => row[mode] === row.expected).length;
      assert.equal((await button.locator("b").innerText()).replace(/\s/g, ""), score + "/24");
      for (const row of skills.rows) {
        await page.locator('#matrix button[data-sample="' + row.id + '"]').click();
        const verdict = page.locator("#verdict");
        assert.equal(await page.locator("#prompt").textContent(), row.text, page.url());
        assert.equal(await verdict.getAttribute("data-choice"), row[mode] ?? "none", page.url());
        const result = row[mode] === row.expected ? "hit" : "miss";
        assert.equal(await verdict.getAttribute("data-result"), result, page.url());
        const order = await page.locator("#candidates .candidate b").allTextContents();
        assert.deepEqual(order, mode === "reversed" ? [...names].reverse() : names, page.url());
        const chosen = await page.locator("#candidates .chosen b").allTextContents();
        assert.deepEqual(chosen, row[mode] ? [row[mode]] : [], page.url());
        await checkWidth(page);
      }
    }
  });

  test(lang + " / switching language preserves the selected incident, sample and mode", async t => {
    const page = await open(t, width);
    const other = lang === "en" ? "zh" : "en";
    await page.goto(yard + "?lang=" + lang + "&view=shift&scene=busy&budget=20");
    await page.locator("#end").click();
    await page.locator("#language").click();
    await checkRoute(page, { lang: other, scene: "busy", budget: 20 });
    assert.equal(await page.locator("#incident").inputValue(), "busy");
    await page.locator("#log summary").click();
    await checkWidth(page);

    await page.locator("#toSkills").click();
    await page.locator('#matrix button[data-sample="zhTTL"]').click();
    await page.locator('.modes button[data-mode="reversed"]').click();
    await page.locator("#language").click();
    await checkRoute(page, { lang, view: "skills", sample: "zhTTL", mode: "reversed" });
    await page.reload();
    await page.locator("#skills").waitFor();
    const chosen = skills.rows.find(row => row.id === "zhTTL");
    assert.equal(await page.locator("#prompt").textContent(), chosen.text);
    assert.equal(await page.locator("#verdict").getAttribute("data-choice"), chosen.reversed);
    await page.locator("#skills summary").click();
    await checkWidth(page);
  });
}

test("seek to SQLite events, watch the trains move, then inspect the evidence", async t => {
  const page = await open(t, 360);
  const row = runs.cases.find(r => r.scene === "resume" && r.budget === 12);
  await page.goto(yard + "?lang=en&scene=resume&budget=12&play=0");
  await page.locator("#log summary").click();
  const events = page.locator("#events button");
  assert.equal(await events.count(), row.events.length);
  const seek = (ticket, event) => events.nth(row.events.findIndex(e => e[1] === ticket && e[2] === event)).click();
  await seek("A17", "deferred");
  assert.equal(await page.locator("#answered").innerText(), "0 / 2");
  const initial = await page.locator("#trainB").getAttribute("transform");
  await page.locator("#play").click();
  await page.waitForFunction(start => document.querySelector("#trainB").getAttribute("transform") !== start, initial);
  await seek("B04", "done");
  assert.equal(await page.locator("#clock").innerText(), "00:01");
  assert.equal(await page.locator("#answered").innerText(), "1 / 2");
  assert.equal(await page.locator("#calls").innerText(), "429");
  assert.equal(await page.locator("#shift").getAttribute("data-state"), "deferred");
  const parked = await page.locator("#trainA").getAttribute("transform");
  await page.locator("#end").click();
  assert.notEqual(await page.locator("#trainA").getAttribute("transform"), parked);
  assert.equal(await page.locator("#answered").innerText(), "2 / 2");
  assert.equal(await page.locator("#answer").innerText(), row.answer);
  const citations = await page.locator("#cite code").allTextContents();
  assert.equal(citations.length, row.citations.length);
  row.citations.forEach((c, i) => assert.ok(citations[i].includes(c.quote)));
  await checkWidth(page);
});

test("missing branches, duplicate samples and altered scores cannot become a replay", async t => {
  const overrides = new Map();
  const page = await open(t, 360, overrides);
  const duplicateRun = structuredClone(runs);
  duplicateRun.cases[0] = duplicateRun.cases[1];
  const duplicatePrompt = structuredClone(skills);
  duplicatePrompt.rows[0] = duplicatePrompt.rows[1];
  const wrongScore = structuredClone(skills);
  wrongScore.totals.reversed.correct++;
  for (const [file, broken] of [
    ["runs.json", duplicateRun], ["skills.json", duplicatePrompt], ["skills.json", wrongScore],
  ]) {
    overrides.clear();
    overrides.set(file, broken);
    await page.goto(yard + "?lang=zh&view=" + (file === "runs.json" ? "shift" : "skills"));
    await page.locator("#problem").waitFor();
    assert.ok((await page.locator("#problem").innerText()).trim());
    assert.equal(await page.locator("#app").isVisible(), false);
    await checkWidth(page);
  }
});
