"use strict";

(() => {
  const $ = id => document.getElementById(id);
  const runs = window.YARD_RUNS;
  const query = new URLSearchParams(location.search);
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const pairs = [];
  let lang = /^(cn|zh(?:[-_](cn|hans))?)$/i.test(query.get("lang")) ? "zh" : "en";
  const t = (en, zh) => lang === "zh" ? zh : en;
  const pad = number => String(number).padStart(2, "0");

  for (const el of document.querySelectorAll("[data-zh]")) {
    const en = el.textContent;
    pairs.push(() => { el.textContent = t(en, el.dataset.zh); });
  }
  for (const el of document.querySelectorAll("[data-zh-label]")) {
    const en = el.getAttribute("aria-label");
    pairs.push(() => el.setAttribute("aria-label", t(en, el.dataset.zhLabel)));
  }

  function translate() {
    document.documentElement.lang = t("en", "zh-CN");
    for (const update of pairs) update();
    $("night-shift").href = "shift/?lang=" + t("en","zh");
    $("label-desk").href = "dispatch/?lang=" + t("en","zh");
    $("source").href = "https://github.com/SenSMon3/signal-yard" + t("", "/blob/main/README.zh-CN.md");
    $("language").textContent = t("中文", "EN");
    $("language").lang = t("zh-CN", "en");
    $("language").setAttribute("aria-label", t("切换到简体中文", "Switch to English"));
    document.dispatchEvent(new Event("languagechange"));
  }

  translate();
  if (!runs?.length) {
    $("error").textContent = t(
      "Replay data missing. Keep runs.js beside this page.",
      "未找到回放数据。请将 runs.js 与本页放在同一目录下。"
    );
    $("error").hidden = false;
    $("replay").hidden = $("audit").hidden = $("method").hidden = true;
    return;
  }

  let current = runs.find(item => item.id === query.get("run")) || runs[0];
  let index = 0;
  let timer = 0;
  let speed = 1;
  let animation;
  const last = () => current.frames.length - 1;
  const first = Number(query.get("step"));
  const shared = Number.isSafeInteger(first) && first >= 1 && first <= last() + 1;

  // Start the short run at the last frame before the switch. The event list,
  // outbox and train positions all use the same recorded frames as a full run.
  function switchPoint() {
    return current.frames.findIndex(f => f.kind === "reply" || f.kind === "expired");
  }
  const preview = query.get("play") === "1" && !shared && !motion.matches;
  let quick = preview;
  const lab = window.YARD_DEADLINE && window.createDeadlineLab?.({$, t, query, element, syncUrl});
  let deadline = Boolean(lab && query.get("run") === "deadline");

  function syncUrl() {
    const url = new URL(location.href);
    url.searchParams.set("lang", lang);
    url.searchParams.set("run", current.id);
    if (!timer || !quick) url.searchParams.delete("play");
    if (timer) url.searchParams.delete("step");
    else url.searchParams.set("step", index + 1);
    if (deadline) lab.writeUrl(url);
    else {
      url.searchParams.delete("hours");
      url.searchParams.delete("policy");
    }
    try { history.replaceState(history.state, "", url); } catch { /* file: URLs may be read-only */ }
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function button(className, label, onClick) {
    const node = element("button", className, label);
    node.type = "button";
    node.addEventListener("click", onClick);
    return node;
  }

  // Frames describe snapshots. Moving backward must restore the whole yard, including
  // the retired worker and the outbox, without reversing any previous animation.
  function siding(frame) {
    if (current.id === "redirect" && frame.lanes.A.rev > 1) {
      return frame.kind === "stale" ? t("Blocked", "拒收") : t("Replaced", "已替换");
    }
    if (current.id === "recovery" && (frame.kind === "expired" || frame.lanes.A.token > 1)) {
      return t("Expired", "已过期");
    }
    return "";
  }

  function trainX(lane, item) {
    if (item.state === "done" || item.state === "waiting") return 594;
    if (item.state !== "running") return 137;
    // Keep the first worker near the switch until the follow-up or expiry.
    if (lane === "A" && item.token === 1 && current.id !== "clarify") return 182 + 32 * item.steps;
    return 260 + 104 * item.steps;
  }

  // The file answer is a candidate on the siding. Only the recorded deliveries
  // may populate the outbox. A stale event happens after the new answer arrives.
  function displaySwitch(frame) {
    const pivot = switchPoint();
    const changed = index >= pivot;
    const finished = index === last();
    const redirect = current.id === "redirect";
    const crash = current.id === "recovery";
    const firstLine = current.frames[0].detail[lang];
    const prompt = crash
      ? t("What if w1 stops after the search?", "w1 刚搜完就退出了，怎么办？")
      : firstLine;
    const send = crash ? t("Stop the first worker", "让第一个进程停下来")
      : t("Reply “I meant the share link”", "补一句「我问的是分享链接」");
    $("dispatch-note").textContent = changed ?
      (crash ? t("The first worker stopped.", "第一个进程已退出。")
        : t("When does the share link expire?", "分享链接多久过期？")) : prompt;
    $("dispatch-label").textContent = finished ? t("Go back to the switch", "回到岔路口")
      : changed ? t("Jump to the outcome", "直接看结果") : send;
    $("dispatch").dataset.position = changed ? "turned" : "ready";
    $("dispatch").hidden = false;

    const file = $("file-label");
    const link = $("link-label");
    const sent = frame.deliveries.some(entry => entry.lane === "A" && entry.kind === "done");
    const diverted = redirect && changed;
    const seen = current.frames.slice(0,index+1);
    const duration = (key, unit) => seen.find(f => f.evidence?.quote.startsWith(key))
      ?.evidence.quote.match(new RegExp(unit + "=(\\d+)"))?.[1];
    const days = duration("FILE_TTL","days");
    const hours = duration("LINK_TTL","hours");
    file.setAttribute("visibility", days && (redirect || (crash && sent)) ? "visible" : "hidden");
    file.setAttribute("transform", diverted ? "translate(52 184)" : "translate(319 121)");
    file.querySelector("rect").setAttribute("fill", diverted ? "#ff9d8f" : sent ? "#75f1d2" : "#ffda90");
    const marker = frame.kind === "stale" ? "× " : (crash && sent) ? "✓ " : "";
    file.querySelector("text").textContent = days ? marker + t("File · " + days + " days", "文件 · " + days + " 天") : "";
    link.setAttribute("visibility", hours && sent ? "visible" : "hidden");
    link.querySelector("text").textContent = hours ? t("✓ Link · " + hours + " hr", "✓ 链接 · " + hours + " 小时") : "";
  }

  function draw(frame, previous) {
    cancelAnimationFrame(animation);
    const old = siding(frame);
    const divert = old && previous && !siding(previous);
    const blocked = frame.kind === "stale";
    displaySwitch(frame);
    const faded = frame.kind === "expired";
    const start = performance.now();
    const duration = (quick ? 510 : 790) / speed;
    const tracks = ["A", "B"].map(lane => {
      const item = frame.lanes[lane];
      const end = trainX(lane, item);
      const train = $("train-" + lane);
      const route = $("route-" + lane);
      const sent = item.state === "done" || item.state === "waiting";
      const idle = item.state === "idle";
      const changed = previous && previous.lanes[lane].rev !== item.rev;
      const begin = !previous || changed ? end : trainX(lane, previous.lanes[lane]);
      $("mail-" + lane).setAttribute("href", sent ? (item.state === "done" ? "#check" : "#ask") : "#mail");
      $("signal-" + lane).setAttribute("color", idle || (lane === "A" && faded) ? "#714655" : "#5be4c7");
      route.setAttribute("opacity", idle ? 0 : 1);

      return progress => {
        const x = begin + (end - begin) * progress;
        const alpha = idle ? .42 : lane === "A" && faded ? .24 : 1;
        train.setAttribute("opacity", changed ? alpha * progress : alpha);
        train.setAttribute("transform", `translate(${x} ${lane === "A" ? 158 : 286})`);
        route.setAttribute("stroke-dashoffset", 728 - x - (sent ? (728 - x) * progress : 0));
      };
    });
    $("route-old").setAttribute("opacity", old ? 1 : 0);
    $("gate").setAttribute("color", old ? (blocked ? "#ff8d82" : "#ffc784") : "#869bb1");
    const retired = current.frames.find(f => f.kind === "claim" && f.lane === "A");
    $("siding").textContent = old ? retired.worker + " · " + old : "";
    $("ghost").setAttribute("opacity", old ? (blocked ? 1 : .8) : 0);
    $("switch").setAttribute("transform", `rotate(${old && frame.lanes.A.token === 1 ? 14 : 0} 222 164)`);
    const spur = $("spur");
    const length = spur.getTotalLength();
    const arriving = frame.kind === "done" && frame.lane === "A";
    const fileTag = $("file-label"), linkTag = $("link-label");

    function paint(now) {
      const fraction = previous && !motion.matches ? Math.min(1, (now - start) / duration) : 1;
      const progress = fraction ** 2 * (3 - 2 * fraction);
      for (const track of tracks) track(progress);
      const fade = start => Math.max(0,(progress-start)/(1-start));
      fileTag.setAttribute("opacity",divert ? fade(.54) : arriving && !old ? fade(.74) : 1);
      linkTag.setAttribute("opacity",arriving ? fade(.74) : 1);
      if (divert) {
        const location = 14 + (length - 101) * progress;
        const point = spur.getPointAtLength(location);
        const next = spur.getPointAtLength(location + 2);
        const tilt = Math.atan2(next.y - point.y, next.x - point.x) * 180 / Math.PI;
        $("ghost").setAttribute("transform", `translate(${point.x} ${point.y - 6}) rotate(${tilt})`);
      } else if (old) {
        const x = blocked ? 470 + 22 * Math.sin(progress * Math.PI) : 470;
        $("ghost").setAttribute("transform", `translate(${x} 222)`);
      }
      if (fraction < 1) animation = requestAnimationFrame(paint);
    }
    paint(start);
  }

  function revealEvidence(seq) {
    pause();
    $("audit").open = true;
    $("rows").children[seq - 1].firstElementChild.focus();
  }

  function outbox(frame, lane) {
    const box = $("out-" + lane);
    const item = frame.lanes[lane];
    const history = current.frames.slice(0, index + 1).filter(f => f.lane === lane);
    const active = history.findLast(f => f.kind === "claim" && f.rev === item.rev);
    const expired = lane === "A" && frame.kind === "expired";
    const states = {
      idle: t("Idle", "未收到"),
      queued: t("Queued", "排队中"),
      running: expired ? t("Expired", "已过期") : t("Running", "处理中"),
      waiting: t("Waiting", "等补充"),
      done: t("Answered", "已回答"),
    };
    box.dataset.state = item.state;
    box.querySelector(".status").textContent = states[item.state];
    const messages = box.querySelector(".messages");
    messages.replaceChildren();
    const deliveries = frame.deliveries.filter(entry => entry.lane === lane);
    for (const entry of deliveries) {
      messages.append(element("p", entry.kind === "waiting" ? "question" : "", entry.text[lang]));
    }
    if (!deliveries.length) {
      const request = history.findLast(f => f.kind === "open" || f.kind === "reply");
      const prompt = request ? t("In · ", "收到 · ") + request.detail[lang] : t("No request yet.", "还没有收到请求。");
      messages.append(element("p", "empty", prompt));
    }
    const answer = history.findLast(f => f.kind === "done");
    if (answer?.evidence) {
      const {path, line} = answer.evidence;
      const link = button("evidence", path + ":" + line, () => revealEvidence(answer.seq));
      link.title = t("Show the quoted line", "查看引用原文");
      messages.append(link);
    }
    const steps = t(item.steps + (item.steps === 1 ? " step" : " steps"), item.steps + " 步");
    const stats = [t("Rev ", "版本 ") + item.rev, active?.worker, steps].filter(Boolean);
    box.querySelector(".stats").textContent = item.rev ? stats.join(" · ") : "—";
  }

  function milestone(frame) {
    const names = {
      reply: t("follow-up", "用户补充"),
      expired: t("crash", "租约到期"),
      stale: t("blocked reply", "拒收旧答案"),
      waiting: t("question", "发起追问"),
    };
    if (frame.kind === "claim" && frame.lanes[frame.lane].steps > 0) return t("takeover", "接管任务");
    return names[frame.kind];
  }

  function nextMoment() {
    const marks = current.frames.filter(milestone);
    return marks.find(f => f.seq > index + 1) || (index === last() ? marks[0] : null);
  }

  function traceRow(frame, i) {
    const row = element("li");
    const event = button("", "", () => seek(i));
    event.dataset.lane = frame.lane;
    const title = element("span", "row-name", frame.caption[lang]);
    const source = frame.eventSeq === null ? t("Clock", "时钟") : "#" + frame.eventSeq;
    const metadata = [source, frame.kind, frame.worker].filter(Boolean);
    if (frame.token) metadata.push("t" + frame.token);
    title.append(element("small", "", metadata.join(" · ")));
    event.append(
      element("span", "row-no", pad(frame.seq)),
      element("span", "row-at", "+" + frame.at + " s"),
      element("span", "badge", frame.lane),
      title,
      element("span", "row-detail", frame.detail[lang]),
    );
    if (frame.evidence) {
      const {path, line, quote} = frame.evidence;
      event.append(element("code", "", path + ":" + line + "  " + quote));
    }
    row.append(event);
    return row;
  }

  function setUpRun() {
    lab?.show(deadline);
    runs.forEach((run, i) => {
      const tab = $("scenarios").children[i];
      tab.setAttribute("aria-pressed", !deadline && run === current);
      tab.replaceChildren(element("span", "number", pad(i + 1)), element("span", "", run.title[lang]));
    });
    $("scrub").max = current.frames.length;
    $("ticks").replaceChildren(...current.frames.map(f => element("i", milestone(f) ? "key" : "")));
    $("rows").replaceChildren(...current.frames.map(traceRow));
    $("log-count").textContent = pad(current.frames.length);
    $("method-title").textContent = current.title[lang];
    $("summary").textContent = current.summary[lang];
    $("command").textContent = "python -m signal_yard demo --scenario " + current.id;
  }

  function render(previous) {
    if (deadline) {
      lab.render();
      return;
    }
    const frame = current.frames[index];
    $("replay").dataset.lane = frame.lane;
    $("replay").dataset.kind = frame.kind;
    $("caption").textContent = frame.caption[lang];
    $("detail").textContent = frame.detail[lang];
    $("event-id").textContent = [
      frame.lane, frame.worker, t("Rev ", "版本 ") + frame.rev,
      frame.worker && frame.token ? t("Token ", "令牌 ") + frame.token : "",
    ].filter(Boolean).join(" · ");
    $("clock").textContent = "+" + frame.at + " s";
    const count = frame.deliveries.length;
    $("count").textContent = t(count + " saved", "已保存 " + count + " 条");
    outbox(frame, "A");
    outbox(frame, "B");
    draw(frame, previous);
    $("scrub").value = index + 1;
    $("scrub").setAttribute("aria-valuetext", `${frame.seq} / ${last() + 1} · ${frame.caption[lang]}`);
    $("ticks").style.setProperty("--progress", (100 * index / last()) + "%");
    $("position").textContent = pad(frame.seq) + "/" + pad(last() + 1);
    for (let i = 0; i <= last(); i++) {
      $("ticks").children[i].classList.toggle("passed", i <= index);
      const row = $("rows").children[i].firstElementChild;
      if (i === index) row.setAttribute("aria-current", "step");
      else row.removeAttribute("aria-current");
    }
    const mark = nextMoment();
    const name = mark ? milestone(mark) : t("result", "最终结果");
    $("jump").firstElementChild.textContent = t("Jump to ", "跳至") + name;
    $("prev").disabled = !index;
    $("next").disabled = index === last();
    playback();
  }

  function playback() {
    const label = timer ? t("Pause", "暂停") : index === last() ? t("Replay", "重播") : t("Play", "播放");
    $("replay").classList.toggle("playing", Boolean(timer));
    $("play").dataset.icon = timer ? "pause" : index === last() ? "replay" : "play";
    $("play").querySelector("span").textContent = label;
    $("play").setAttribute("aria-label", label);
    $("speed").textContent = speed + "×";
    $("speed").setAttribute("aria-label", t("Change speed, now ", "切换速度，当前 ") + speed + "×");
    for (const id of ["speed", "prev", "next", "play"]) $(id).title = $(id).getAttribute("aria-label");
  }

  function schedule() {
    clearTimeout(timer);
    const frame = current.frames[index];
    const wait = quick
      ? (index === switchPoint() - 1 ? 1100 : milestone(frame) ? 1200 : frame.kind === "done" ? 850 : 600)
      : milestone(frame) ? 2700 : 1700;
    timer = index === last() ? 0 : setTimeout(() => seek(index + 1, true), wait / speed);
  }

  function seek(target, play = false) {
    const previous = target === index + 1 ? current.frames[index] : null;
    index = Math.max(0, Math.min(target, last()));
    if (play) schedule();
    else {
      quick = false;
      clearTimeout(timer);
      timer = 0;
    }
    render(previous);
    syncUrl();
  }

  function pause() {
    clearTimeout(timer);
    timer = 0;
    cancelAnimationFrame(animation);
    draw(current.frames[index]);
    playback();
    syncUrl();
  }

  function toggle() {
    if (timer) pause();
    else {
      if (index === last()) quick = false;
      seek(index === last() ? 0 : index, true);
    }
  }

  $("dispatch-action").addEventListener("click", () => {
    const pivot = switchPoint();
    if (index === last()) seek(pivot - 1);
    else if (index >= pivot || motion.matches) seek(last());
    else {
      // Resolve the recorded search before turning the switch. This gives the
      // previous train a real starting point even if the visitor acts early.
      if (index !== pivot - 1) seek(pivot - 1);
      quick = true;
      seek(pivot, true);
    }
  });

  for (const item of runs) {
    $("scenarios").append(button("", "", () => {
      deadline = false;
      current = item;
      quick = false;
      setUpRun();
      seek(motion.matches ? last() : 0, !motion.matches);
    }));
  }
  if (lab) {
    const tab = button("", "", () => {
      pause();
      deadline = true;
      setUpRun();
      render();
      syncUrl();
    });
    tab.id = "deadline-tab";
    $("scenarios").append(tab);
    $("scenarios").classList.add("with-lab");
  }
  $("play").addEventListener("click", toggle);
  $("prev").addEventListener("click", () => seek(index - 1));
  $("next").addEventListener("click", () => seek(index + 1));
  $("jump").addEventListener("click", () => seek((nextMoment()?.seq ?? last() + 1) - 1));
  $("scrub").addEventListener("input", event => seek(event.target.valueAsNumber - 1));
  $("speed").addEventListener("click", () => {
    speed = speed === 2 ? .5 : speed * 2;
    if (timer) schedule();
    playback();
  });
  $("language").addEventListener("click", () => {
    lang = t("zh", "en");
    translate();
    setUpRun();
    render();
    syncUrl();
  });
  document.addEventListener("keydown", event => {
    if (deadline) return;
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.closest("header, input, summary")) return;
    if (event.code === "Space" && !event.target.closest("button, a")) toggle();
    else if (event.key === "ArrowLeft") seek(index - 1);
    else if (event.key === "ArrowRight") seek(index + 1);
    else return;
    event.preventDefault();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && timer) pause();
  });
  motion.addEventListener("change", () => { if (motion.matches) pause(); });
  setUpRun();
  index = shared ? first - 1 : motion.matches ? last() : preview ? switchPoint() - 1 : 0;
  if (!deadline && !motion.matches && !shared) schedule();
  render();
})();

