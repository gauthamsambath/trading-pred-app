"use strict";
/* The live connection to the app running on this computer. It keeps working while you are in another
   tab or window, and if the browser or the laptop did put the page to sleep, it catches up at once. */
const Link = (() => {
  const QUIET = 5000, AWAY = 2000, AGAIN = 2000; // milliseconds. The app sends twice a second.
  const links = new Set();
  const all = (what) => () => links.forEach((link) => link[what]());
  // Browsers put pages in the background to sleep, but never one that holds a lock.
  navigator.locks?.request("awake", { mode: "shared" }, () => new Promise(() => {}));
  document.addEventListener("freeze", all("drop"));
  document.addEventListener("resume", all("open"));
  for (const [target, name] of [[document, "visibilitychange"], [window, "focus"], [window, "pageshow"]]) target.addEventListener(name, all("wake"));
  setInterval(all("check"), 1000);

  /* `message` gets everything the app sends. `back` is called when a lost connection has returned,
     `stopped` when the app cannot be reached, and `silent` when it is there but does not answer. */
  return (path, { message, back = () => {}, stopped, silent = stopped }) => {
    let socket = null, heard = 0, tries = 0, before = false, timer = 0;
    const link = {
      open() {
        link.drop();
        heard = Date.now();
        const own = (socket = new WebSocket(`ws://${location.host}${path}`));
        let worked = false;
        own.onopen = () => {
          if (own !== socket) return;
          if (before) back();
          before = true;
        };
        own.onmessage = (event) => {
          if (own !== socket) return;
          worked = true;
          heard = Date.now();
          tries = 0;
          message(JSON.parse(event.data));
        };
        own.onclose = () => {
          if (own !== socket) return;
          socket = null;
          if (worked) return link.open(); // only the line was lost, or the app has just closed
          stopped();
          timer = setTimeout(link.open, AGAIN);
        };
      },
      drop() {
        clearTimeout(timer);
        const old = socket;
        socket = null;
        old?.close();
      },
      quiet(limit) { return socket && Date.now() - heard > limit; },
      wake() { if (!socket || link.quiet(AWAY)) link.open(); },
      check() {
        if (!link.quiet(QUIET)) return;
        if (tries++) silent();
        link.open();
      },
      send(action) {
        if (socket?.readyState !== WebSocket.OPEN) return false;
        socket.send(JSON.stringify(action));
        return true;
      },
      close() { links.delete(link); link.drop(); },
    };
    links.add(link);
    link.open();
    return link;
  };
})();
