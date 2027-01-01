"use strict";
/* Alerts as notifications of the computer. Both windows of the app get the same ones, and the
   computer shows each only once. */
const Alerts = (() => {
  const box = document.getElementById("alerts");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const NAMES = { rules: "Rules, strategies and scans", screen: "BUY and SELL on the signal screen" };
  const text = make("span", { role: "status" }), allow = make("button", { type: "button", textContent: "Allow on this computer" });
  const ticks = Object.fromEntries(Object.keys(NAMES).map((name) => [name, make("input", { type: "checkbox" })]));
  let send = () => {}, seen = null;
  for (const [name, tick] of Object.entries(ticks)) tick.onchange = () => { send({ type: "alerts", name, value: tick.checked }); if (tick.checked) ask(); };
  async function ask() {
    if (!("Notification" in window) || Notification.permission !== "default") return;
    await Notification.requestPermission();
    say();
  }
  allow.onclick = ask;
  // The phone listens through the free app ntfy to a name that only you know.
  const phone = make("input", { type: "checkbox" }), topic = make("b"), code = make("img", { alt: "Code for the phone’s camera", width: 150, height: 150 });
  const sent = make("span", { role: "status" });
  const steps = make("ol", {},
    make("li", {}, "Install ntfy on your phone: ", make("a", { href: "https://play.google.com/store/apps/details?id=io.heckel.ntfy", target: "_blank", rel: "noreferrer", textContent: "Android" }), " or ", make("a", { href: "https://apps.apple.com/us/app/ntfy/id1625396347", target: "_blank", rel: "noreferrer", textContent: "iPhone" }), ". You need no account."),
    make("li", {}, "In ntfy, press + and type this name: ", topic, ". On Android you can scan the code with the camera instead."),
    make("li", {}, make("button", { type: "button", textContent: "Send a test", onclick: () => send({ type: "alerts", name: "test", value: true }) }), " ", sent));
  const setup = make("details", { hidden: true }, make("summary", { textContent: "Set up the phone" }), make("div", {}, code, steps), make("p", { textContent: "Keep the name to yourself: anyone who knows it can read along. The messages pass through ntfy’s server and have the rule, the option and the price, not your name or your money." }));
  const phoneLabel = make("label", {}, phone, " Also on my phone");
  phone.onchange = () => { send({ type: "alerts", name: "phone", value: phone.checked }); setup.open = phone.checked; };
  let drawn = "";
  function drawPhone(next) {
    phoneLabel.hidden = !next;
    setup.hidden = !next?.on;
    if (!next) return;
    phone.checked = next.on;
    if (!next.on) return;
    if (sent.textContent !== next.says) sent.textContent = next.says;
    if (drawn === next.topic) return;
    drawn = next.topic;
    topic.textContent = next.topic;
    code.src = `data:image/svg+xml,${encodeURIComponent(next.code)}`;
  }
  box.append(make("b", { textContent: "Alerts" }), ...Object.entries(NAMES).map(([name, title]) => make("label", {}, ticks[name], ` ${title}`)), phoneLabel, allow, text, setup);

  function say() {
    const state = "Notification" in window ? Notification.permission : "denied";
    allow.hidden = state !== "default";
    const words = state === "denied" ? "This window may not show notifications. Allow them for 127.0.0.1 in the browser’s settings." : "";
    if (text.textContent !== words) text.textContent = words;
  }

  function draw(next, sender) {
    box.hidden = !next;
    if (!next) return;
    send = sender;
    for (const [name, tick] of Object.entries(ticks)) tick.checked = next.wants[name];
    say();
    drawPhone(next.phone);
    const newest = next.recent.at(-1)?.id ?? 0;
    if (seen !== null && "Notification" in window && Notification.permission === "granted") {
      for (const alert of next.recent.filter((a) => a.id > seen)) {
        // The same tag from the other window takes this one's place instead of showing twice.
        const shown = new Notification(alert.title, { body: alert.text, tag: `alert-${alert.id}` });
        shown.onclick = () => { window.focus(); shown.close(); };
      }
    }
    seen = Math.max(newest, seen ?? 0);
  }
  return { draw };
})();