// Keep ordinary links usable with the keyboard, in a new tab or as a copied URL.
(() => {
  const nav = document.querySelector(".demo-links");
  const trigger = nav.querySelector(".demo-switch");
  const list = nav.querySelector(".demo-list");
  const links = [...list.querySelectorAll("a")];
  function setOpen(open) {
    list.hidden = !open;
    trigger.setAttribute("aria-expanded", String(open));
    if (open) list.scrollTop = 0;
  }
  function updateLinks() {
    for (const a of nav.querySelectorAll("a")) {
      a.search = document.documentElement.lang === "zh-CN" ? "?lang=zh" : "";
    }
    setOpen(false);
  }
  trigger.addEventListener("click", () => setOpen(list.hidden));
  nav.addEventListener("keydown", event => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const key = event.key;
    // Arrow shortcuts on the recording must not run while choosing a demo.
    if (key.startsWith("Arrow")) event.stopPropagation();
    if (key === "Escape" && !list.hidden) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      trigger.focus();
      return;
    }
    if (event.target === trigger && (key === "ArrowDown" || key === "ArrowUp")) {
      event.preventDefault();
      setOpen(true);
      links[key === "ArrowDown" ? 0 : links.length - 1].focus();
      return;
    }
    const i = links.indexOf(event.target);
    if (i < 0) return;
    const next = {
      ArrowDown: (i + 1) % links.length,
      ArrowUp: (i + links.length - 1) % links.length,
      Home: 0,
      End: links.length - 1
    }[key];
    if (next !== undefined) {
      event.preventDefault();
      links[next].focus();
    }
  });
  function dismiss(event) {
    if (!list.hidden && !nav.contains(event.target)) setOpen(false);
  }
  document.addEventListener("click", dismiss);
  document.addEventListener("focusin", dismiss);
  document.addEventListener("languagechange", updateLinks);
  window.addEventListener("pageshow", updateLinks);
  updateLinks();
})();
