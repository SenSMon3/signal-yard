(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const all = sel => Array.from(document.querySelectorAll(sel));
  const text = (id, value) => { if ($(id).textContent !== value) $(id).textContent = value; };
  const set = (id, name, value) => $(id).setAttribute(name, value);
  const el = (tag, label, cls) => {
    const node = document.createElement(tag);
    if (label != null) node.textContent = label;
    if (cls) node.className = cls;
    return node;
  };
  const param = new URL(location.href).searchParams;
  const scenes = {
    resume:["429 · New worker", "429 · 换人接手"],
    cancel:["429 · Cancel at 3 s", "429 · 第 3 秒撤回"],
    late:["429 · Worker arrives late", "429 · 接手太晚"],
    busy:["503 · Busy twice", "503 · 连续两次繁忙"],
    auth:["401 · Access denied", "401 · 身份验证失败"]
  };
  const budgets = [5, 8, 12, 20], modes = ["names","descriptions","reversed"];
  const github = "https://github.com/SenSMon3/signal-yard/blob/main/docs/";
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const file = location.protocol === "file:";
  let cn = param.get("lang")==="zh", skills = param.get("view")==="skills";
  let mode = modes.includes(param.get("mode")) ? param.get("mode") : "descriptions";
  let incident = Object.hasOwn(scenes, param.get("scene")) ? param.get("scene") : "resume";
  let budget = budgets.includes(+param.get("budget")) ? +param.get("budget") : 12;
  let runs, lab, row, sample, lastSecond, phase = 0, animating = false, frame, previous;
  let announcement, copyTimer, reported = -1, ready = false;
  const lang = () => cn ? "zh" : "en";
  const t = (en, zh) => cn ? zh : en;
  const clamp = x => Math.min(1, Math.max(x, 0));
  const ease = p => { const f=clamp(p); return f*f*(3-2*f); };
  const press = (button, state) => button.setAttribute("aria-pressed", state ? "true" : "false");
  const label = (button, name) => { button.title = name; button.setAttribute("aria-label",name); };

  async function load(name) {
    const packed = $("embedded-" + name);
    if (packed) return JSON.parse(packed.textContent);
    const response = await fetch(name+".json", {credentials:"omit"});
    if (!response.ok) throw Error(name);
    return response.json();
  }
  // Do not interpolate missing results or show one recording under another label.
  function checkData(a, b) {
    const require = ok => { if (!ok) throw Error("inconsistent recording"); };
    require(a.format === "yard.shift/1" && a.clock==="controlled" && a.provider==="loopback-script");
    const paths = new Set();
    for (const r of a.cases) {
      const key = r.scene + "/" + r.budget;
      require(Object.hasOwn(scenes,r.scene) && budgets.includes(r.budget) && !paths.has(key));
      paths.add(key);
      const status = r.scene==="busy"?503:r.scene==="auth"?401:429;
      const waits = status!==401 && r.budget>8;
      const retried = waits && ["resume","busy"].includes(r.scene);
      const ok = waits && r.scene==="resume";
      const stop = waits && r.scene==="cancel";
      require(r.status===status && r.after===8 && r.deadline===r.budget && r.wake===(waits?8:null));
      require(r.event===({resume:"restart",cancel:"cancel",late:"late",busy:"repeat",auth:"restart"})[r.scene]);
      require(r.state===(ok?"done":stop?"cancelled":"failed") && r.first===(waits?"deferred":"failed"));
      require(r.reason===(ok||stop?null:status===401?"model_error":retried&&r.budget===20?"retry_limit":"deadline"));
      require(JSON.stringify(r.calls)===JSON.stringify(retried?[status,ok?200:503]:[status]));
      require(r.answers.join(",")===(ok?"B04,A17":"B04") && !!r.answer===ok && r.citations.length===(ok?3:0));
      require(r.local_citations.length===1 && r.local_citations[0].path==="webhooks.py" &&
        r.local_citations[0].line===3 && r.local_citations[0].quote.startsWith("ATTEMPTS = 3 "));
      let time = -1;
      for (const [at,ticket,kind,token] of r.events) {
        require(Number.isFinite(at) && at>=0 && at>=time && at<=r.deadline && ["A17","B04"].includes(ticket));
        require(["open","claim","checkpoint","deferred","done","failed","cancel"].includes(kind) && Number.isInteger(token));
        time=at;
      }
      const times = (id,name) => r.events.filter(e=>e[1]===id && e[2]===name).map(e=>e[0]).join(",");
      require(times("A17","claim")===(retried?"0,8":"0") && times("B04","done")==="1");
      require(times("A17","done")===(ok?"8":"") && times("A17","cancel")===(stop?"3":""));
      require(times("A17","deferred")===(waits?"0":""));
      require(times("A17","failed")===(ok||stop?"":!waits?"0":r.scene==="late"?String(r.budget):"8"));
    }
    require(paths.size===20 && b.format==="yard.skills/1" && b.rows.length===24 && b.model==="qwen2.5:0.5b");
    const ids = new Set(), choices = b.catalog.map(c=>c.name);
    require(choices.join(",")==="link-expiry,retry-budget" && b.catalog.every(c=>typeof c.description==="string"));
    for (const q of b.rows) {
      require(/^(en|zh)[a-zA-Z0-9]+$/.test(q.id) && !ids.has(q.id) && typeof q.text==="string");
      ids.add(q.id);
      require([...modes,"expected"].every(key=>q[key]===null || choices.includes(q[key])));
    }
    for (const id of ids) require(ids.has((id.startsWith("en")?"zh":"en")+id.slice(2)));
    require(["zhTTL","enTTL","zhPwd","enPwd"].every(id=>ids.has(id)));
    for (const m of modes) {
      const count = predicate => b.rows.filter(q=>predicate(q.expected,q[m])).length;
      const v = b.totals[m];
      require(v.correct===count((a,x)=>a===x) && v.false_picks===count((a,x)=>!a&&x));
      require(v.missed===count((a,x)=>a&&!x) && v.wrong_skill===count((a,x)=>a&&x&&a!==x) && v.invalid===0);
    }
  }
  function save() {
    if (file) return;
    const url = new URL(location.href);
    for (const [k,v] of Object.entries({lang:lang(), view:skills?"skills":"shift",
      scene:incident, budget, sample:sample.id, mode})) url.searchParams.set(k,v);
    if (url.href!==location.href) history.replaceState(null,"",url);
  }
  function translate() {
    document.documentElement.lang=t("en","zh-CN");
    all("[data-zh]").forEach(node=>{
      node.dataset.en ??= node.textContent;
      node.textContent=t(node.dataset.en,node.dataset.zh);
    });
    all("[data-label]").forEach(node=>{
      node.dataset.enLabel ??= node.getAttribute("aria-label");
      node.setAttribute("aria-label",t(node.dataset.enLabel,node.dataset.label));
    });
    all("a.localized").forEach(a=>{
      const u=new URL(a.href);
      u.searchParams.set("lang",lang());
      a.href=u.href;
    });
    $("incident").replaceChildren(...Object.entries(scenes).map(([k,label])=>new Option(t(...label),k)));
    $("incident").value=incident;
    if (!ready) text("problem",t("The recordings are missing or inconsistent. Reload the page or run python -m lab.shift from the repository.",
      "回放记录缺失或不一致。请刷新，或在仓库根目录运行 python -m lab.shift 检查数据。"));
  }
  function heading() {
    save();
    $("shift").hidden=skills;
    $("skills").hidden=!skills;
    press($("toShift"),!skills);
    press($("toSkills"),skills);
    document.title=(skills?t("Skill test","技能盲测"):t("Night shift","夜班调度"))+" · Signal Yard";
    text("kicker",skills ? "02 / "+lab.model+" · "+t("72 local calls","72 次本地调用") : "01 / "+t("Agent harness · SQLite","智能体调度 · SQLite"));
    text("headline",skills?t("What if we swap the skills?","调换顺序，模型还选它吗？"):t("Can the next job go first?","下一单能先跑吗？"));
    text("deck",skills?t("One prompt, three ways to list the same two skills. Try reversing them.","同一道题，同两个技能。试试把排在前面的换到后面。"):
      t("One worker. Two requests. The model gateway asks A17 to wait eight seconds.","只有一个执行位。模型网关让 A17 等 8 秒，这时 B04 进来了。"));
    $("guide").href=github+(skills?"skill-eval":"gateway")+t("",".zh-CN")+".md";
    $("data").href=(file?github+"shift/":"")+(skills?"skills":"runs")+".json";
    text("disclosure",skills?t("Recorded on a local CPU. This page makes no model calls.","本地 CPU 实测记录。此页不会请求模型。"):
      t("Replay of a local HTTP script and real SQLite events. The clock is controlled.","回放来自本机 HTTP 脚本和 SQLite 事件。时间由测试时钟控制。"));
    text("command",skills?"python -m lab.skill_eval --check examples/skill-eval.json":
      "python -m signal_yard drill --status "+row.status+" --event "+row.event+" --budget "+budget+t(""," --lang zh"));
    clearTimeout(copyTimer);
    text("copy",t("Copy command","复制命令"));
  }
  function conclusion() {
    if (row.state==="done") return [t("Both answered","两单都答完了"),t(
      "B04 finished at 1 s. A new worker picked up A17 at 8 s and checked three lines of code. The link lasts six hours.",
      "B04 在第 1 秒拿到答复。第 8 秒，另一名执行器接手 A17，核对三行代码，确认链接还能用 6 小时。"),"good"];
    if (row.state==="cancelled") return [t("Cancelled at 3 s","第 3 秒撤回"),t(
      "The user cancelled while A17 was waiting. At 8 s there was nothing to pick up. No second request went out.",
      "A17 等到第 3 秒被用户撤回。第 8 秒再来领取时，队列里已没有它，网关只收到一次请求。"),"stop"];
    if (row.status===401) return [t("Check credentials","先检查凭据"),t(
      "A17 stopped at the first 401. A Retry-After header alone cannot grant access. B04 still finished locally.",
      "即便带了 Retry-After，401 也不会触发重试。A17 停下，B04 仍由本地处理。"),"stop"];
    if (!row.wake) return [t("No time to retry","来不及重试"),budget===8?t(
      "At 8 s the window is already closed. A17 stops immediately. Give it 12 s and compare.",
      "到第 8 秒就已经截止。A17 收到响应就停下了。把时限调到 12 秒再试。"):t(
      "The gateway asked for eight seconds. A17 only has five, so the worker stops immediately.",
      "要等 8 秒，时限只有 5 秒。A17 当场停下，没有占住执行位。"),"stop"];
    if (row.scene==="late") return [t("Missed the handoff","接手晚了"),t(
      "A17 was ready at 8 s. The next worker arrived at "+budget+" s, exactly at the deadline. It made no call.",
      "第 8 秒起就可以接手。新执行器到第 "+budget+" 秒才来，刚好到期，没有再请求网关。"),"stop"];
    return [t("Another 503","又一次 503"),row.reason==="retry_limit"?t(
      "A second wait would fit. But the one allowed retry is gone, so there is no third call.",
      "再等一轮也来得及，但唯一一次重试已经用掉，没有第三次调用。"):t(
      "The next slot would open at 16 s, past the 12 s deadline. No third call.",
      "再等 8 秒就是第 16 秒，已经超过 12 秒时限。没有第三次调用。"),"stop"];
  }
  function transcript() {
    const words = {open:"收到", claim:"领取", deferred:"延后", checkpoint:"检查点", done:"答复", failed:"失败", cancel:"撤回"};
    $("events").replaceChildren(...row.events.map(([at,id,kind,token])=>{
      const btn=el("button");
      btn.append(el("span",at+"s"),el("b",id),el("span",t(kind,words[kind])),el("span","#"+token));
      btn.onclick=()=>seek(at);
      return btn;
    }));
    text("logCount",row.events.length+t(" events"," 条"));
    text("ask",t("A17 · The file expires in six hours. Will a 24-hour link still work tomorrow?",
      "A17 · 文件再过 6 小时就删了。现在发一条 24 小时链接，明天还能打开吗？"));
    text("answer",row.answer?t(row.answer,"链接只能再用 6 小时，文件会先过期。"):t("No answer for A17. ","A17 没有给出答复。")+conclusion()[1]);
    $("cite").replaceChildren(...row.citations.map(q=>el("code",q.path+":"+q.line+"  "+q.quote)));
    $("sourceLink").hidden=!row.citations.length;
    text("localAsk",t("B04 · How many attempts do webhooks get?","B04 · Webhook 最多发送几次？"));
    const proof=row.local_citations[0];
    $("localEvidence").replaceChildren(el("code",proof.path+":"+proof.line+"  "+proof.quote));
  }
  function selectRun() {
    row = runs.cases.find(r=>r.budget===budget && r.scene===incident);
    lastSecond = row.events.at(-1)[0];
    $("incident").value=incident;
    all("[data-time]").forEach(button=>press(button,Number(button.dataset.time)===budget));
    text("until"," / "+budget+"s");
    const compare = budget<=8 ? 12:8;
    text("hint",incident==="auth"?t("Only 429 and 503 are eligible. Try a different response.","只有 429 和 503 可以按提示重试。换一种响应试试。"):
      t("A retry has to start before the deadline. What happens at exactly 8 seconds?","把时限调到 8 秒试试。重试必须早于截止时间，刚好到点也不行。"));
    text("compare",incident==="auth"?t("Try 429 →","换成 429 →"):t("Compare "+compare+" s →","换成 "+compare+" 秒 →"));
    $("compare").onclick=()=>{ if (incident==="auth") incident="resume"; else budget=compare; change(); };
    $("marks").replaceChildren(...[...new Set([0,1,...row.events.map(e=>e[0])])].map(at=>{
      const btn=el("button",at+"s · "+(at===0?"A17":at===1?"B04":t("End","结果")));
      btn.onclick=()=>seek(at);
      return btn;
    }));
    transcript();
    heading();
    reported=-1;
    announcement="";
  }
  function paint() {
    // Give simultaneous SQLite events a little screen time. The visible clock
    // never advances beyond the final event, even during the arrival animation.
    const elapsed = phase * (lastSecond+1.18);
    const now=Math.min(lastSecond,elapsed);
    const aTime=row.wake?lastSecond:0;
    const done=now>=aTime;
    const bDone=now>=1;
    const progressed = row.state==="done" ? ease((elapsed-8)/1.14) : 0;
    const xA=258+91*ease(elapsed/.82)+455*progressed;
    const xB=242+522*ease(elapsed/1.12);
    const slide=(id,x,y)=>set(id,"transform","translate("+x.toFixed(2)+" "+y+")");
    slide("trainA",xA,238);
    slide("trainB",xB,345);
    slide("cloud",phase*44,0);
    slide("flock",phase*575-60,27*Math.cos(phase*5));
    slide("flies",5*Math.sin(phase*8),6*Math.sin(phase*5));
    set("flies","opacity",.5+.4*Math.cos(phase*20));
    set("hands","transform","rotate("+now*6+" 27 -80)");
    const allowed=done && row.state==="done";
    set("red","fill",allowed?"#533943":"#ff6759");
    set("green","fill",allowed?"#53f3bf":"#254954");
    set("glow","cy",allowed?179:157);
    set("glow","opacity",.63+.24*Math.sin(elapsed*5));
    set("trainA","opacity",done&&!allowed?.50:1);
    const ratio=Math.round(phase*1000);
    $("scrub").value=ratio;
    $("scrub").style.setProperty("--value",ratio/10+"%");
    const second=Math.floor(now);
    if (second===reported) return;
    reported=second;
    text("clock","00:"+String(second).padStart(2,"0"));
    const calls=row.calls.slice(0,done?2:1);
    text("calls",calls.join(" → "));
    text("answered",Number(bDone)+Number(allowed)+" / 2");
    const status=done?row.state:now>=8?"ready":"deferred";
    const display = done ? (allowed ? "200 · OK" : row.state==="cancelled" ? "CANCEL" :
      row.calls.at(-1) + " · STOP") : now>=8 ? "READY" : row.status+" · "+(8-second)+"s";
    text("display",display);
    set("display","fill",allowed?"#91f3d1":done?"#ffaea0":"#ffdc91");
    set("dot","width",Math.round(110*(done ? 1 : clamp(now/8))));
    set("dot","fill",allowed?"#91f3d1":done?"#ffaea0":"#ffdc91");
    $("shift").dataset.state=status;
    text("aState",({done:t("6 hours","6 小时"),ready:t("Ready","等人接手"),cancelled:t("Cancelled","已撤回"),
      failed:t("Stopped","已终止"),deferred:t("Wait ","还要等 ")+(8-second)+"s"})[status]);
    text("bState",bDone?t("3 attempts","3 次"):t("Incoming","进站中"));
    const note = done?conclusion():now>=8?[t("Ready, no worker","还没人接手"),
      t("The wait is over. The deadline keeps running while A17 is back in the queue.",
        "等够了 8 秒，A17 已经可以重试。迟迟没人接手，时限还在倒数。")]:
      bDone?[t("B04 got through","B04 先拿到了答复"),t(
        "The local lookup found three attempts. A17 is parked in SQLite. A worker can pick it up at 8 s.",
        "B04 查到回调最多试 3 次。A17 的重试时间已写进 SQLite，第 8 秒起可以接手。")]:
        [t("A17 gives up its slot","A17 让出了执行位"),t(
          "The gateway returned "+row.status+" and asked for eight seconds. The worker saves the retry time and takes the next job.",
          "网关返回 "+row.status+"，要求等 8 秒。执行器记下重试时间，腾出手去处理 B04。")];
    text("status",note[0]); text("explain",note[1]);
    $("note").dataset.tone=note[2]||"wait";
    const spoken = note[0]+" · "+$("answered").textContent;
    if (announcement!==spoken) { text("say",spoken); announcement=spoken; }
    set("scrub","aria-valuetext",second+"s · "+spoken);
    const index=row.events.findLastIndex(e=>e[0]<=now);
    Array.from($("events").children).forEach((btn,i)=>btn.classList.toggle("active",i===index));
  }
  function playButton() {
    const name=animating?t("Pause","暂停"):phase===1?t("Replay","重播"):t("Play","播放");
    label($("play"),name);
    set("playShape","d",animating?"M5 4h5v16H5zM14 4h5v16h-5z":phase===1?
      "M12 3a9 9 0 1 1-8.8 11h3.1A6 6 0 1 0 8 7.5L11 11H2V2l3.8 3.6Q8.2 3 12 3Z":"M5 3L21 12 5 21Z");
  }
  function stop() { cancelAnimationFrame(frame); animating=false; playButton(); }
  function tick(ts) {
    if (!animating) return;
    const duration=Math.min(12000,Math.max(4000,(lastSecond+1.18)*1000));
    phase=clamp(phase+Math.max(0,ts-previous)/duration);
    previous=ts;
    paint();
    if (phase<1) frame=requestAnimationFrame(tick);
    else stop();
  }
  function play() {
    if (phase>=1) phase=0;
    animating=true;
    previous=performance.now();
    playButton();
    paint();
    frame=requestAnimationFrame(tick);
  }
  function seek(at) {
    phase=at>=lastSecond?1:clamp(at/(lastSecond+1.18)+.00001);
    stop(); paint();
  }
  function change() {
    stop(); selectRun();
    if (reduced.matches) seek(lastSecond);
    else { phase=0; play(); }
  }
  function drawSkills() {
    const n=lab.rows.indexOf(sample);
    const pick=sample[mode], right=sample.expected===pick;
    const catalog=lab.catalog.slice();
    if (mode==="reversed") catalog.reverse();
    text("item",String(n+1).padStart(2,"0")+" / 24  ·  "+sample.id);
    text("prompt",sample.text);
    $("prompt").lang=sample.id.startsWith("zh")?"zh-CN":"en";
    $("candidates").replaceChildren(...catalog.map((skill,i)=>{
      const active=skill.name===pick;
      $("path"+i).classList.toggle("chosen",active);
      const card=el("div",null,active?"candidate chosen":"candidate");
      card.append(el("b",skill.name));
      if (mode!=="names") card.append(el("p",skill.description));
      return card;
    }));
    const none = t("neither","都不选");
    $("verdict").dataset.result=right?"hit":"miss";
    $("verdict").dataset.choice=pick||"none";
    text("verdict",t("Model picked ","模型选择 ")+(pick||none)+(right?t(" · Correct"," · 选对了"):t(" · Expected "," · 应选 ")+(sample.expected||none)));
    all("[data-mode]").forEach(btn=>{
      const m=btn.dataset.mode;
      press(btn,mode===m);
      btn.querySelector("b").textContent=lab.totals[m].correct+" / 24";
    });
    Array.from($("matrix").children).forEach((btn,i)=>{
      const item=lab.rows[i], ok=item[mode]===item.expected;
      btn.classList.toggle("hit",ok);
      press(btn,i===n);
      label(btn,(i+1)+" · "+item.id+" · "+(ok?t("correct","正确"):t("miss","错误"))+" · "+item.text);
    });
    const score=lab.totals[mode].correct;
    text("scoreKey",t("Green = correct ","绿色为正确 ")+score+t(" · Orange = wrong "," · 橙色为错误 ")+(24-score));
    const flips=lab.rows.filter(q=>q.reversed!==q.descriptions).length;
    text("why",t("When both the catalog and the allowed values were reversed, "+flips+" of 24 answers changed.",
      "同时调换技能清单和可选值的顺序，24 道题里有 "+flips+" 道改了答案。"));
    text("method",t(
      "Each question ran three times on "+lab.model+" with a different catalog presentation. Eight questions had no single correct skill. The model still picked one in all three runs for every one of them. Reversing the order changed both the prompt and the schema, so this run cannot isolate which one mattered. The CLI asks you to approve a skill before it can reach the worker.",
      "每道题用 "+lab.model+" 跑三次，每次换一种展示方式。有 8 道题不该只选一个技能，有的与两者都无关，有的同时需要两个。模型在这 24 次调用里却都选了一个。反转顺序时，提示词和输出约束一起变了，单靠这组数据没法断定哪一项起作用。命令行只给建议，交给执行器之前要由你选定技能。"));
    heading();
  }
  function show(view) {
    if (!view && skills) { skills=false; selectRun(); paint(); playButton(); if (!phase && !reduced.matches) play(); return; }
    if (view) { stop(); skills=true; drawSkills(); }
  }
  function setup() {
    sample=lab.rows.find(q=>q.id===param.get("sample"))||lab.rows.find(q=>q.id===lang()+"TTL");
    $("matrix").replaceChildren(...lab.rows.map((q,i)=>{
      const btn=el("button",String(i+1).padStart(2,"0"));
      btn.dataset.sample=q.id;
      btn.onclick=()=>{ sample=q; drawSkills(); };
      return btn;
    }));
    all("[data-mode]").forEach(btn=>btn.onclick=()=>{mode=btn.dataset.mode; drawSkills();});
    const step=n=>{sample=lab.rows[(lab.rows.indexOf(sample)+n+24)%24]; drawSkills();};
    $("prev").onclick=()=>step(-1);
    $("next").onclick=()=>step(1);
    $("miss").onclick=()=>{sample=lab.rows.find(q=>q.id===lang()+"Pwd"); drawSkills();};
    $("toShift").onclick=()=>show(false);
    $("toSkills").onclick=()=>show(true);
    $("reset").onclick=()=>{ incident="resume"; budget=12; change(); };
    $("incident").onchange=e=>{ incident=e.target.value; change(); };
    all("[data-time]").forEach(btn=>btn.onclick=()=>{ budget=Number(btn.dataset.time); change(); });
    $("play").onclick=()=>animating?stop():play();
    $("end").onclick=()=>seek(lastSecond);
    $("scrub").oninput=e=>{phase=Number(e.target.value)/1000; stop(); paint();};
    $("copy").onclick=async()=>{
      try {
        await navigator.clipboard.writeText($("command").textContent);
        text("copy",t("Copied","已复制"));
      } catch {
        const selection=getSelection();
        selection.selectAllChildren($("command"));
        text("copy",t("Text selected","已选中文本"));
      }
      clearTimeout(copyTimer);
      copyTimer=setTimeout(()=>text("copy",t("Copy command","复制命令")),2000);
    };
    document.addEventListener("visibilitychange",()=>{if(document.hidden)stop();});
    reduced.addEventListener("change",()=>{if(reduced.matches)stop();});
  }
  function localize() {
    translate();
    if (!ready) return;
    selectRun(); paint(); playButton();
    if (skills) drawSkills();
  }
  document.addEventListener("click",e=>{if(!$("jump").contains(e.target))$("jump").open=false;});
  document.addEventListener("keydown",e=>{
    if(e.key==="Escape" && $("jump").open) {
      $("jump").open=false; $("jump").querySelector("summary").focus();
    }
  });
  $("language").onclick=()=>{cn=!cn; localize();};
  translate();
  Promise.all([load("runs"),load("skills")]).then(([a,b])=>{
    checkData(a,b);
    runs=a; lab=b;
    setup(); ready=true;
    localize();
    $("app").hidden=false;
    if (!skills && !reduced.matches && !document.hidden && param.get("play")!=="0") play();
    else if (reduced.matches || param.get("play")==="0") seek(lastSecond);
  }).catch(()=>{
    ready=false;
    $("app").hidden=true;
    $("problem").hidden=false;
  });
})();
