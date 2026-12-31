"use strict";
/* Connects the screen to the app running on this computer. */
{
  const notice = document.getElementById("notice");
  let socket;
  let problemUntil = 0;
  const say = (text) => { notice.textContent = text; notice.hidden = false; };

  function connect() {
    socket = new WebSocket(`ws://${location.host}/live`);
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.problem) { say(message.problem); problemUntil = Date.now() + 5000; return; }
      if (Date.now() < problemUntil) message.notice ||= notice.textContent;
      View.render(message);
      Signals.draw(message.recommended, message.index.name);
      Replay.draw(message.replay, send);
      Models.draw(message.following === "paper" && message.models, send);
      Auto.draw(message.auto, send);
      Guide.draw(message, send);
      Exit.draw(message.exit, message.selling, () => send({ type: "sell_paper" }));
      Patterns.draw(message, send);
    };
    socket.onclose = () => {
      say("The app has stopped, so this screen is frozen. Start the app again.");
      setTimeout(connect, 2000);
    };
  }
  function send(action) {
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(action));
    else say("Not saved, because the app is not running. Start it and try again.");
  }
  View.onAction(send);
  connect();
}
