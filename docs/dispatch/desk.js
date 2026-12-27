// The parcel follows one recorded branch. Only the playback clock runs in the browser.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const all = (q) => [...document.querySelectorAll(q)];
  const initial = new URLSearchParams(location.search);
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const lookup = (key, values, fallback) => values.includes(initial.get(key)) ? initial.get(key) : fallback;
  let zh = /^(zh|zh-cn|zh-hans|cn)$/i.test(initial.get("lang") || "");
  let age = initial.get("age") === "21" ? 21 : 12;
  let change = lookup("policy", ["before", "during", "never"], "during");
  let printer = lookup("printer", ["retry", "clean", "manual"], "retry");
  let phase = "intake", paused = reduced.matches, through = false, timer, toast, data;
  const t = (en, cn) => zh ? cn : en;
  const labels = all("[data-cn]").map(node => [node, node.textContent, node.dataset.cn]);
  const site = (path) => "https://sensmon3.github.io/" + path + "/?lang=" + t("en", "zh");
  const source = "https://github.com/SenSMon3/signal-yard";
  const stages = ["intake","recall","check","review","send","lost","done","outside","deny"];
  const options = {
    age:["12","21"], policy:["before","during","never"],
    printer:["retry","clean","manual"], step:stages, trial:["open","keep","check","late"], play:["0","1"]
  };
  const badLink = Object.entries(options).some(([key,values]) =>
    initial.has(key) && (initial.getAll(key).length !== 1 || !values.includes(initial.get(key))));
  const ends = ["done","outside","deny"];
  const pick = (mode) => data.cases.find(c => c.days === age && c.change === change &&
    (c.mode === mode || c.mode === "outside"));
  const record = () => pick(phase === "deny" ? "deny" : printer);
  const put = (id, text) => { $(id).textContent = text; };
  const setLabel = (node,text) => {node.title = text; node.setAttribute("aria-label",text);};
  function warnLink() {
    put("loading",t("This link has an invalid option. Restarting at intake, paused.",
      "链接中的选项有误，已回到收单步骤并暂停。"));
    $("loading").setAttribute("role","alert");
  }
  function useLanguage() {
    document.documentElement.lang = t("en","zh-CN");
    document.title = t("Did the label print?", "面单打出来了吗？") + " · Signal Yard";
    for (const [n,en,cn] of labels) n.textContent = t(en,cn);
    for (const node of all("[data-title]")) setLabel(node, t(...node.dataset.title.split("|")));
    for (const link of all("a.site")) {
      const url = new URL(link.href);
      url.searchParams.set("lang", t("en","zh"));
      link.href = url.href;
    }
    paintTrial();
    $("guide").href = source + "/blob/main/docs/dispatch" + t("", ".zh-CN") + ".md";
    $("github").href = source + t("", "/blob/main/README.zh-CN.md");
    $("lang").lang = t("zh-CN", "en");
    put("lang",t("中文","EN"));
    $("projects").querySelector("summary").setAttribute("aria-label",t("Switch project","切换项目"));
    if (badLink && !$("loading").hidden && data) warnLink();
    put("unit", t("DAYS","天"));
    $("markers").setAttribute("aria-label", t("Replay","回放"));
  }
  function linkState() {
    const url = new URL(location.href);
    url.search = new URLSearchParams({
      lang:t("en","zh"), age:String(age), policy:change, printer, step:phase
    });
    if ($("trial").open) url.searchParams.set("trial",choice || "open");
    url.hash = "";
    if (location.protocol !== "file:") history.replaceState(null,"",url);
    return url.href;
  }
  function story(c) {
    const n = c.window;
    const message = {
      intake: [
        t("Can I send this back?", "这件还能退吗？"),
        t("It arrived " + age + " days ago. The same request came in twice. Redis kept one job.",
          "签收已过 " + age + " 天。申请发了两遍，Redis 只排了一次队。")
      ],
      recall: c.memory === "stale" ? [
        t("That 30-day note is out of date.", "记忆里的 30 天已经过期。"),
        t("The handbook changed before the request. The old note stays out of the answer.",
          "买家申请退货前，手册就改了。Agent 跳过了旧记录。")
      ] : [
        t("The agent remembers 30 days.", "Agent 记得可以退 30 天。"),
        t("That matches the handbook for now. The agent can read the rule but can’t print.",
          "此刻手册也是这么写的。Agent 可以查条款，没有打印权限。")
      ],
      check: change === "during" ? [
        t("The rule just changed.", "刚查完，条款就改了。"),
        t("Same file, same line. It now says 14 days. The first answer is dropped and checked again.",
          "还是手册第 3 行，30 天变成了 14 天。旧答案被拦下，Agent 重新核对。")
      ] : [
        t("Line 3 says " + n + " days.", "手册第 3 行写着 " + n + " 天。"),
        t("The tool checks the full document. A separate WebAssembly rule checks the result.",
          "只读工具核对了整份手册，商家的 WebAssembly 规则再算一遍。")
      ],
      review: [
        t("Print this return label?", "要打印退货面单吗？"),
        t("Day " + age + " is within the " + n + "-day window. Both checks agree. Only you can approve the label.",
          "签收 " + age + " 天，符合 " + n + " 天的退货条件。")
      ],
      send: [
        t("One job sent to the printer.", "打印请求已发出。"),
        t("You approved order " + c.order + ". The desk is waiting for a receipt.",
          "你批准了 " + c.order + "。工作台正在等打印机回执。")
      ],
      lost: printer === "manual" ? [
        t("No reply. Check the printer log?", "回执丢了。查一下打印记录？"),
        t("This printer can’t recognize a retry. Sending the order again could print a second copy.",
          "这台打印机不会去重。再发一次，可能就多出一张。")
      ] : [
        t("No reply. Try the same job again?", "回执丢了。用原单号重试？"),
        t("The printer remembers each job ID. If the label already printed, it can return the first receipt.",
          "打印机会记住任务编号。要是已经打过，就只返回原来的回执。")
      ],
      done: [
        t("One label for " + c.order + ".", c.order + " 只打了一张。"),
        printer === "retry" ? t("Two requests, one job ID. The retry got the original receipt. No second label.",
          "发了两次请求，任务编号相同。第二次拿到了原回执，没再出纸。") :
        printer === "manual" ? t("The log shows one matching label. You saved that receipt without sending another request.",
          "打印记录里只有一张匹配的面单。补录回执即可，不用再发请求。") :
        t("The printer confirmed the first request. The desk saved the receipt for the next lookup.",
          "打印机第一次就回了消息。工作台记下了回执，下次可以直接查。")
      ],
      outside: [
        t("Seven days too late.", "已经超过退货期限 7 天。"),
        t("Day 21 would have passed under the old rule. The current limit is 14 days. Nothing went to the printer.",
          "按旧条款，第 21 天还能退。现在只给 14 天，没向打印机发请求。")
      ],
      deny: [
        t("You kept the label on hold.", "你拒绝了这次打印。"),
        t("An eligible return still needs approval. The printer received nothing.",
          "符合退货条件，仍需人工批准。打印机没有收到请求。")
      ]
    };
    if (through && phase==="review") {
      message.review = [
        t("The demo approves this label.", "演示将自动批准打印。"),
        t("Day " + age + " is within " + n + " days. In an interactive run, you decide.",
          "签收 " + age + " 天，符合 " + n + " 天的退货条件。手动模式下由你决定。")
      ];
    }
    const [title,line] = message[phase];
    put("title",title);
    put("line",line);
  }
  function advance() {
    return ({
      intake:"recall", recall:"check", check:record().eligible ? "review" : "outside",
      review:"send", send:printer === "clean" ? "done" : "lost", lost:"done"
    })[phase];
  }
  function clock() {
    clearTimeout(timer);
    const next = advance();
    if ($("actions").contains(document.activeElement) || $("markers").contains(document.activeElement)) return;
    if (!next || paused || (!through && ["review","lost"].includes(phase)) || document.hidden) return;
    const duration = {intake:1700,recall:2100,check:2450,review:2250,send:1400,lost:2900};
    timer = setTimeout(() => go(next, false),duration[phase]);
  }
  function go(next, handsOn=true) {
    $("loading").hidden=true;
    if (handsOn || ends.includes(next)) through = false;
    phase = next;
    render();
    clock();
  }
  function action(text,id,handler,box) {
    const button = document.createElement("button");
    button.type="button";
    button.textContent=text;
    button.dataset.action = id;
    button.addEventListener("click",handler);
    box.append(button);
    return button;
  }
  function controls(c) {
    const hadFocus = $("actions").contains(document.activeElement) && document.activeElement.matches(":focus-visible");
    const markerFocus = $("markers").contains(document.activeElement) && document.activeElement.matches(":focus-visible");
    const active = {intake:0,recall:1,check:2,review:3,send:4,lost:4,done:4,outside:3,deny:3}[phase];
    const marks = [
      [t("Intake","收单"),"intake"],[t("Memory","记忆"),"recall"],[t("Policy","核对"),"check"],
      [t("Review","审批"),c.eligible?"review":"outside"],
      [t("Print","打印"),active === 4 ? phase : c.eligible ? "review" : "outside"]
    ];
    $("markers").replaceChildren();
    marks.forEach(([name,key],i) => {
      if(i) $("markers").append(document.createElement("span"));
      const b = action(name,key,() => go(key),$("markers"));
      if(i < active) b.className="past";
      if(i === active) b.setAttribute("aria-current","step");
      if(i === 4 && active < 4) b.title=t("Review before printing","打印前需要审批");
    });
    const target=$("actions");
    target.replaceChildren();
    const doNext=(text,id) => action(text,id,()=>go(advance()),target);
    if (phase === "review") {
      doNext(t("Approve print","批准打印"),"approve");
      action(t("Decline","拒绝"),"decline",()=>go("deny"),target);
    } else if (phase === "lost") {
      doNext(printer === "manual"?t("Check printer log","核对打印记录"):t("Retry same ID","用原单号重试"),"recover");
    } else if (ends.includes(phase)) {
      if (phase === "outside") action(t("Try 12 days","换成第 12 天"),"switch",()=>{age=12;go("intake");},target);
      else if (phase === "deny") action(t("Review again","重新演示审批"),"again",()=>go("review"),target);
      else action(printer === "retry"?t("Try manual lookup","试试人工核对"):t("Try a retry","试试自动去重"),"swap",()=>{
        printer = printer === "retry" ? "manual" : "retry";go("review");
      },target);
    } else {
      doNext(phase==="send"?t("See result","查看结果"):t("Next step","下一步"),"next");
    }
    if (hadFocus) target.firstElementChild.focus({preventScroll:true});
    if (markerFocus) $("markers").querySelector("[aria-current]").focus({preventScroll:true});
  }
  function showNodes(id,rows) {
    const list=$(id);
    for (const [i,[path,title,n,detail]] of rows.entries()) {
      const a=list.children[i] || document.createElement("a");
      a.href=site(path);
      const b=document.createElement("b"), small=document.createElement("small");
      small.textContent=detail;
      b.textContent=n;
      a.replaceChildren(title,b,small);
      if(!a.isConnected) list.append(a);
    }
  }
  function trace(c) {
    const route = data.route;
    showNodes("route",[
      ["redis-inference-queue","Redis Queue",route.submissions+" → "+route.jobs,t("Done once per ID","按单号去重")],
      ["model-ferry","Model Ferry",String(route.provider_calls),t("Gateway calls","网关调用")],
      ["batch-lane","Batch Lane",String(route.batches.length),t("Inference batches","推理批次")]
    ]);
    showNodes("reviewRoute",[
      ["source-window","Source Window",c.window+t(" days"," 天"),t("Current rule","当前条款")],
      ["signal-yard","Signal Yard",String(c.steps.filter(s=>s==="eligibility").length),t("Eligibility checks","资格核对次数")],
      ["tool-receipts","Tool Receipts",String(c.receipt.labels),t("Labels printed","最终面单数")]
    ]);
    put("policyText",c.quote);
    put("reference","returns.md:3  ·  "+c.revision.slice(0,10));
    const total=c.spans[0][3];
    const timeText=us=>us>=1000?(us/1000).toFixed(1)+" ms":us+" µs";
    put("badge",c.spans.length + t(" spans"," 步")+" · "+timeText(total));
    $("spans").replaceChildren();
    c.spans.forEach(([name,parent,start,end])=>{
      const row=document.createElement("div");
      row.className=parent>0?"tick nested":"tick";
      const track=document.createElement("div");
      const bar=document.createElement("i");
      const left=100*start/total;
      bar.style.left="min("+left+"%, calc(100% - 3px))";
      bar.style.width=100*(end-start)/total+"%";
      track.append(bar);
      const time=document.createElement("time");
      time.textContent=timeText(end-start);
      time.dateTime="PT"+((end-start)/1000000).toFixed(6)+"S";
      const label=document.createElement("span");
      label.textContent=name;
      if (parent>0) label.title=c.spans[parent][0]+" → "+name;
      row.append(label,track,time);
      $("spans").append(row);
    });
    put("events",c.receipt.events.join(" → ") || t("No printer job.","没有打印任务。"));
  }
  function render() {
    const c=record();
    put("orderId",c.order);
    put("stubId",c.order+" · 01");
    $("policy").value=change;
    $("printer").value=printer;
    all("[data-age]").forEach(b=>b.setAttribute("aria-pressed",String(+b.dataset.age===age)));
    $("stage").dataset.phase=phase;
    const finished=ends.includes(phase);
    const sent=phase==="lost" || phase==="send";
    const declined=phase==="deny" || phase==="outside";
    put("requests",finished?c.receipt.requests:sent?1:0);
    put("labels",finished?c.receipt.labels:sent?"?":0);
    $("labels").classList.toggle("unknown",sent);
    put("stamp",declined?t("Stopped","已停止"):finished?t("Complete","已完成"):sent?t("Waiting","等回执"):
      phase==="review"?t("Your call","待审批"):t("Checking","核对中"));
    $("stamp").className="stamp"+(declined?" stop":finished?" done":"");
    const beforeChange=change==="during" && ["intake","recall"].includes(phase);
    const value=String(beforeChange?30:c.window);
    if($("reading").textContent!==value) {
      const number=$("reading");
      number.textContent=value;
      number.classList.remove("flip");
      number.getBoundingClientRect();
      number.classList.add("flip");
    }
    story(c);
    controls(c);
    trace(c);
    document.body.classList.toggle("still",paused);
    $("watch").classList.toggle("playing",through && !paused);
    put("watch",through && !paused?t("Pause","暂停"):through?t("Resume","继续"):t("Play through","看完整演示"));
    $("motionPath").setAttribute("d",paused?"M7 5l11 7-11 7z":"M8 6v12M16 6v12");
    setLabel($("motion"),paused?t("Resume animation","继续动画"):t("Pause animation","暂停动画"));
    linkState();
  }
  function play(value) {
    $("loading").hidden=true;
    paused=!value;
    document.body.classList.toggle("play-motion",value);
    render();
    clock();
  }
  // A separate local model run. The large parcel animation uses scripted replies.
  let trialData, trialPending, trialFailed=false;
  let choice=lookup("trial",["keep","check","late"],null);
  function paintTrial() {
    $("report").href=source+"/blob/main/docs/intent-eval"+t("",".zh-CN")+".md";
    if (trialFailed) {
      put("trialError",t("This recording is missing. Reload to try again.","这段实测没能加载，请刷新后重试。"));
      $("trialError").hidden=false;
      return;
    }
    if (!trialData) return;
    const en=trialData.sample.text;
    put("words", t(en.slice(0,en.lastIndexOf("Actually")).trim(),"我能退货吗？9 天前收到的。"));
    put("lastWords", t(en.slice(en.lastIndexOf("Actually")),"算了，我还是留着吧。"));
    for(const button of all("[data-trial]")) button.setAttribute("aria-pressed",button.dataset.trial===choice);
    $("progress").replaceChildren();
    const outcome=trialData.paths[choice];
    $("trialView").hidden=false;
    if (!outcome) {
      put("trialReply",t("The harness is waiting for the buyer. Try a choice above.","程序在等买家确认。选一种操作试试。"));
      put("trialCount","");
      return;
    }
    const messages={
      keep:t("The buyer keeps the order. No check runs.","买家留下商品。这笔查询取消了。"),
      check:t("Both clicks used the same request ID. One reply came back. The order qualifies, but printing still needs approval.",
        "两次点击用同一个请求号，只收到一份答复。可以退货，打印仍要单独审批。"),
      late:t("A new message arrived first. The button belongs to the old question, so the harness waits again.",
        "买家先发了新消息。旧按钮对应上一轮的问题，点击无效。程序等买家重新确认。")
    };
    const names={
      waiting:t("Ask","等确认"),cancel:t("Cancel","取消"),confirm:t("Confirm","确认"),
      reply:t("New turn","新消息"),checkpoint:t("Check","查规则"),done:t("Reply","答复")
    };
    for (const event of outcome.events) {
      if (!Object.hasOwn(names,event)) continue;
      const el=document.createElement("span");
      el.style.setProperty("--n",$("progress").children.length);
      el.textContent=names[event];
      $("progress").append(el);
    }
    put("trialReply",messages[choice]);
    put("trialCount",t("Checks: ","查询记录 ")+outcome.checks+t("  ·  Answers: ","  ·  最终答复 ")+outcome.answers);
  }
  function showTrial() {
    if (!trialPending) {
      trialPending=(async()=>{
        const inline=$("trialCapture");
        const body=inline ? JSON.parse(inline.textContent) : await (await fetch("confirmation.json")).json();
        if (body.sample.id!=="enNo" || body.sample.route!=="eligibility" || body.sample.suggestion.age_days!==9 ||
            !body.sample.text.endsWith("Actually, I'll keep it.")) throw new Error("Unexpected sample");
        for(const [key,state] of [["keep","cancelled"],["check","done"],["late","waiting"]]) {
          const row=body.paths[key];
          if(row.state!==state || row.checks!==Number(key==="check") || row.answers!==row.checks ||
             (key==="check" && !row.eligible) || !Array.isArray(row.events)) throw new Error("Unexpected result");
        }
        trialData=body;
      })().catch(()=>{trialFailed=true;});
    }
    return trialPending.then(paintTrial);
  }
  function bindTrial() {
    for (const button of all("[data-trial]")) button.onclick=()=>{
      choice=button.dataset.trial;
      paintTrial();
      linkState();
    };
    $("trial").ontoggle=()=>{
      if ($("trial").open) showTrial();
      linkState();
    };
    if (!badLink && initial.has("trial")) {
      paused=true;
      $("trial").open=true;
      showTrial().then(()=>$("trial").scrollIntoView({block:"center"}));
    }
  }
  function setUp() {
    bindTrial();
    all("[data-age]").forEach(b=>b.onclick=()=>{age=+b.dataset.age;go("intake");});
    $("policy").onchange=()=>{change=$("policy").value;go("intake");};
    $("printer").onchange=()=>{
      printer=$("printer").value;
      go(record().eligible && ["send","lost","done","deny"].includes(phase)?"review":phase);
    };
    $("restart").onclick=()=>go("intake");
    $("motion").onclick=()=>play(paused);
    $("watch").onclick=()=>{
      if(through) {play(paused);return;}
      through=true;
      phase="intake";
      play(true);
    };
    $("lang").onclick=()=>{zh=!zh;useLanguage();render();};
    $("share").onclick=async()=>{
      const link=linkState();
      try {
        await navigator.clipboard.writeText(link);
        put("copied",t("Link copied","链接已复制"));
        clearTimeout(toast);
        toast=setTimeout(()=>put("copied",""),1900);
      } catch {
        window.prompt(t("Copy this link","复制链接"),link);
      }
    };
    document.addEventListener("click",e=>{if(!$("projects").contains(e.target)) $("projects").open=false;});
    document.addEventListener("keydown",e=>{
      if(e.key==="Escape" && $("projects").open){
        $("projects").open=false;
        $("projects").querySelector("summary").focus();
      }
    });
    for(const node of [$("actions"),$("markers")]) {
      node.addEventListener("focusin",() => clearTimeout(timer));
      node.addEventListener("focusout",() => queueMicrotask(clock));
    }
    document.addEventListener("visibilitychange",clock);
    reduced.addEventListener("change",e=>play(!e.matches));
    if (badLink) {
      paused=true;
      age=12;
      change="during";
      printer="retry";
      phase="intake";
      render();
      $("app").hidden=false;
      warnLink();
      return;
    }
    const deep=lookup("step",stages,null);
    phase=deep || (paused?"review":"intake");
    if(["send","review","lost","done","deny"].includes(phase) && !record().eligible) phase="outside";
    if(phase==="outside" && record().eligible) phase="review";
    if(phase==="lost" && printer==="clean") phase="done";
    through=initial.get("play")==="1" && !paused && !ends.includes(phase);
    $("loading").hidden=true;
    $("app").hidden=false;
    render();
    clock();
  }
  async function read() {
    const embedded=$("capture");
    if(embedded) {
      const body=embedded.textContent;
      $("json").href=URL.createObjectURL(new Blob([body],{type:"application/json"}));
      return JSON.parse(body);
    }
    const res=await fetch("orders.json");
    if(!res.ok) throw new Error("Recording unavailable");
    return res.json();
  }
  function validCapture(capture) {
    if (capture?.format!=="yard.dispatch/1" || capture.model!=="scripted" ||
        capture.wasm!==true || capture.cases?.length!==18) return false;
    const {submissions,jobs,provider_calls,batches}=capture.route;
    if (submissions!==4 || jobs!==2 || provider_calls!==2 ||
        !["[2]","[1,1]"].includes(JSON.stringify(batches))) return false;
    const remaining=new Set();
    for (const days of [12,21]) for(const policy of ["during","before","never"]) {
      const choices=days===21 && policy!=="never" ? ["outside"]:["retry","manual","clean","deny"];
      for(const mode of choices) remaining.add([days,policy,mode].join("/"));
    }
    for(const c of capture.cases) {
      if(!remaining.delete([c.days,c.change,c.mode].join("/"))) return false;
      const r=c.receipt;
      const prints=Number(["clean","manual","retry"].includes(c.mode));
      if(c.order!==(c.days===12?"R-184":"R-205") || ![12,21].includes(c.days) || c.window!==(c.change==="never"?30:14) ||
          c.eligible!==(c.days<=c.window) || c.worker_print!=="denied" || r.labels!==prints ||
          r.requests!==(c.mode==="retry"?2:prints) || !Array.isArray(r.events) ||
          c.memory!==(c.change==="before"?"stale":"current") || !Array.isArray(c.steps) ||
          !Array.isArray(c.spans) || c.spans[0]?.[0]!=="dispatch.run" || !(c.spans[0][3]>0)) return false;
      const total=c.spans[0][3];
      if(c.spans.some(([name,parent,start,end],index)=>typeof name!=="string" ||
        ![parent,start,end].every(Number.isSafeInteger) || parent>=index || parent< -1 ||
        start<0 || start>end || end>total)) return false;
    }
    return remaining.size===0;
  }
  useLanguage();
  read().then(capture=>{
    if (!validCapture(capture)) throw new Error("Unexpected capture");
    data=capture;
    setUp();
  }).catch(()=>{
    $("app").hidden=true;
    $("loading").hidden=false;
    put("loading",t("The recording couldn’t load. Reload this page or open Signal Yard.",
      "记录没能加载。请刷新页面，或点左上角回到 Signal Yard。"));
    $("lang").onclick=()=>{zh=!zh;useLanguage();put("loading",t("Reload the page to try again.","请刷新后重试。"));};
    $("watch").disabled=$("share").disabled=true;
  });
})();
