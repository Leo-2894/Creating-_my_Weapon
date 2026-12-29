// 서버와 잇는 곳. 화면을 모른다: 받은 소식을 on(소식)으로 넘기고, 서버 시각을 맞춘다.
export function createLink(url, on, { key = null } = {}) {
  let ws = null;
  let closed = false;
  let best = null; // 가장 빨리 돌아온 핑 { rtt, offset, at }
  let wait = 500;
  const local = () => performance.now();
  const send = (m) => { const ok = ws?.readyState === 1; if (ok) ws.send(JSON.stringify(m)); return ok; }; // 끊긴 동안 보낸 것은 버리고 false
  const ping = () => send({ t: 'ping', c: local() });

  function open() {
    ws = new WebSocket(url);
    ws.onopen = () => {
      wait = 500;
      best = null;
      if (key) send({ t: 'host', key });
      for (const ms of [0, 150, 300, 600, 1000]) setTimeout(ping, ms);
      on({ t: 'open' });
    };
    ws.onmessage = ({ data }) => {
      const m = JSON.parse(data);
      if (m.t === 'pong') {
        const now = local();
        const rtt = now - m.c;
        // 왕복이 짧을수록 정확하다. 시계가 조금씩 어긋나므로 1분이 지난 것은 바꾼다.
        if (!best || rtt <= best.rtt || now - best.at > 60000) best = { rtt, offset: m.s + rtt / 2 - now, at: now };
        return;
      }
      if (m.now && !best) best = { rtt: 1e9, offset: m.now - local(), at: local() };
      on(m);
    };
    ws.onclose = () => {
      on({ t: 'closed' });
      if (!closed) setTimeout(open, wait);
      wait = Math.min(8000, wait * 2);
    };
  }
  open();
  const timer = setInterval(ping, 5000);
  return { send, now: () => local() + (best?.offset ?? 0), close() { closed = true; clearInterval(timer); ws.close(); } };
}
