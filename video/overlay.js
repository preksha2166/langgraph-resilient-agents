// Injected into the app page during recording: full-screen title cards, a lower-third
// caption, and a visible cursor with click ripples (headless video doesn't show the cursor).
(() => {
  if (window.__ov) return;
  const css = `
  #ov-card{position:fixed;inset:0;z-index:9998;display:flex;align-items:center;justify-content:center;
    background:radial-gradient(1200px 700px at 30% 20%,#221a45 0%,#0b0d12 60%);opacity:0;transition:opacity .6s ease;pointer-events:none;
    font-family:Inter,system-ui,sans-serif;color:#e6e9ef}
  #ov-card.show{opacity:1}
  #ov-card .wrap{width:min(1240px,88vw)}
  #ov-card .kicker{font:600 15px Inter;letter-spacing:.18em;text-transform:uppercase;color:#9aa6ff;margin-bottom:18px}
  #ov-card h1{font:800 84px/1.02 Inter;letter-spacing:-.03em;margin:0 0 22px;background:linear-gradient(90deg,#fff,#b9c1ff);-webkit-background-clip:text;color:transparent}
  #ov-card h2{font:700 46px/1.1 Inter;letter-spacing:-.02em;margin:0 0 26px}
  #ov-card p.lead{font:400 26px/1.45 Inter;color:#b8c0d8;margin:0;max-width:1000px}
  #ov-card .by{margin-top:44px;font:500 17px Inter;color:#8a93a6}
  #ov-card .by b{color:#e6e9ef}
  .ov-anim>*{opacity:0;transform:translateY(10px);animation:ovIn .6s ease forwards}
  .ov-anim>*:nth-child(2){animation-delay:.15s}.ov-anim>*:nth-child(3){animation-delay:.3s}.ov-anim>*:nth-child(4){animation-delay:.45s}
  .ov-anim>*:nth-child(5){animation-delay:.6s}.ov-anim>*:nth-child(6){animation-delay:.75s}
  @keyframes ovIn{to{opacity:1;transform:none}}
  .arch{display:grid;grid-template-columns:200px 46px 250px 46px 220px 46px 230px;align-items:center;margin-top:10px}
  .abox{background:#151925;border:1px solid #2c3346;border-radius:16px;padding:18px 18px;font:600 20px Inter;text-align:center}
  .abox small{display:block;font:400 14px/1.35 Inter;color:#8a93a6;margin-top:6px}
  .abox.w{padding:10px 14px;font-size:16px;margin:6px 0;border-color:#3b4a7a}
  .abox.j{border-color:#7c8cff;box-shadow:0 0 30px #7c8cff33}
  .abox.c{border-color:#3ecf8e88}
  .arr{height:2px;background:#4a5578;position:relative}.arr:after{content:"";position:absolute;right:-2px;top:-5px;border:6px solid transparent;border-left-color:#4a5578}
  .pol{margin-top:34px;display:flex;gap:12px;flex-wrap:wrap}
  .pol span{font:600 16px "JetBrains Mono",monospace;padding:8px 14px;border-radius:999px;background:#151925;border:1px solid #2c3346}
  .pol .a{color:#3ecf8e}.pol .r{color:#f5b84b}.pol .p{color:#f5b84b}.pol .d{color:#f5b84b}.pol .f{color:#ff5d6c}
  .bars{margin-top:20px;display:flex;flex-direction:column;gap:26px}
  .bar{display:grid;grid-template-columns:200px 1fr 130px;align-items:center;gap:18px;font:600 22px Inter}
  .bar .track{height:46px;background:#151925;border-radius:12px;overflow:hidden;border:1px solid #2c3346}
  .bar .fill{height:100%;border-radius:12px;width:0;animation:grow 1.4s .5s ease forwards}
  .bar.good .fill{background:linear-gradient(90deg,#2fb37a,#3ecf8e)} .bar.bad .fill{background:linear-gradient(90deg,#6b4250,#a04b5a)}
  .bar .num{font:800 34px Inter;text-align:right}.bar.good .num{color:#3ecf8e}.bar.bad .num{color:#ff7d8a}
  @keyframes grow{to{width:var(--w)}}
  .note{margin-top:30px;font:400 19px/1.5 Inter;color:#8a93a6}
  .lessons{display:flex;flex-direction:column;gap:22px;margin-top:8px}
  .les{display:grid;grid-template-columns:56px 1fr;gap:18px;align-items:start;background:#121621;border:1px solid #252c3d;border-radius:16px;padding:20px 22px}
  .les .i{font-size:30px;line-height:1}
  .les b{display:block;font:700 23px/1.3 Inter;margin-bottom:6px}
  .les span{font:400 18px/1.45 Inter;color:#9aa3b8}
  .shot{width:100%;border-radius:14px;border:1px solid #2c3346;box-shadow:0 30px 80px #000a}
  .tag{display:inline-block;font:600 14px Inter;padding:6px 12px;border-radius:999px;background:#2a2210;color:#f5b84b;border:1px solid #f5b84b55;margin-bottom:14px}
  #ov-cap{position:fixed;left:50%;bottom:26px;transform:translate(-50%,20px);z-index:9997;opacity:0;transition:all .45s ease;pointer-events:none;
    background:rgba(12,14,22,.92);border:1px solid #3a4260;border-radius:14px;padding:12px 22px;box-shadow:0 12px 40px #0009;text-align:center;
    font-family:Inter,system-ui,sans-serif;backdrop-filter:blur(6px)}
  #ov-cap.show{opacity:1;transform:translate(-50%,0)}
  #ov-cap .t{font:700 20px Inter;color:#fff}#ov-cap .t:before{content:"⚡ ";}
  #ov-cap .s{font:500 15px Inter;color:#aab3cc;margin-top:2px}
  #ov-cursor{position:fixed;left:0;top:0;z-index:9999;pointer-events:none;width:26px;height:26px;transform:translate(-3px,-2px);transition:opacity .3s}
  .ov-ripple{position:fixed;z-index:9999;pointer-events:none;width:14px;height:14px;border-radius:50%;border:3px solid #9aa6ff;
    transform:translate(-50%,-50%) scale(1);animation:rip .55s ease-out forwards}
  @keyframes rip{to{transform:translate(-50%,-50%) scale(4.2);opacity:0}}
  .ov-hl{outline:3px solid #9aa6ff !important;outline-offset:3px;transition:outline-color .3s}
  `;
  const st = document.createElement("style"); st.textContent = css; document.head.appendChild(st);
  const card = document.createElement("div"); card.id = "ov-card"; document.body.appendChild(card);
  const cap = document.createElement("div"); cap.id = "ov-cap"; cap.innerHTML = '<div class="t"></div><div class="s"></div>'; document.body.appendChild(cap);
  const cur = document.createElement("div"); cur.id = "ov-cursor";
  cur.innerHTML = '<svg viewBox="0 0 24 24" width="26" height="26"><path d="M3 2l7.5 19 2.6-7.4L20.5 11z" fill="#fff" stroke="#111" stroke-width="1.4" stroke-linejoin="round"/></svg>';
  document.body.appendChild(cur);
  document.addEventListener("mousemove", (e) => { cur.style.left = e.clientX + "px"; cur.style.top = e.clientY + "px"; }, true);
  window.__ov = {
    card(html) { card.innerHTML = `<div class="wrap ov-anim">${html}</div>`; requestAnimationFrame(() => card.classList.add("show")); },
    hideCard() { card.classList.remove("show"); },
    caption(t, s) { cap.querySelector(".t").textContent = t; cap.querySelector(".s").textContent = s; cap.classList.add("show"); },
    hideCaption() { cap.classList.remove("show"); },
    ripple(x, y) { const r = document.createElement("div"); r.className = "ov-ripple"; r.style.left = x + "px"; r.style.top = y + "px"; document.body.appendChild(r); setTimeout(() => r.remove(), 700); },
    cursor(show) { cur.style.opacity = show ? 1 : 0; },
  };
})();
