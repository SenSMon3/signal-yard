// The scene moves only when board.js advances the replay. No external images.
(() => {
  "use strict";
  const many = (length, f) => Array.from({length}, (_, i) => f(i)).join("");
  let seed = 2031;
  const rand = () => ((seed = seed * 16807 % 2147483647) / 2147483647);
  function woods(n, y, color) {
    return `<g fill="${color}">${many(n, i => {
      const x = i * 930 / n - 12;
      const s = (.25 + rand() * .72) * (.75 + Math.cos(x / 130) * .33);
      return `<use href="#pine" transform="translate(${x} ${y + rand()*15}) scale(${s})"/>`;
    })}</g>`;
  }
  function city() {
    return many(36, i => {
      const x = i * 26 - 4, w = 10 + rand()*30, h = 17 + rand() * 54;
      return `<g transform="translate(${x} ${222-h})">
        <rect width="${w}" height="${h+12}"/>
        <rect x="4" y="-6" width="${w/3}" height="12"/>
        <path d="M6 0v-${i%5*4}" stroke="#565074" stroke-width="1.4"/>
        ${many(~~(h/8), j => `<path stroke="#ffce90" opacity="${rand()*.7}" stroke-width="3" stroke-dasharray="3 5" d="M4 ${8+j*8}h${w-7}"/>`)}
      </g>`;
    });
  }
  function train(label, color, roof, under) {
    const windows = many(6, i => `<rect x="${i*13-94}" width="10" height="12" y="-27" rx="2" fill="url(#light)"/>`);
    const wheels = `<g fill="#111a34" stroke="#354269" stroke-width="2">${[-86,-74,-16,-4].map(x => `<circle cx="${x}" r="4.3" cy="-4"/>`).join("")}</g>`;
    return `<g>
      <path d="M-218 -8H-2" stroke="#12192f" stroke-width="8"/>
      <g transform="translate(-112)">
        ${wheels}
        <rect x="-101" y="-35" width="105" height="27" rx="4" fill="${color}"/>
        <path d="M-97 -35h98" stroke="${roof}" stroke-width="4" stroke-linecap="round"/>
        <path d="M-101 -13H4" stroke="${under}" stroke-width="4"/>
        ${windows}
        <rect x="-12" y="-28" width="10" height="20" fill="${under}" rx="2"/>
        <rect x="-10" y="-26" width="6" height="9" fill="#ffdc9a" rx="1"/>
        <rect x="-102" y="-19" width="3" height="7" fill="#ff867e"/>
      </g>
      ${wheels}
      <path d="M-100 -8v-22q0-5 5-5h84c10 0 13 5 19 16l2 8q0 3-5 3z" fill="${color}"/>
      <path d="M-96 -35h81q12 0 16 6" stroke="${roof}" stroke-width="4" stroke-linecap="round" fill="none"/>
      <path d="M-100 -13H8" stroke="${under}" stroke-width="4"/>
      ${windows}
      <path d="M-13 -28h11l7 11h-18z" fill="#172440"/>
      <path d="M-11 -27h8l3 5h-11z" fill="#87b5d3"/>
      <path d="M7 -15L124 -33V4L7 -10Z" fill="url(#beam)"/>
      <circle cx="8" cy="-13" r="3" fill="#fff7ce"/>
      <circle cx="8" cy="-13" r="17" fill="url(#halo)"/>
      <path d="M-69 -36l-18 -9 16 -6m-8 0h21" stroke="#172440" fill="none" stroke-width="2"/>
      <g transform="translate(-134 -56)">
        <rect x="-34" y="-17" width="68" height="30" rx="9" fill="#10223c" stroke="${roof}" stroke-width="1.6"/>
        <text y="6" text-anchor="middle" fill="${roof}" font-family="monospace" font-weight="bold" font-size="21">${label}</text>
      </g>
    </g>`;
  }
  const sky = `<svg viewBox="0 0 920 440" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <linearGradient id="dusk" x2="0" y2="1">
      <stop stop-color="#122653"/><stop offset=".38" stop-color="#4b558e"/>
      <stop offset=".7" stop-color="#cc808a"/><stop offset="1" stop-color="#ffc780"/>
    </linearGradient>
    <linearGradient id="lake" x2=".06" y2="1">
      <stop stop-color="#54587d"/><stop offset=".4" stop-color="#30416d"/><stop offset="1" stop-color="#141e3a"/>
    </linearGradient>
    <linearGradient id="beam">
      <stop stop-color="#ffec9a" stop-opacity=".66"/><stop offset="1" stop-color="#ffe69e" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="light" x2="0" y2="1"><stop stop-color="#ffe5ae"/><stop offset="1" stop-color="#ffb261"/></linearGradient>
    <radialGradient id="halo"><stop stop-color="#fffab3" stop-opacity=".92"/><stop offset="1" stop-color="#ffe080" stop-opacity="0"/></radialGradient>
    <radialGradient id="shine"><stop stop-color="#ffe9ca" stop-opacity=".55"/><stop offset="1" stop-color="#ffc6cd" stop-opacity="0"/></radialGradient>
    <pattern id="ties" viewBox="0 0 20 10" width="20" height="10" patternUnits="userSpaceOnUse"><path d="M0 0h8v6H0z" fill="#716682"/></pattern>
    <pattern id="truss" viewBox="0 0 76 43" width="76" height="43" patternUnits="userSpaceOnUse"><path d="M0 2l38 39L76 2M0 40V0" stroke-width="5" fill="none" stroke="#182642"/></pattern>
    <path id="pine" d="M0 -70l-9 23h4l-10 19h6l-10 20h16v10h6V-8h16L9 -28h6L5 -47h4Z"/>
    <g id="lamp">
      <path d="M0 0v-58q0-8 9-8h8" fill="none" stroke="#14233c" stroke-width="3"/>
      <path d="M8 -63q6-13 14 0z" fill="#17223b"/><path d="M10 -62h10" stroke="#ffe095" stroke-width="2.8"/>
      <circle cx="15" cy="-61" r="20" fill="url(#halo)"/>
    </g>
    <g id="wire">
      <path d="M0 0v-114h7V0M-14 -105h36M-9 -96h27M0 -48l7-8-7-8 7-8-7-8 7-8-7-8" fill="none" stroke="#243253" stroke-width="2.8"/>
    </g>
  </defs>
  <rect width="920" height="246" fill="url(#dusk)"/>
  ${many(89,i=>`<circle cx="${~~(rand()*920)}" cy="${~~(rand()*123)}" r="${i%8===0?1.6:0.8}" fill="#fff4da" opacity="${.25+rand()*.68}"/>`)}
  <g id="moon"><circle cx="657" cy="74" r="73" fill="url(#shine)"/>
    <path d="M665 50a23 23 0 1 0 14 34 24 24 0 0 1-14-34" fill="#fff3ca"/>
    <path d="M610 68l1.5 6 6 1.5-6 1.5-1.5 6-1.5-6-6-1.5 6-1.5z" fill="#fff8cb"/>
  </g>
  <g id="cloud" fill="#f4abb2">
    <path opacity=".25" d="M-60 97h319l-59-3-8-6-30-3-16-12-41-3-11 5-34-1-21 12H14zM479 130h344l-77-6-32-7-35 1-19-3-40 8-73 2z"/>
    <path opacity=".27" d="M36 117h255l-49-3H137l-38-4zM375 100h140l-54-3zM706 90h222l-43-8-13-4-27-3-16 7-43 3z"/>
    <path d="M250 140l178-3 56 3M60 152l146-3 50 3M513 85l84-2 23 2" fill="#ffd3b9" opacity=".54"/>
  </g>
  <g id="flock" fill="none" stroke="#273258" stroke-linecap="round" stroke-width="2.2">
    <path d="M20 95q6 -4 12 2 5-7 11-6M52 83q7 -4 13 2 4-7 10-6M58 109q5 -3 9 1 5-5 9-5M93 98q4 -3 8 1 4-5 8-5"/>
  </g>
  <path fill="#946d91" d="M0 185L84 143l29 10 56-25 33 26 26-6 30 21 82-28 40 17 29-4 50 20 68-30 28 6 76-20 35 15 42-5 35 24 36-4 47 4 102-28v117H0z"/>
  <path fill="#5b537f" d="M0 136l40-19 29 24 35 8 63 28 51-10 97 30 36-4 52-24 86 12 50-12 26 13 51-21 24-5 19 7 37-14 40 10 85-38 22 4 23-14 69 16v144H0z"/>
  <g fill="#484770">${city()}</g>
  ${woods(75,243,"#303864")}
  <rect y="236" width="920" height="204" fill="url(#lake)"/>
  ${many(148,i=>`<path d="M${~~(rand()*920)} ${244+~~(rand()*195)}h${3+~~(rand()*48)}" stroke="${i%7===0?"#ffb371":"#96adce"}" opacity="${.06+rand()*.23}" stroke-width="${1+rand()*2}"/>`)}
  <g stroke="#ffc07d" opacity=".39" stroke-linecap="round">
    ${[145,281,518,670,739,824].map(x=>many(13,i=>`<path d="M${x-16+~~(rand()*20)} ${245+~~(rand()*174)}h${3+~~(rand()*19)}" stroke-width="${1+rand()*2}"/>`)).join("")}
  </g>
  <path d="M0 183L89 206l65 86L0 341zM920 182l-100 18-166 87 266 56z" fill="#202d4c"/>
  <g id="signalBox">
    <g transform="translate(667 131)">
      <path d="M63 90V10h18v80" fill="#222944"/>
      <path d="M1 110V28H115v82" fill="#ad5d47"/>
      <path d="M77 110V28h38v82" fill="#733846"/>
      <path d="M-12 31L8 1h90l27 30z" fill="#172744"/>
      <path d="M8 1h90L81 23H-6z" fill="#385075"/>
      <path d="M-10 31h132M-7 64h129" stroke="#162139" stroke-width="6"/>
      ${many(7,i=>`<rect x="${9+i*14}" y="40" width="10" height="18" fill="url(#light)"/>`)}
      <path d="M8 49h95" stroke="#87473e" stroke-width="1.6"/>
      <rect x="12" y="77" width="21" height="33" fill="#512f40"/><rect x="15" y="81" width="15" height="13" fill="#ffc77a"/>
      <rect x="48" y="78" width="18" height="19" fill="#ffe6a4"/>
      <circle cx="56" cy="87" r="35" fill="url(#halo)" opacity=".45"/>
      <path d="M0 95h-33v-5h33M-26 90V72H4" stroke="#24273f" fill="none" stroke-width="2"/>
      <path d="M-10 108l42-36h93l-37 36z" fill="#212945"/>
      <path d="M-10 108l42-36h93" stroke="#be8170" stroke-width="2.5" fill="none"/>
    </g>
    <g transform="translate(808 235)">
      <path d="M0 0V-113h54V0" fill="#813f40"/>
      <path d="M39 0v-105h15V0" fill="#533145"/>
      <path d="M-8-107l35-46 34 46z" fill="#1d2b52"/>
      <path d="M-8-107l35-46 9 46z" fill="#445378"/>
      <path d="M27 -153v-17M-4 -105h62M-3 -53h61" stroke="#1b2945" stroke-width="3"/>
      <circle cx="27" cy="-170" r="2.7" fill="#ffa57c"/>
      <circle cx="27" cy="-80" r="19" fill="#fff0ba" stroke="#283052" stroke-width="4"/>
      <path d="M27 -93v13l10-4" stroke="#453850" stroke-linecap="round" fill="none" stroke-width="2.6" id="hands"/>
      <rect x="11" y="-42" width="18" height="33" rx="8" fill="url(#light)"/>
    </g>
    <use href="#lamp" x="623" y="239"/><use href="#lamp" x="874" y="239"/>
  </g>
  <g fill="none" stroke="#263154">
    <path d="M0 143Q50 145 91 134Q245 157 419 134Q589 156 745 134Q860 147 920 139"/>
    <path d="M0 165H920M0 193H920" stroke-width="1.5"/>
    ${many(12,i=>`<path d="M${39+i*74} 165v28" opacity=".65"/>`)}
    <use href="#wire" x="88" y="239"/><use href="#wire" x="416" y="239"/><use href="#wire" x="742" y="239"/>
  </g>
  <path d="M693 240v-23q0-11 12-11h215v34z" fill="#172441"/>
  <path d="M709 208h211" stroke="#ffcb79" stroke-width="3"/>
  <path d="M-8 247H920" stroke="#1b2441" stroke-width="17"/>
  <path d="M0 239h920" stroke="#deac97" stroke-width="3"/>
  <path d="M0 242h920" stroke="url(#ties)" stroke-width="5"/>
  <g fill="#172441">
    ${[52,235,418,601,784].map(x=>`<path transform="translate(${x} 252)" d="M-21 0H26L14 29 24 106H-21l10-77z"/>`).join("")}
    <path d="M0 271h920v6H0z"/>
  </g>
  <g id="indicator" transform="translate(382 70)">
    <path d="M0 28v37" stroke="#263353" stroke-width="3"/>
    <rect x="-70" y="-26" width="140" height="55" rx="9" fill="#11203b" stroke="#8791a9" stroke-width="1.6"/>
    <text id="display" x="0" y="6" font-family="monospace" font-size="20" font-weight="bold" text-anchor="middle" fill="#ffdc91">429 · 8s</text>
    <rect x="-55" y="15" width="110" height="4" rx="2" fill="#414d67"/>
    <rect id="dot" x="-55" y="15" width="0" height="4" rx="2" fill="#ffdc91"/>
  </g>
  <g id="signal">
    <path d="M382 238v-76" stroke="#151c37" stroke-width="6"/>
    <rect x="368" y="141" width="28" height="54" rx="14" fill="#101d38" stroke="#976973" stroke-width="2"/>
    <circle id="red" cx="382" cy="157" r="8" fill="#ff7254"/>
    <circle id="green" cx="382" cy="179" r="8" fill="#254954"/>
    <circle id="glow" cx="382" cy="157" r="20" fill="url(#halo)" opacity=".7"/>
  </g>
  <g id="trainA" transform="translate(348 238)">${train("A17","#f38343","#ffd889","#ad423a")}</g>
  <path d="M0 280H920" stroke="#263353" stroke-width="1.4"/>
  <use href="#lamp" x="87" y="345"/><use href="#lamp" x="538" y="345"/><use href="#lamp" x="881" y="345"/>
  <g id="trainB" transform="translate(324 345)">${train("B04","#3fbbaa","#95ffe0","#276274")}</g>
  <path d="M0 345h920" stroke="#91c3cc" stroke-width="3"/>
  <rect y="347" width="920" height="13" fill="#13223e"/>
  <rect y="350" width="920" height="9" fill="url(#ties)"/>
  <rect y="358" width="920" height="48" fill="url(#truss)"/>
  <path d="M0 398h920" stroke="#111f39" stroke-width="7"/>
  ${[97,408,707].map(x=>`<path transform="translate(${x} 360)" d="M-26 0H26L15 53 17 83H-18l4-31z" fill="#111d36"/><path d="M${x-21} 364h40" stroke="#415071" stroke-width="3"/>`).join("")}
  <g fill="#0c1830">
    ${[0,28,54,108,156,817,837,857,881,903,930].map((x,i)=>`<use href="#pine" transform="translate(${x} 468) scale(${[3.4,2.25,1.45,1.8,1,1.4,1.7,2,1.45,2.5,3.3][i]})"/>`).join("")}
    <path d="M0 381l115 42 119 17H0zM920 385l-101 35-178 20h279z"/>
  </g>
  <g id="flies" fill="#ffefa2">${many(22,i=>`<circle cx="${~~(rand()*920)}" cy="${370+~~(rand()*67)}" r="${rand()*1.6+.6}" opacity="${.4+rand()*.6}"/>`)}</g>
  </svg>`;
  // Only local constants and generated coordinates are used for SVG markup.
  document.getElementById("scene").innerHTML = sky;
})();
