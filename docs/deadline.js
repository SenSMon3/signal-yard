"use strict";

// lab.render supplies the bounds, quotes and event sequences from real local
// runs. The only user input to the calculation here is an integer hour count.
window.createDeadlineLab = function ({$, t, query, element, syncUrl}) {
  const {rules, traces} = window.YARD_DEADLINE;
  const hours = $("hours");
  const scope = query.get("policy");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let entering = false;
  let animations = [];
  let policy = ["conflict", "exports", "legacy"].includes(scope) ? scope : "single";
  if (/^(?:[0-9]|[1-3][0-9]|4[0-8])$/.test(query.get("hours"))) hours.value = query.get("hours");

  const duration = n => t(n + (n === 1 ? " hour" : " hours"), n + " 小时");
  const at = n => 158 + 542 * n / Number(hours.max);

  function show(active) {
    entering = active && !document.body.classList.contains("deadline-lab");
    if (!active) stopRace();
    document.body.classList.toggle("deadline-lab", active);
    for (const id of ["deadline-title", "compare-rules", "deadline-console", "deadline-rule", "deadline-audit"]) {
      $(id).hidden = !active;
    }
    for (const id of ["replay-title", "replay-outbox", "dispatch", "audit"]) $(id).hidden = active;
    $("deadline-tab").setAttribute("aria-pressed", active);
    $("deadline-tab").replaceChildren(
      element("span", "number", "04"), element("span", "", t("Two deadlines", "谁先过期"))
    );
    if (active) $("replay").classList.remove("playing");
  }

  function writeUrl(url) {
    url.searchParams.set("run", "deadline");
    url.searchParams.set("hours", hours.value);
    for (const field of ["step", "play", "policy"]) url.searchParams.delete(field);
    if (policy !== "single") url.searchParams.set("policy", policy);
  }

  function train(id, n, waiting = false) {
    const lane = $(id);
    lane.querySelector(".duration").textContent = waiting ? "?" : n + "h";
    lane.querySelector(".engine").style.transform = "translateX(" + at(n) + "px)";
    lane.querySelector(".travelled").setAttribute("stroke-dasharray", (at(n) - 158) + " 560");
    lane.querySelector(".engine").style.opacity = waiting ? ".25" : "1";
  }

  function stopRace() {
    for (const animation of animations) animation.cancel();
    animations = [];
  }

  function race() {
    stopRace();
    if (motion.matches || policy === "conflict") return;
    const file = hours.valueAsNumber;
    const cap = rules[policy === "legacy" ? "legacy" : "exports"].cap;
    const step = 1650 / Math.max(file, cap);
    for (const [id, n] of [["file-car", file], ["link-car", cap]]) {
      const duration = n * step;
      const lane = $(id);
      animations.push(
        lane.querySelector(".engine").animate([
          {transform: "translateX(158px)"}, {transform: "translateX(" + at(n) + "px)"}
        ], duration),
        lane.querySelector(".travelled").animate([
          {strokeDasharray: "0 560"}, {strokeDasharray: (at(n) - 158) + " 560"}
        ], duration)
      );
    }
    animations.push($("deadline-marker").animate(
      [{opacity: 0}, {opacity: 1}], {delay: step * Math.min(file, cap), duration: 240, fill: "backwards"}
    ));
  }

  function source(rule, waiting) {
    $("expiry-source").replaceChildren();
    const path = rule.citations[0].path;
    const file = policy === "legacy" ? "lab/deadline.py" : "signal_yard/fixture/" + path;
    if (waiting) {
      for (const item of Object.values(rules)) {
        const line = item.citations[1];
        $("expiry-source").append(
          element("h3", "", line.path + ":" + line.line),
          element("code", "", line.quote.split("  #")[0])
        );
      }
      $("rule-note").textContent = t(
        "The worker released its slot. Your choice starts a fresh revision.",
        "进程已让出工作位。选好文件后，下一版会重新读取规则。"
      );
      return;
    }
    const link = element("a", "source-link", path + " ↗");
    link.href = "https://github.com/SenSMon3/signal-yard/blob/main/" + file;
    $("expiry-source").append(link);
    for (const item of rule.citations) {
      const line = element("code", "");
      const [expression, comment] = item.quote.split("  # ");
      const body = element("span", "statement", expression);
      if (comment) body.append(element("span", "comment", "  # " + comment));
      line.append(element("span", "line-no", item.line), body);
      $("expiry-source").append(line);
    }
    $("rule-note").textContent = t(
      "Both constants and the return line are checked again before the reply is saved.",
      "写入回复前，再核对两处常量和取较早时间的那行代码。"
    );
  }

  function trace() {
    const names = {
      open: t("Question received", "接收问题"),
      claim: t("Worker claimed the revision", "进程领取任务"),
      renew: t("Lease renewed", "续租"),
      checkpoint: t("Saved the rule lookup", "保存规则查询结果"),
      waiting: t("Asked which file applies", "询问以哪个文件为准"),
      reply: t("File selected", "已指定文件"),
      done: t("Checked again and saved the reply", "复核并保存回复")
    };
    $("deadline-events").replaceChildren(...traces[policy].map(([rev, kind, tool]) => {
      const li = element("li", "");
      li.append(
        element("span", "", t("Rev ", "版本 ") + rev),
        element("code", "", kind + (tool ? " · " + tool : "")),
        element("span", "", names[kind])
      );
      return li;
    }));
  }

  function render() {
    stopRace();
    const n = hours.valueAsNumber;
    const waiting = policy === "conflict";
    const rule = rules[policy === "legacy" ? "legacy" : "exports"];
    const cap = rule.cap;
    const valid = Math.min(n, cap);
    $("compare-rules").querySelector("span").textContent = policy === "single"
      ? t("Add a conflicting rule", "加入一条冲突规则")
      : t("Reset to exports.py", "只留 exports.py");
    $("pick-rule").hidden = policy === "single";
    $("race-again").hidden = waiting;
    for (const btn of $("rule-options").children) {
      const option = rules[btn.dataset.policy];
      btn.textContent = option.citations[0].path + " · " + option.cap + "h";
      btn.setAttribute("aria-pressed", policy === btn.dataset.policy);
    }
    for (const btn of $("presets").children) {
      btn.setAttribute("aria-pressed", btn.dataset.hours === hours.value);
    }
    $("hours-label").textContent = duration(n);
    hours.setAttribute("aria-valuetext", duration(n));
    train("file-car", n);
    train("link-car", waiting ? 0 : cap, waiting);
    $("deadline-marker").style.opacity = waiting ? "0" : "1";
    $("deadline-marker").style.transform = "translateX(" + at(valid) + "px)";

    const equal = n === cap;
    const fileFirst = n < cap;
    $("expiry-operation").textContent = waiting ? "waiting" : "min(" + n + ", " + cap + ")";
    $("expiry-status").textContent = waiting ? t("Needs clarification", "等你确认")
      : valid === 0 ? t("Expired", "已过期")
      : equal ? t("Same deadline", "同时过期")
      : fileFirst ? t("File expires first", "文件先过期") : t("Link expires first", "链接先过期");
    $("expiry-answer").textContent = waiting ? t("Two rules disagree.", "两份规则给了不同的上限。")
      : valid === 0 ? t("This link is already unusable.", "现在分享，链接也打不开了。")
      : t("The link works for " + duration(valid) + ".", "链接还能用 " + duration(valid) + "。");
    $("expiry-explanation").textContent = waiting
      ? t("Pick a source to continue.", "选一个文件，让进程接着查。")
      : valid === 0 ? t("Generate a fresh file before sharing it.", "文件已过期，重新生成文件后再分享。")
      : equal ? t("The file and link expire at the same time.", "文件删除时，链接刚好也到期。")
      : fileFirst ? t("The link allows up to " + duration(cap) + ", but the file disappears sooner.",
          "链接上限是 " + duration(cap) + "，文件会先被删除。")
      : t("The file will still be available for " + duration(n - cap) + " after the link expires.",
          "链接到期后，文件还能保留 " + duration(n - cap) + "。");
    source(rule, waiting);
    trace();
    $("method-title").textContent = t("Try the same input", "用同样的条件跑一遍");
    $("summary").textContent = t(
      "The page uses rules and events recorded by the Python harness. The slider recalculates the earlier deadline in your browser.",
      "规则和事件来自 Python 实测。拖动滑块时，浏览器会重新计算哪一项先过期。"
    );
    const lang = t("en", "zh");
    $("command").textContent = "python -m lab.deadline --hours " + n + " --scope " + policy + " --lang " + lang;
    if (entering) race();
    entering = false;
  }

  function change(value, nextPolicy) {
    hours.value = value;
    policy = nextPolicy;
    render();
    syncUrl();
  }

  hours.addEventListener("input", () => change(hours.value, policy));
  for (const btn of $("presets").children) {
    btn.addEventListener("click", () => change(btn.dataset.hours, policy));
  }
  $("compare-rules").addEventListener("click", () => {
    change(hours.value, policy === "single" ? "conflict" : "single");
    if (policy === "conflict" && matchMedia("(max-width:895px)").matches) {
      $("pick-rule").scrollIntoView({block: "nearest", behavior: motion.matches ? "instant" : "smooth"});
    }
  });
  $("race-again").addEventListener("click", race);
  motion.addEventListener("change", stopRace);
  for (const btn of $("rule-options").children) {
    btn.addEventListener("click", () => change(hours.value, btn.dataset.policy));
  }
  return {show, render, writeUrl};
};
